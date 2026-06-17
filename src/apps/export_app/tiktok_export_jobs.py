from django.db.models import F
from django.utils import timezone

from apps.products.models import Product
from apps.templates_app.models import TikTokImageVariantSet

from .models import TikTokExportJob
from .services import _resolve_profile, export_products_tiktok_xlsx
from .tiktok_image_variants import mark_variant_set_used


def create_tiktok_export_job(product_ids, created_by=None, filename_prefix='tiktok_export'):
    job = TikTokExportJob.objects.create(
        product_ids=list(product_ids),
        created_by=created_by if getattr(created_by, 'is_authenticated', False) else None,
        filename_prefix=filename_prefix,
        status=TikTokExportJob.STATUS_PENDING,
    )
    from apps.dashboard.background_tasks import create_background_task
    from apps.dashboard.models import BackgroundTask

    background_task = create_background_task(
        task_type=BackgroundTask.TYPE_TIKTOK_EXPORT,
        title=f'TikTok 导出 {len(job.product_ids)} 个产品',
        total=len(job.product_ids),
        created_by=created_by,
        metadata={'tiktok_export_job_id': job.id, 'product_ids': job.product_ids},
    )
    enqueue_tiktok_export_job(job.id, background_task.id)
    return job


def enqueue_tiktok_export_job(job_id, background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from .tasks import process_tiktok_export_job

    result = process_tiktok_export_job.delay(job_id, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def _resolve_single_profile(product_ids):
    products = list(
        Product.objects.filter(id__in=product_ids)
        .select_related('template', 'country')
        .prefetch_related('skus')
    )
    profiles = {}
    for product in products:
        profile = _resolve_profile(product)
        profiles[profile.id] = profile
    if len(profiles) != 1:
        names = ', '.join(sorted(profile.name for profile in profiles.values()))
        raise ValueError(f'TikTok export jobs must use one listing profile. Current profiles: {names}')
    return next(iter(profiles.values()))


def _previous_unfinished_job(job):
    if not job.profile_id:
        return None
    return (
        TikTokExportJob.objects
        .filter(profile_id=job.profile_id, id__lt=job.id)
        .exclude(status__in=TikTokExportJob.TERMINAL_STATUSES)
        .order_by('id')
        .first()
    )


def _current_ready_variant(profile):
    return (
        TikTokImageVariantSet.objects
        .filter(profile=profile, status=TikTokImageVariantSet.STATUS_READY)
        .order_by('-created_at', '-id')
        .first()
    )


def process_tiktok_export_job_now(job_id, background_task_id=None):
    from apps.dashboard.background_tasks import (
        increment_task_progress,
        mark_task_done,
        mark_task_failed,
        mark_task_running,
    )

    job = TikTokExportJob.objects.filter(id=job_id).first()
    if not job:
        return None
    if job.status in TikTokExportJob.TERMINAL_STATUSES:
        return job

    try:
        profile = _resolve_single_profile(job.product_ids)
        job.profile = profile
        previous = _previous_unfinished_job(job)
        if previous:
            job.status = TikTokExportJob.STATUS_WAITING_FOR_VARIANT
            job.save(update_fields=['profile', 'status', 'updated_at'])
            if background_task_id:
                mark_task_running(background_task_id, current_step='等待前一个 TikTok 导出完成')
            return job

        job.status = TikTokExportJob.STATUS_EXPORTING
        job.error_message = ''
        job.save(update_fields=['profile', 'status', 'error_message', 'updated_at'])
        if background_task_id:
            mark_task_running(background_task_id, current_step='正在生成 TikTok XLSX')

        variant = _current_ready_variant(profile)
        if profile.image_variant_needs_refresh and not variant:
            raise ValueError(
                f'TikTok 上架配置 "{profile.name}" 的图片变体需要刷新后才能导出。'
            )
        data = export_products_tiktok_xlsx(job.product_ids)
        completed_at = timezone.now()
        job.output = data
        job.output_filename = f'{job.filename_prefix}_{completed_at:%Y%m%d_%H%M%S}.xlsx'

        if variant:
            mark_variant_set_used(variant, export_job_id=job.id)
        profile.image_variant_needs_refresh = True
        profile.image_variant_error = '下一轮图片变体刷新已排队。'
        profile.save(update_fields=['image_variant_needs_refresh', 'image_variant_error', 'updated_at'])

        job.status = TikTokExportJob.STATUS_REFRESHING_NEXT
        job.save(update_fields=['output', 'output_filename', 'status', 'updated_at'])

        enqueue_tiktok_variant_refresh(profile.id)

        Product.objects.filter(id__in=job.product_ids).update(
            tiktok_export_count=F('tiktok_export_count') + 1
        )
        job.status = TikTokExportJob.STATUS_DONE
        job.completed_at = completed_at
        job.save(update_fields=['status', 'completed_at', 'updated_at'])
        if background_task_id:
            for index, _product_id in enumerate(job.product_ids, start=1):
                increment_task_progress(
                    background_task_id,
                    succeeded=True,
                    current_step=f'TikTok XLSX 已生成 {index}/{len(job.product_ids)}',
                )
            mark_task_done(background_task_id, result_url=f'/exports/tiktok/{job.id}/download/')
        return job
    except Exception as exc:
        job.status = TikTokExportJob.STATUS_FAILED
        job.error_message = str(exc)[:1000]
        job.completed_at = timezone.now()
        job.save(update_fields=['status', 'error_message', 'completed_at', 'updated_at'])
        if background_task_id:
            mark_task_failed(background_task_id, str(exc))
        return job


def enqueue_tiktok_variant_refresh(profile_id):
    from .tiktok_image_variants import enqueue_tiktok_image_variant_refresh
    enqueue_tiktok_image_variant_refresh(profile_id)
