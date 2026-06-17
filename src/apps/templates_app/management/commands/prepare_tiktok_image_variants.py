from django.core.management.base import BaseCommand

from apps.export_app.tiktok_image_variants import refresh_tiktok_image_variants
from apps.templates_app.models import TikTokListingProfile


class Command(BaseCommand):
    help = 'Prepare initial ready TikTok image variants for active listing profiles.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=0)
        parser.add_argument('--profile-id', type=int, action='append', default=[])

    def handle(self, *args, **options):
        qs = TikTokListingProfile.objects.filter(is_active=True).order_by('id')
        profile_ids = options.get('profile_id') or []
        if profile_ids:
            qs = qs.filter(id__in=profile_ids)
        limit = options.get('limit') or 0
        if limit > 0:
            qs = qs[:limit]

        ok = 0
        failed = 0
        for profile in qs:
            try:
                refresh_tiktok_image_variants(profile.id)
                ok += 1
                self.stdout.write(self.style.SUCCESS(f'prepared profile #{profile.id} {profile.name}'))
            except Exception as exc:
                failed += 1
                self.stderr.write(self.style.ERROR(f'failed profile #{profile.id} {profile.name}: {exc}'))

        self.stdout.write(f'TikTok image variant preparation finished: ok={ok} failed={failed}')
