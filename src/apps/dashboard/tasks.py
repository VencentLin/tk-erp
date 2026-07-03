from celery import shared_task
from django.core.exceptions import ObjectDoesNotExist

from apps.export_app.spreadsheet_image_replace import process_spreadsheet_image_replace


@shared_task
def generate_product_task(product_id, background_task_id=None):
    from apps.dashboard import views
    from apps.dashboard.background_tasks import (
        complete_task_if_finished,
        increment_task_progress,
        mark_task_failed,
        mark_task_running,
    )
    from apps.products.models import Product

    try:
        product = Product.objects.only('id', 'prompt_preset_id').get(id=product_id)
    except ObjectDoesNotExist:
        return None

    if background_task_id:
        mark_task_running(background_task_id, current_step=f'正在生成产品 #{product_id}')
    try:
        if product.prompt_preset_id:
            views._run_preset_generation(product_id)
        else:
            views._run_generation_v2(product_id, 0)
        product.refresh_from_db()
        succeeded = product.status != 'failed'
        if background_task_id:
            increment_task_progress(
                background_task_id,
                succeeded=succeeded,
                current_step=f'产品 #{product_id} {"完成" if succeeded else "失败"}',
            )
            complete_task_if_finished(background_task_id, result_url='/products/')
    except Exception as exc:
        if background_task_id:
            task = increment_task_progress(background_task_id, succeeded=False, current_step=f'产品 #{product_id} 失败')
            if task.total <= 1:
                mark_task_failed(background_task_id, str(exc))
            else:
                complete_task_if_finished(background_task_id, result_url='/products/')
        raise
    return product_id


@shared_task
def run_deferred_generation_batch_task(jobs, job_file='', background_task_id=None):
    from apps.dashboard import views

    views._run_deferred_generation_batch(jobs, job_file, background_task_id=background_task_id)
    return len(jobs)


@shared_task
def run_deferred_pod_generation_batch_task(jobs, job_file='', background_task_id=None):
    from apps.dashboard import views

    views._run_deferred_pod_generation_batch(jobs, job_file, background_task_id=background_task_id)
    return len(jobs)


@shared_task
def run_text_backfill_batch_task(product_ids, background_task_id=None):
    from apps.dashboard import views

    views._run_text_backfill_batch(product_ids, background_task_id=background_task_id)
    return len(product_ids)


@shared_task
def complete_pod_text_task(product_id, base_seed=0):
    from apps.dashboard import views

    views._run_pod_text_completion(product_id, base_seed)
    return product_id


@shared_task(time_limit=14400, soft_time_limit=14100)
def run_spreadsheet_image_replace_task(background_task_id):
    from apps.dashboard.background_tasks import mark_task_done, mark_task_failed, mark_task_running
    from apps.dashboard.models import BackgroundTask

    task = BackgroundTask.objects.get(id=background_task_id)
    metadata = dict(task.metadata or {})
    mark_task_running(task.id, current_step='正在处理表格图片')

    try:
        result = process_spreadsheet_image_replace(
            input_path=metadata['input_path'],
            original_filename=metadata.get('original_filename') or 'spreadsheet.xlsx',
        )
    except Exception as exc:
        mark_task_failed(task.id, str(exc))
        raise

    metadata.update({
        'output_path': str(result.output_path),
        'output_filename': result.output_filename,
        'matched_columns': result.columns,
        'total_url_cells': result.total_url_cells,
        'unique_url_count': result.unique_url_count,
        'replacement_count': result.replacement_count,
    })
    updated = BackgroundTask.objects.filter(id=task.id).exclude(
        status__in=BackgroundTask.TERMINAL_STATUSES
    ).update(
        metadata=metadata,
        total=result.unique_url_count,
        completed=result.unique_url_count,
        failed_count=0,
    )
    if not updated:
        return task.id
    mark_task_done(task.id, result_url=f'/spreadsheet-image-replace/{task.id}/download/')
    return task.id
