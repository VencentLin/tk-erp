import hashlib
import io
import uuid
from datetime import timedelta

import httpx
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from django.utils import timezone

from apps.storage.easyimage import delete_image, upload_image_bytes
from apps.templates_app.models import TikTokImageVariantSet, TikTokListingProfile


TIKTOK_VARIANT_IMAGE_FIELDS = (
    'image_2', 'image_3', 'image_4', 'image_5', 'image_6', 'image_7', 'image_8', 'image_9',
    'primary_variation_image', 'size_chart',
)
VARIANT_RETENTION_DAYS = 14


def source_image_urls_for_profile(profile):
    return {
        field: getattr(profile, field, '')
        for field in TIKTOK_VARIANT_IMAGE_FIELDS
        if getattr(profile, field, '')
    }


def reencode_image_variant(data, nonce):
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        original_format = (image.format or 'PNG').upper()
        has_alpha = image.mode in ('RGBA', 'LA') or (
            image.mode == 'P' and 'transparency' in image.info
        )
        output = io.BytesIO()
        if original_format == 'PNG' or has_alpha:
            pnginfo = PngInfo()
            pnginfo.add_text('tk_variant_nonce', nonce)
            image.save(output, format='PNG', pnginfo=pnginfo)
            content_type = 'image/png'
            extension = 'png'
        else:
            if image.mode not in ('RGB', 'L'):
                image = image.convert('RGB')
            image.save(output, format='JPEG', quality=94, optimize=True, comment=nonce.encode('utf-8'))
            content_type = 'image/jpeg'
            extension = 'jpg'
    payload = output.getvalue()
    return {
        'data': payload,
        'content_type': content_type,
        'extension': extension,
        'sha256': hashlib.sha256(payload).hexdigest(),
    }


def _download_image(url):
    response = httpx.get(url, timeout=60.0)
    response.raise_for_status()
    return response.content


def refresh_tiktok_image_variants(profile_id):
    profile = TikTokListingProfile.objects.get(id=profile_id)
    source_urls = source_image_urls_for_profile(profile)
    variant = (
        TikTokImageVariantSet.objects
        .filter(profile=profile, status=TikTokImageVariantSet.STATUS_REFRESHING)
        .order_by('-created_at', '-id')
        .first()
    )
    metadata = {
        'source_urls': source_urls,
        'started_at': timezone.now().isoformat(),
    }
    if variant:
        variant.metadata = metadata
        variant.error_message = ''
        variant.save(update_fields=['metadata', 'error_message', 'updated_at'])
    else:
        variant = TikTokImageVariantSet.objects.create(
            profile=profile,
            status=TikTokImageVariantSet.STATUS_REFRESHING,
            metadata=metadata,
        )
    image_urls = {}
    image_delete_urls = {}
    field_meta = {}

    try:
        for field, source_url in source_urls.items():
            nonce = uuid.uuid4().hex
            source_bytes = _download_image(source_url)
            encoded = reencode_image_variant(source_bytes, nonce)
            filename = f'tiktok-profile-{profile.id}-{field}-{nonce}.{encoded["extension"]}'
            upload = upload_image_bytes(encoded['data'], filename, encoded['content_type'])
            image_urls[field] = upload.url
            image_delete_urls[field] = upload.delete_url
            field_meta[field] = {
                'filename': filename,
                'hash': encoded['sha256'],
                'source_url': source_url,
            }

        TikTokImageVariantSet.objects.filter(
            profile=profile,
            status__in=[
                TikTokImageVariantSet.STATUS_READY,
                TikTokImageVariantSet.STATUS_REFRESHING,
            ],
        ).exclude(id=variant.id).update(status=TikTokImageVariantSet.STATUS_SUPERSEDED)
        variant.status = TikTokImageVariantSet.STATUS_READY
        variant.image_urls = image_urls
        variant.image_delete_urls = image_delete_urls
        variant.metadata = {'fields': field_meta}
        variant.error_message = ''
        variant.save(update_fields=[
            'status', 'image_urls', 'image_delete_urls', 'metadata', 'error_message', 'updated_at',
        ])
        profile.image_variant_needs_refresh = False
        profile.image_variant_error = ''
        profile.save(update_fields=['image_variant_needs_refresh', 'image_variant_error', 'updated_at'])
        return variant
    except Exception as exc:
        variant.status = TikTokImageVariantSet.STATUS_FAILED
        variant.error_message = str(exc)[:1000]
        variant.save(update_fields=['status', 'error_message', 'updated_at'])
        profile.image_variant_needs_refresh = True
        profile.image_variant_error = variant.error_message
        profile.save(update_fields=['image_variant_needs_refresh', 'image_variant_error', 'updated_at'])
        raise


def mark_variant_set_used(variant, export_job_id=None):
    now = timezone.now()
    variant.status = TikTokImageVariantSet.STATUS_USED
    variant.used_at = now
    variant.expires_at = now + timedelta(days=VARIANT_RETENTION_DAYS)
    variant.export_job_id = export_job_id
    variant.save(update_fields=['status', 'used_at', 'expires_at', 'export_job_id', 'updated_at'])
    return variant


def cleanup_expired_tiktok_image_variants(now=None):
    now = now or timezone.now()
    expired = TikTokImageVariantSet.objects.filter(
        status__in=[
            TikTokImageVariantSet.STATUS_USED,
            TikTokImageVariantSet.STATUS_SUPERSEDED,
            TikTokImageVariantSet.STATUS_FAILED,
        ],
        expires_at__lte=now,
    )
    deleted_count = 0
    for variant in list(expired):
        for delete_url in (variant.image_delete_urls or {}).values():
            delete_image(delete_url)
        variant.delete()
        deleted_count += 1
    return deleted_count


def allow_profile_variant_cleanup(profile_id):
    now = timezone.now()
    return TikTokImageVariantSet.objects.filter(
        profile_id=profile_id,
        status__in=[
            TikTokImageVariantSet.STATUS_USED,
            TikTokImageVariantSet.STATUS_SUPERSEDED,
        ],
    ).update(expires_at=now)


def mark_tiktok_image_variant_refresh_queued(profile_id):
    profile = TikTokListingProfile.objects.get(id=profile_id)
    source_urls = source_image_urls_for_profile(profile)
    variant = (
        TikTokImageVariantSet.objects
        .filter(profile=profile, status=TikTokImageVariantSet.STATUS_REFRESHING)
        .order_by('-created_at', '-id')
        .first()
    )
    metadata = {
        'source_urls': source_urls,
        'queued_at': timezone.now().isoformat(),
    }
    if variant:
        variant.metadata = metadata
        variant.error_message = ''
        variant.save(update_fields=['metadata', 'error_message', 'updated_at'])
    else:
        variant = TikTokImageVariantSet.objects.create(
            profile=profile,
            status=TikTokImageVariantSet.STATUS_REFRESHING,
            metadata=metadata,
        )

    profile.image_variant_needs_refresh = True
    profile.image_variant_error = '图片变体刷新中'
    profile.save(update_fields=['image_variant_needs_refresh', 'image_variant_error', 'updated_at'])
    return variant


def dispatch_tiktok_image_variant_refresh(profile_id):
    from .tasks import refresh_tiktok_image_variants_task
    refresh_tiktok_image_variants_task.delay(profile_id)


def enqueue_tiktok_image_variant_refresh(profile_id):
    mark_tiktok_image_variant_refresh_queued(profile_id)
    dispatch_tiktok_image_variant_refresh(profile_id)
