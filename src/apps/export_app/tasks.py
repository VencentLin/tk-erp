from celery import shared_task

from .tiktok_image_variants import (
    cleanup_expired_tiktok_image_variants,
    refresh_tiktok_image_variants,
)


@shared_task
def refresh_tiktok_image_variants_task(profile_id, background_task_id=None):
    variant = refresh_tiktok_image_variants(profile_id, background_task_id=background_task_id)
    return variant.id


@shared_task
def cleanup_expired_tiktok_image_variants_task():
    return cleanup_expired_tiktok_image_variants()


@shared_task(bind=True, max_retries=None)
def process_tiktok_export_job(self, job_id, background_task_id=None):
    from .models import TikTokExportJob
    from .tiktok_export_jobs import process_tiktok_export_job_now

    job = process_tiktok_export_job_now(job_id, background_task_id=background_task_id)
    if job and job.status == TikTokExportJob.STATUS_WAITING_FOR_VARIANT:
        raise self.retry(countdown=10)
    return job.id if job else None
