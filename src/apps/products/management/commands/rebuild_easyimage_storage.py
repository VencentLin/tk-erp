"""
Rebuild EasyImage storage — verify, back up, re-upload to get delete_urls.

Usage:
  python src/manage.py rebuild_easyimage_storage --verify-only          # verify only
  python src/manage.py rebuild_easyimage_storage --backup-only           # export backup CSV
  python src/manage.py rebuild_easyimage_storage --reupload              # re-upload to get delete_url
  python src/manage.py rebuild_easyimage_storage --all                   # verify → backup → reupload
  python src/manage.py rebuild_easyimage_storage --all --limit 20        # small batch test

IMPORTANT: EasyImages2.0 has NO public "clear all images" API.
Old images without delete_url become orphans on the image host.
Use --write-old-url-report to generate a report for manual cleanup.
"""
import csv
import hashlib
import io
import sys
from datetime import datetime
from pathlib import Path
from django.core.management.base import BaseCommand
from django.conf import settings
from PIL import Image
import httpx

from apps.products.models import ProductSKU, ImageAsset
from apps.templates_app.models import TShirtTemplate
from apps.categories.models import PrintDesign
from apps.storage.easyimage import is_configured, upload_image_bytes

# --- model configs ---
MODEL_CONFIGS = [
    {
        'name': 'sku',
        'label': 'ProductSKU',
        'model': ProductSKU,
        'image_field': 'mockup_image',
        'url_field': 'mockup_image_url',
        'delete_url_field': 'mockup_image_delete_url',
    },
    {
        'name': 'asset',
        'label': 'ImageAsset',
        'model': ImageAsset,
        'image_field': 'image',
        'url_field': 'image_url',
        'delete_url_field': 'image_delete_url',
    },
    {
        'name': 'template',
        'label': 'TShirtTemplate',
        'model': TShirtTemplate,
        'image_field': 'image',
        'url_field': 'image_url',
        'delete_url_field': 'image_delete_url',
    },
    {
        'name': 'transparent',
        'label': 'PrintDesign.transparent',
        'model': PrintDesign,
        'image_field': 'transparent_image',
        'url_field': 'transparent_image_url',
        'delete_url_field': 'transparent_image_delete_url',
    },
]


class Command(BaseCommand):
    help = 'Rebuild EasyImage storage: verify, back up, re-upload to get delete_urls'

    def add_arguments(self, parser):
        parser.add_argument('--verify-only', action='store_true')
        parser.add_argument('--backup-only', action='store_true')
        parser.add_argument('--reupload', action='store_true')
        parser.add_argument('--all', action='store_true')
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--limit', type=int, default=0)
        parser.add_argument('--model', type=str, default='all')
        parser.add_argument('--write-old-url-report', action='store_true')
        parser.add_argument('--delete-local-after-success', action='store_true')

    def handle(self, *args, **options):
        if not is_configured():
            self.stderr.write(self.style.ERROR('EasyImage not configured.'))
            return

        verify_only = options['verify_only']
        backup_only = options['backup_only']
        reupload = options['reupload']
        do_all = options['all']
        dry_run = options['dry_run']
        limit = options['limit']
        model_filter = options['model'].lower()
        write_report = options['write_old_url_report']
        delete_local = options['delete_local_after_success']

        if do_all:
            verify_only = backup_only = reupload = True

        if not (verify_only or backup_only or reupload):
            self.stdout.write('Use --verify-only, --backup-only, --reupload, or --all')
            return

        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN — no writes'))

        # --- Phase 1: Verify ---
        if verify_only:
            self.stdout.write(self.style.NOTICE('\n=== PHASE 1: VERIFY ==='))
            self._verify(model_filter, limit, dry_run)

        # --- Phase 2: Backup ---
        if backup_only:
            self.stdout.write(self.style.NOTICE('\n=== PHASE 2: BACKUP ==='))
            self._backup(model_filter, limit, dry_run, write_report)

        # --- Phase 3: Reupload ---
        if reupload:
            self.stdout.write(self.style.NOTICE('\n=== PHASE 3: REUPLOAD ==='))
            self._reupload(model_filter, limit, dry_run, write_report, delete_local)

        self.stdout.write(self.style.WARNING(
            '\nNOTE: EasyImages2.0 has no public "clear all" API. '
            'Old images without delete_url are now orphans on the image host. '
            'Use the old URL report to manually clean up in EasyImage admin panel.'
        ))

    # ---------- verify ----------

    def _verify(self, model_filter, limit, dry_run):
        grand = {'ok': 0, 'missing_local': 0, 'url_download_failed': 0,
                 'size_mismatch': 0, 'no_url': 0, 'skipped_has_delete': 0}

        for cfg in MODEL_CONFIGS:
            if model_filter != 'all' and cfg['name'] != model_filter:
                continue

            qs = cfg['model'].objects.exclude(**{cfg['url_field']: ''})
            qs = qs.filter(**{cfg['delete_url_field']: ''})
            if limit:
                qs = qs[:limit]
            total = qs.count() if not limit else min(qs.count(), limit)
            self.stdout.write(f'\n  {cfg["label"]}: {total} to verify')

            for obj in qs:
                result = self._verify_one(obj, cfg)
                grand[result] += 1

        self.stdout.write(f'\n  Verify result: ok={grand["ok"]} missing_local={grand["missing_local"]} '
                          f'url_download_failed={grand["url_download_failed"]} size_mismatch={grand["size_mismatch"]} '
                          f'no_url={grand["no_url"]}')

    def _verify_one(self, obj, cfg):
        image_field = getattr(obj, cfg['image_field'], None)
        url = getattr(obj, cfg['url_field'], '')

        if not url:
            return 'no_url'

        # Check local file
        try:
            if not image_field or not image_field.name:
                return 'missing_local'
            local_data = image_field.read()
            if not local_data:
                return 'missing_local'
            try:
                local_img = Image.open(io.BytesIO(local_data))
            except Exception:
                return 'missing_local'
        except Exception:
            return 'missing_local'

        # Check remote file
        try:
            remote_resp = httpx.get(url, timeout=30.0)
            remote_resp.raise_for_status()
            remote_data = remote_resp.content
            remote_img = Image.open(io.BytesIO(remote_data))
        except Exception:
            return 'url_download_failed'

        # Compare dimensions (not hash — EasyImage may compress)
        if local_img.size != remote_img.size:
            return 'size_mismatch'

        return 'ok'

    # ---------- backup ----------

    def _backup(self, model_filter, limit, dry_run, write_report):
        reports_dir = Path(settings.BASE_DIR) / 'reports'
        if not dry_run:
            reports_dir.mkdir(parents=True, exist_ok=True)

        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        csv_path = reports_dir / f'easyimage_backup_{ts}.csv'

        if dry_run:
            self.stdout.write(f'  Would write backup to {csv_path}')
            return

        rows = []
        for cfg in MODEL_CONFIGS:
            if model_filter != 'all' and cfg['name'] != model_filter:
                continue

            qs = cfg['model'].objects.exclude(**{cfg['url_field']: ''})
            qs = qs.filter(**{cfg['delete_url_field']: ''})
            if limit:
                qs = qs[:limit]

            for obj in qs:
                verify_result = self._verify_one(obj, cfg)
                local_path = ''
                try:
                    img = getattr(obj, cfg['image_field'])
                    local_path = img.path if img and img.name else ''
                except Exception:
                    pass

                rows.append({
                    'model': cfg['label'],
                    'id': obj.id,
                    'field': cfg['image_field'],
                    'local_path': local_path,
                    'old_url': getattr(obj, cfg['url_field'], ''),
                    'old_delete_url': getattr(obj, cfg['delete_url_field'], ''),
                    'verify_status': verify_result,
                    'size': len(getattr(obj, cfg['image_field']).read()) if local_path else 0,
                })

        with open(csv_path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys() if rows else [])
            writer.writeheader()
            writer.writerows(rows)

        self.stdout.write(self.style.SUCCESS(f'  Backup written: {csv_path} ({len(rows)} records)'))

        if write_report:
            old_url_path = reports_dir / f'easyimage_old_urls_{ts}.txt'
            with open(old_url_path, 'w', encoding='utf-8') as f:
                for r in rows:
                    f.write(f'{r["model"]}#{r["id"]}  {r["old_url"]}\n')
            self.stdout.write(f'  Old URL report: {old_url_path}')

    # ---------- reupload ----------

    def _reupload(self, model_filter, limit, dry_run, write_report, delete_local):
        grand_ok, grand_fail, grand_skip = 0, 0, 0
        old_urls = []

        for cfg in MODEL_CONFIGS:
            if model_filter != 'all' and cfg['name'] != model_filter:
                continue

            qs = cfg['model'].objects.exclude(**{cfg['url_field']: ''})
            qs = qs.filter(**{cfg['delete_url_field']: ''})
            if limit:
                qs = qs[:limit]
            self.stdout.write(f'\n  {cfg["label"]}: processing {qs.count()}')

            ok = fail = skip = 0
            for obj in qs:
                url = getattr(obj, cfg['url_field'], '')
                if not url:
                    skip += 1
                    continue

                # Read local file ONCE (Django caches file handle, second read returns empty)
                try:
                    data = getattr(obj, cfg['image_field']).read()
                    if not data:
                        skip += 1
                        self.stdout.write(f'    SKIP {cfg["label"]}#{obj.id}: empty local file')
                        continue
                    # Validate local data is a valid image
                    local_img = Image.open(io.BytesIO(data))
                except Exception as e:
                    self.stderr.write(f'    FAIL {cfg["label"]}#{obj.id}: cannot read local: {e}')
                    fail += 1
                    continue

                if dry_run:
                    old_urls.append(url)
                    ok += 1
                    continue

                # Re-upload (uses same `data` bytes)
                try:
                    result = upload_image_bytes(data, f'rebuild_{obj.id}.jpg', 'image/jpeg')
                    old_url = url
                    old_urls.append(old_url)
                    setattr(obj, cfg['url_field'], result.url)
                    setattr(obj, cfg['delete_url_field'], result.delete_url)
                    obj.save(update_fields=[cfg['url_field'], cfg['delete_url_field']])
                    if delete_local:
                        try:
                            getattr(obj, cfg['image_field']).delete(save=False)
                        except Exception as e:
                            self.stdout.write(self.style.WARNING(f'    WARN delete local {cfg["label"]}#{obj.id}: {e}'))
                    ok += 1
                except Exception as e:
                    self.stderr.write(f'    FAIL {cfg["label"]}#{obj.id}: {e}')
                    fail += 1

            self.stdout.write(f'    ok={ok} fail={fail} skip={skip}')
            grand_ok += ok
            grand_fail += fail
            grand_skip += skip

        self.stdout.write(self.style.SUCCESS(
            f'\n  Reupload done: ok={grand_ok} fail={grand_fail} skip={grand_skip}'
        ))

        if write_report and old_urls and not dry_run:
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            reports_dir = Path(settings.BASE_DIR) / 'reports'
            reports_dir.mkdir(parents=True, exist_ok=True)
            report_path = reports_dir / f'easyimage_old_urls_{ts}.txt'
            with open(report_path, 'w', encoding='utf-8') as f:
                for u in old_urls:
                    f.write(f'{u}\n')
            self.stdout.write(f'  Old URL report: {report_path}')
