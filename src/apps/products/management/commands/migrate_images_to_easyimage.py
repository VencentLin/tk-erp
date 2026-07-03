"""
Management command: migrate existing local images to EasyImage.

Usage:
  python src/manage.py migrate_images_to_easyimage              # full migration
  python src/manage.py migrate_images_to_easyimage --dry-run    # preview only
  python src/manage.py migrate_images_to_easyimage --limit 50   # process 50 per model
  python src/manage.py migrate_images_to_easyimage --delete-local  # remove local files after upload
  python src/manage.py migrate_images_to_easyimage --model productsku  # single model only

Models processed: productsku, imageasset, tshirttemplate, printdesign
"""
from django.core.management.base import BaseCommand
from apps.products.models import ProductSKU, ImageAsset
from apps.templates_app.models import TShirtTemplate
from apps.categories.models import PrintDesign
from apps.storage.easyimage import is_configured, upload_image_bytes

MODEL_CONFIGS = [
    {
        'name': 'productsku',
        'model': ProductSKU,
        'image_field': 'mockup_image',
        'url_field': 'mockup_image_url',
        'delete_url_field': 'mockup_image_delete_url',
        'get_filename': lambda p: f'sku_{p.id}.jpg',
        'content_type': 'image/jpeg',
    },
    {
        'name': 'imageasset',
        'model': ImageAsset,
        'image_field': 'image',
        'url_field': 'image_url',
        'delete_url_field': 'image_delete_url',
        'get_filename': lambda p: f'asset_{p.id}_{p.original_filename or "img.jpg"}',
        'content_type': 'image/jpeg',
    },
    {
        'name': 'tshirttemplate',
        'model': TShirtTemplate,
        'image_field': 'image',
        'url_field': 'image_url',
        'delete_url_field': 'image_delete_url',
        'get_filename': lambda p: f'template_{p.id}.jpg',
        'content_type': 'image/jpeg',
    },
    {
        'name': 'printdesign',
        'model': PrintDesign,
        'image_field': 'transparent_image',
        'url_field': 'transparent_image_url',
        'delete_url_field': 'transparent_image_delete_url',
        'get_filename': lambda p: f'print_{p.id}_trans.png',
        'content_type': 'image/png',
    },
]


class Command(BaseCommand):
    help = 'Migrate existing local images to EasyImage'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Preview only, do not upload or save')
        parser.add_argument('--limit', type=int, default=0, help='Max records per model type')
        parser.add_argument('--delete-local', action='store_true', help='Delete local files after successful upload')
        parser.add_argument('--model', type=str, default='', help='Process only one model type')

    def handle(self, *args, **options):
        if not is_configured():
            self.stderr.write(self.style.ERROR(
                'EasyImage is not configured. Set EASYIMAGE_API_URL and EASYIMAGE_TOKEN.'
            ))
            return

        dry_run = options['dry_run']
        limit = options['limit']
        delete_local = options['delete_local']
        model_filter = options.get('model', '').lower()

        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN — no changes will be made'))

        if delete_local and dry_run:
            self.stdout.write(self.style.WARNING(
                '--delete-local has no effect during dry run'
            ))

        grand_migrated, grand_skipped_url, grand_skipped_nolocal, grand_errors = 0, 0, 0, 0

        for cfg in MODEL_CONFIGS:
            if model_filter and cfg['name'] != model_filter:
                continue

            self.stdout.write(f'\n=== {cfg["name"].upper()} ===')
            qs = cfg['model'].objects.all()
            if limit > 0:
                qs = qs[:limit]

            migrated, skipped_url, skipped_nolocal, errors = 0, 0, 0, 0

            for obj in qs:
                # Already has URL
                if getattr(obj, cfg['url_field'], ''):
                    skipped_url += 1
                    continue

                # No local file
                try:
                    image_field = getattr(obj, cfg['image_field'])
                    if not image_field or not image_field.name:
                        skipped_nolocal += 1
                        continue
                    data = image_field.read()
                    if not data:
                        skipped_nolocal += 1
                        continue
                except Exception:
                    skipped_nolocal += 1
                    continue

                if dry_run:
                    migrated += 1
                    self.stdout.write(f'  Would upload: {obj.__class__.__name__}#{obj.id} ({len(data)} bytes)')
                    continue

                # Actual upload
                try:
                    filename = cfg['get_filename'](obj)
                    result = upload_image_bytes(data, filename, cfg['content_type'])
                    setattr(obj, cfg['url_field'], result.url)
                    if result.delete_url:
                        setattr(obj, cfg['delete_url_field'], result.delete_url)
                        obj.save(update_fields=[cfg['url_field'], cfg['delete_url_field']])
                    else:
                        obj.save(update_fields=[cfg['url_field']])

                    if delete_local:
                        try:
                            image_field.delete(save=False)
                        except Exception as e:
                            self.stdout.write(self.style.WARNING(
                                f'  Uploaded but failed to delete local: {obj.__class__.__name__}#{obj.id}: {e}'
                            ))

                    migrated += 1
                except Exception as e:
                    errors += 1
                    self.stderr.write(f'  Error {obj.__class__.__name__}#{obj.id}: {e}')

            self.stdout.write(f'  Migrated: {migrated}')
            self.stdout.write(f'  Already had URL: {skipped_url}')
            self.stdout.write(f'  No local file: {skipped_nolocal}')
            if errors:
                self.stdout.write(self.style.ERROR(f'  Errors: {errors}'))

            grand_migrated += migrated
            grand_skipped_url += skipped_url
            grand_skipped_nolocal += skipped_nolocal
            grand_errors += errors

        self.stdout.write(f'\n{"="*40}')
        self.stdout.write(self.style.SUCCESS(
            f'TOTAL: {grand_migrated} migrated, '
            f'{grand_skipped_url} already had URL, '
            f'{grand_skipped_nolocal} no local file, '
            f'{grand_errors} errors'
        ))
