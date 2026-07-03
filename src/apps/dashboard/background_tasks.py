import json

from django.db import transaction
from django.urls import NoReverseMatch, reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone

from .models import BackgroundTask


MAX_CURRENT_STEP_LENGTH = 255


def _task_id(task_or_id):
    return task_or_id.id if isinstance(task_or_id, BackgroundTask) else task_or_id


def _clamp_current_step(value):
    return (value or '')[:MAX_CURRENT_STEP_LENGTH]


def create_background_task(task_type, title, total=0, created_by=None, metadata=None):
    user = created_by if getattr(created_by, 'is_authenticated', False) else None
    return BackgroundTask.objects.create(
        task_type=task_type,
        title=title,
        total=max(int(total or 0), 0),
        created_by=user,
        metadata=metadata or {},
    )


def set_celery_task_id(task_or_id, celery_task_id):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).update(
        celery_task_id=celery_task_id or '',
        updated_at=timezone.now(),
    )


def mark_task_running(task_or_id, current_step=''):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).exclude(
        status__in=BackgroundTask.TERMINAL_STATUSES
    ).update(
        status=BackgroundTask.STATUS_RUNNING,
        current_step=_clamp_current_step(current_step),
        updated_at=timezone.now(),
    )


def increment_task_progress(task_or_id, succeeded=True, current_step=''):
    with transaction.atomic():
        task = BackgroundTask.objects.select_for_update().get(id=_task_id(task_or_id))
        if task.status in BackgroundTask.TERMINAL_STATUSES:
            return task
        if succeeded:
            task.completed += 1
        else:
            task.failed_count += 1
        task.status = BackgroundTask.STATUS_RUNNING
        task.current_step = _clamp_current_step(current_step)
        task.save(update_fields=['completed', 'failed_count', 'status', 'current_step', 'updated_at'])
        return task


def complete_task_if_finished(task_or_id, result_url=''):
    with transaction.atomic():
        task = BackgroundTask.objects.select_for_update().get(id=_task_id(task_or_id))
        if task.status in BackgroundTask.TERMINAL_STATUSES:
            return task
        if task.total and task.done_count >= task.total:
            task.status = BackgroundTask.STATUS_DONE
            task.result_url = result_url or ''
            task.completed_at = timezone.now()
            task.save(update_fields=['status', 'result_url', 'completed_at', 'updated_at'])
        return task


def mark_task_done(task_or_id, result_url=''):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).exclude(
        status__in=BackgroundTask.TERMINAL_STATUSES
    ).update(
        status=BackgroundTask.STATUS_DONE,
        result_url=result_url or '',
        completed_at=timezone.now(),
        updated_at=timezone.now(),
    )


def mark_task_failed(task_or_id, error_message):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).exclude(
        status__in=BackgroundTask.TERMINAL_STATUSES
    ).update(
        status=BackgroundTask.STATUS_FAILED,
        error_message=(error_message or '')[:1000],
        completed_at=timezone.now(),
        updated_at=timezone.now(),
    )


def mark_task_stopped(task_or_id):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).exclude(
        status__in=BackgroundTask.TERMINAL_STATUSES
    ).update(
        status=BackgroundTask.STATUS_STOPPED,
        completed_at=timezone.now(),
        updated_at=timezone.now(),
    )


def _format_celery_failure(result):
    raw = result.result or result.traceback or ''
    message = str(raw)
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        data = None
    if isinstance(data, dict):
        exc_type = data.get('exc_type') or 'CeleryFailure'
        exc_message = data.get('exc_message') or ''
        if isinstance(exc_message, (list, tuple)):
            exc_message = ' '.join(str(part) for part in exc_message)
        message = f'{exc_type}: {exc_message}'.strip()
    return f'Celery 任务失败：{message}'[:1000]


def sync_celery_failures(tasks):
    tasks = list(tasks)
    celery_ids = [
        task.celery_task_id for task in tasks
        if task.celery_task_id and task.status not in BackgroundTask.TERMINAL_STATUSES
    ]
    if not celery_ids:
        return tasks

    from django_celery_results.models import TaskResult

    failures = {
        result.task_id: result
        for result in TaskResult.objects.filter(task_id__in=celery_ids, status='FAILURE')
    }
    if not failures:
        return tasks

    now = timezone.now()
    for task in tasks:
        result = failures.get(task.celery_task_id)
        if not result or task.status in BackgroundTask.TERMINAL_STATUSES:
            continue
        error_message = _format_celery_failure(result)
        updated = BackgroundTask.objects.filter(id=task.id).exclude(
            status__in=BackgroundTask.TERMINAL_STATUSES
        ).update(
            status=BackgroundTask.STATUS_FAILED,
            error_message=error_message,
            completed_at=now,
            updated_at=now,
        )
        if updated:
            task.status = BackgroundTask.STATUS_FAILED
            task.error_message = error_message
            task.completed_at = now
            task.updated_at = now
    return tasks


def _task_detail_url(task):
    try:
        return reverse('background_task_detail', args=[task.id])
    except NoReverseMatch:
        return f'/tasks/{task.id}/'


def _safe_result_url(value):
    value = value or ''
    if not value or '\\' in value:
        return ''
    if url_has_allowed_host_and_scheme(value, allowed_hosts=set(), require_https=False):
        return value
    return ''


def serialize_background_task(task):
    return {
        'id': task.id,
        'title': task.title,
        'task_type': task.task_type,
        'task_type_label': task.task_type_label,
        'status': task.status,
        'status_label': task.status_label,
        'status_badge_class': task.status_badge_class,
        'total': task.total,
        'completed': task.completed,
        'failed_count': task.failed_count,
        'done_count': task.done_count,
        'percent': task.percent,
        'active': task.active,
        'current_step': task.current_step,
        'error_message': task.error_message,
        'metadata': task.metadata or {},
        'result_url': _safe_result_url(task.result_url),
        'detail_url': _task_detail_url(task),
        'created_by': task.created_by.get_username() if task.created_by else '',
        'created_at': task.created_at.strftime('%Y-%m-%d %H:%M:%S') if task.created_at else '',
        'updated_at': task.updated_at.strftime('%Y-%m-%d %H:%M:%S') if task.updated_at else '',
        'completed_at': task.completed_at.strftime('%Y-%m-%d %H:%M:%S') if task.completed_at else '',
    }
