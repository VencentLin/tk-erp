# Background Task Center Realtime Progress Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a unified “后台任务” center with database-backed Celery task progress and fetch-based realtime page updates.

**Architecture:** Add a `BackgroundTask` business model in `apps.dashboard`, plus focused helper functions for creation, serialization, and progress updates. Existing Celery tasks remain the executors; they receive `background_task_id` and report business progress to the model while current product job JSON files remain compatible. UI pages render an initial shell and use small JSON endpoints to update rows and detail cards without full page refresh.

**Tech Stack:** Django models/views/templates, Celery, django-celery-results already configured, Bootstrap icons/styles already used by dashboard templates, vanilla JavaScript `fetch` polling.

---

## File Structure

- Create `src/apps/dashboard/models.py`
  - Owns the `BackgroundTask` model and display properties.
- Create `src/apps/dashboard/background_tasks.py`
  - Owns helper functions for task creation, atomic progress updates, and JSON serialization.
- Create `src/apps/dashboard/migrations/__init__.py`
  - Enables migrations for the dashboard app.
- Create migration `src/apps/dashboard/migrations/0001_background_task.py`
  - Generated with `python src/manage.py makemigrations dashboard`.
- Modify `src/apps/dashboard/tasks.py`
  - Add optional `background_task_id` parameters and report task-level progress.
- Modify `src/apps/dashboard/views.py`
  - Add task center views and wire product generation entry points to `BackgroundTask`.
- Modify `src/apps/dashboard/urls.py`
  - Add `/tasks/`, `/tasks/status/`, `/tasks/<id>/`, `/tasks/<id>/status/`.
- Modify `src/apps/dashboard/templates/dashboard/base.html`
  - Add left-nav item “后台任务” below “产品库”.
- Create `src/apps/dashboard/templates/dashboard/background_task_list.html`
  - Task center list with fetch polling.
- Create `src/apps/dashboard/templates/dashboard/background_task_detail.html`
  - Task detail page with fetch polling.
- Modify `src/apps/dashboard/templates/dashboard/product_list.html`
  - Add “后台任务” link near existing local generation progress card.
- Modify `src/apps/export_app/tiktok_export_jobs.py`
  - Create and update a linked `BackgroundTask` for TikTok exports.
- Modify `src/apps/export_app/tiktok_image_variants.py`
  - Create and update a linked `BackgroundTask` for image variant refreshes.
- Modify `src/apps/dashboard/templates/dashboard/tiktok_export_job_list.html`
  - Remove `meta refresh`; add a task center link and fetch polling that reloads once when active tasks finish.
- Modify `src/apps/dashboard/templates/dashboard/tiktok_profile_list.html`
  - Remove image variant `meta refresh`; add a task center link and fetch polling that reloads once when active variant refresh tasks finish.
- Test `tests/test_background_tasks.py`
  - New model/helper/view/API/template coverage.
- Modify `tests/test_deferred_generation_jobs.py`
  - Product generation task creation and progress reporting coverage.
- Modify `tests/test_product_list_pagination.py`
  - Navigation/link expectations.
- Modify `tests/test_tiktok_export.py`
  - TikTok export and image variant refresh task center integration coverage.

---

### Task 1: Add `BackgroundTask` Model And Helpers

**Files:**
- Create: `src/apps/dashboard/models.py`
- Create: `src/apps/dashboard/background_tasks.py`
- Create: `src/apps/dashboard/migrations/__init__.py`
- Generated: `src/apps/dashboard/migrations/0001_background_task.py`
- Test: `tests/test_background_tasks.py`

- [ ] **Step 1: Write failing model and helper tests**

Create `tests/test_background_tasks.py` with these tests:

```python
from django.contrib.auth.models import User
from django.test import TestCase


class TestBackgroundTaskModel(TestCase):
    def test_background_task_percent_and_labels(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            status=BackgroundTask.STATUS_RUNNING,
            title='POD 生成 4 个产品',
            total=4,
            completed=1,
            failed_count=1,
        )

        self.assertEqual(task.percent, 50)
        self.assertTrue(task.active)
        self.assertEqual(task.status_label, '进行中')
        self.assertIn('bg-info', task.status_badge_class)
        self.assertEqual(task.task_type_label, '产品生成')

    def test_background_task_percent_handles_zero_total(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_TEXT_BACKFILL,
            status=BackgroundTask.STATUS_PENDING,
            title='文本补全',
            total=0,
        )

        self.assertEqual(task.percent, 0)
        self.assertTrue(task.active)


class TestBackgroundTaskHelpers(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('worker', 'worker@test.com', 'test123')

    def test_create_and_serialize_background_task(self):
        from apps.dashboard.background_tasks import create_background_task, serialize_background_task
        from apps.dashboard.models import BackgroundTask

        task = create_background_task(
            task_type=BackgroundTask.TYPE_POD_GENERATION,
            title='POD 生成 2 个产品',
            total=2,
            created_by=self.user,
            metadata={'job_file': 'pod.json'},
        )

        payload = serialize_background_task(task)

        self.assertEqual(payload['id'], task.id)
        self.assertEqual(payload['title'], 'POD 生成 2 个产品')
        self.assertEqual(payload['status'], BackgroundTask.STATUS_PENDING)
        self.assertEqual(payload['status_label'], '等待处理')
        self.assertEqual(payload['total'], 2)
        self.assertEqual(payload['created_by'], 'worker')
        self.assertEqual(payload['metadata']['job_file'], 'pod.json')

    def test_progress_helpers_update_counts_and_terminal_status(self):
        from apps.dashboard.background_tasks import (
            create_background_task,
            increment_task_progress,
            mark_task_done,
            mark_task_failed,
            mark_task_running,
        )
        from apps.dashboard.models import BackgroundTask

        task = create_background_task(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='Direct 生成',
            total=2,
        )

        mark_task_running(task.id, current_step='正在生成第 1 个产品')
        increment_task_progress(task.id, succeeded=True, current_step='第 1 个产品完成')
        increment_task_progress(task.id, succeeded=False, current_step='第 2 个产品失败')
        mark_task_done(task.id, result_url='/products/')

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(task.completed, 1)
        self.assertEqual(task.failed_count, 1)
        self.assertEqual(task.percent, 100)
        self.assertEqual(task.result_url, '/products/')
        self.assertIsNotNone(task.completed_at)

        failed = create_background_task(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='失败任务',
            total=1,
        )
        mark_task_failed(failed.id, 'boom')

        failed.refresh_from_db()
        self.assertEqual(failed.status, BackgroundTask.STATUS_FAILED)
        self.assertEqual(failed.error_message, 'boom')
        self.assertIsNotNone(failed.completed_at)
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```powershell
python -m pytest tests/test_background_tasks.py -q
```

Expected: failures with `ModuleNotFoundError: No module named 'apps.dashboard.models'` or `ImportError` for `apps.dashboard.background_tasks`.

- [ ] **Step 3: Add the `BackgroundTask` model**

Create `src/apps/dashboard/models.py`:

```python
from django.conf import settings
from django.db import models


class BackgroundTask(models.Model):
    TYPE_PRODUCT_GENERATION = 'product_generation'
    TYPE_POD_GENERATION = 'pod_generation'
    TYPE_TEXT_BACKFILL = 'text_backfill'
    TYPE_TIKTOK_EXPORT = 'tiktok_export'
    TYPE_TIKTOK_VARIANT_REFRESH = 'tiktok_variant_refresh'
    TASK_TYPE_CHOICES = [
        (TYPE_PRODUCT_GENERATION, '产品生成'),
        (TYPE_POD_GENERATION, 'POD 生成'),
        (TYPE_TEXT_BACKFILL, '文本补全'),
        (TYPE_TIKTOK_EXPORT, 'TikTok 导出'),
        (TYPE_TIKTOK_VARIANT_REFRESH, 'TikTok 图片变体刷新'),
    ]

    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'running'
    STATUS_DONE = 'done'
    STATUS_FAILED = 'failed'
    STATUS_STOPPED = 'stopped'
    TERMINAL_STATUSES = (STATUS_DONE, STATUS_FAILED, STATUS_STOPPED)
    STATUS_CHOICES = [
        (STATUS_PENDING, '等待处理'),
        (STATUS_RUNNING, '进行中'),
        (STATUS_DONE, '已完成'),
        (STATUS_FAILED, '失败'),
        (STATUS_STOPPED, '已停止'),
    ]

    task_type = models.CharField(max_length=64, choices=TASK_TYPE_CHOICES, db_index=True)
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    title = models.CharField(max_length=255)
    total = models.PositiveIntegerField(default=0)
    completed = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    current_step = models.CharField(max_length=255, blank=True, default='')
    celery_task_id = models.CharField(max_length=255, blank=True, default='', db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    result_url = models.CharField(max_length=500, blank=True, default='')
    error_message = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='background_tasks',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'created_at'], name='dashboard_task_status_idx'),
            models.Index(fields=['task_type', 'created_at'], name='dashboard_task_type_idx'),
        ]

    def __str__(self):
        return self.title

    @property
    def active(self):
        return self.status in {self.STATUS_PENDING, self.STATUS_RUNNING}

    @property
    def done_count(self):
        return self.completed + self.failed_count

    @property
    def percent(self):
        if not self.total:
            return 0
        return min(100, int(self.done_count * 100 / self.total))

    @property
    def status_label(self):
        return dict(self.STATUS_CHOICES).get(self.status, self.status)

    @property
    def task_type_label(self):
        return dict(self.TASK_TYPE_CHOICES).get(self.task_type, self.task_type)

    @property
    def status_badge_class(self):
        if self.status == self.STATUS_DONE:
            return 'bg-success'
        if self.status == self.STATUS_FAILED:
            return 'bg-danger'
        if self.status == self.STATUS_STOPPED:
            return 'bg-secondary'
        if self.status == self.STATUS_PENDING:
            return 'bg-warning text-dark'
        return 'bg-info'
```

- [ ] **Step 4: Add helper functions**

Create `src/apps/dashboard/background_tasks.py`:

```python
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import BackgroundTask


def _task_id(task_or_id):
    return task_or_id.id if isinstance(task_or_id, BackgroundTask) else task_or_id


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
        current_step=current_step,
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
        task.current_step = current_step
        task.save(update_fields=['completed', 'failed_count', 'status', 'current_step', 'updated_at'])
        return task


def mark_task_done(task_or_id, result_url=''):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).update(
        status=BackgroundTask.STATUS_DONE,
        result_url=result_url or '',
        completed_at=timezone.now(),
        updated_at=timezone.now(),
    )


def mark_task_failed(task_or_id, error_message):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).update(
        status=BackgroundTask.STATUS_FAILED,
        error_message=(error_message or '')[:1000],
        completed_at=timezone.now(),
        updated_at=timezone.now(),
    )


def mark_task_stopped(task_or_id):
    BackgroundTask.objects.filter(id=_task_id(task_or_id)).update(
        status=BackgroundTask.STATUS_STOPPED,
        completed_at=timezone.now(),
        updated_at=timezone.now(),
    )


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
        'result_url': task.result_url,
        'detail_url': reverse('background_task_detail', args=[task.id]),
        'created_by': task.created_by.username if task.created_by else '',
        'created_at': task.created_at.strftime('%Y-%m-%d %H:%M:%S') if task.created_at else '',
        'updated_at': task.updated_at.strftime('%Y-%m-%d %H:%M:%S') if task.updated_at else '',
        'completed_at': task.completed_at.strftime('%Y-%m-%d %H:%M:%S') if task.completed_at else '',
    }
```

- [ ] **Step 5: Create migrations**

Run:

```powershell
New-Item -ItemType Directory -Force src\apps\dashboard\migrations
New-Item -ItemType File -Force src\apps\dashboard\migrations\__init__.py
python src\manage.py makemigrations dashboard
```

Expected: `0001_background_task.py` is generated.

- [ ] **Step 6: Run model/helper tests**

Run:

```powershell
python -m pytest tests/test_background_tasks.py -q
```

Expected: all tests in `tests/test_background_tasks.py` pass.

- [ ] **Step 7: Commit**

Run:

```powershell
git add src\apps\dashboard\models.py src\apps\dashboard\background_tasks.py src\apps\dashboard\migrations tests\test_background_tasks.py
git commit -m "feat: add background task model"
```

---

### Task 2: Add Task Center Views, URLs, Templates, And Realtime Polling

**Files:**
- Modify: `src/apps/dashboard/views.py`
- Modify: `src/apps/dashboard/urls.py`
- Modify: `src/apps/dashboard/templates/dashboard/base.html`
- Create: `src/apps/dashboard/templates/dashboard/background_task_list.html`
- Create: `src/apps/dashboard/templates/dashboard/background_task_detail.html`
- Modify: `src/apps/dashboard/templates/dashboard/product_list.html`
- Test: `tests/test_background_tasks.py`
- Test: `tests/test_product_list_pagination.py`

- [ ] **Step 1: Add failing view/API/template tests**

Append these tests to `tests/test_background_tasks.py`:

```python
from django.contrib.auth.models import User
from django.test import TestCase


class TestBackgroundTaskViews(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('taskadmin', 'taskadmin@test.com', 'test123')
        self.user.profile.role = 'admin'
        self.user.profile.save()
        self.client.force_login(self.user)

    def test_task_center_list_page_renders_realtime_shell(self):
        from apps.dashboard.models import BackgroundTask

        BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            status=BackgroundTask.STATUS_RUNNING,
            title='Direct 生成 2 个产品',
            total=2,
        )

        response = self.client.get('/tasks/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '后台任务')
        self.assertContains(response, 'data-task-center')
        self.assertContains(response, '/tasks/status/')
        self.assertNotContains(response, 'http-equiv="refresh"')

    def test_task_center_status_api_returns_recent_tasks_and_stats(self):
        from apps.dashboard.models import BackgroundTask

        BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            status=BackgroundTask.STATUS_RUNNING,
            title='Direct 生成',
            total=2,
            completed=1,
        )
        BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_TEXT_BACKFILL,
            status=BackgroundTask.STATUS_DONE,
            title='文本补全',
            total=1,
            completed=1,
        )

        response = self.client.get('/tasks/status/')

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['stats']['total'], 2)
        self.assertEqual(payload['stats']['active'], 1)
        self.assertEqual(payload['stats']['done'], 1)
        self.assertEqual(payload['tasks'][0]['title'], '文本补全')
        self.assertIn('detail_url', payload['tasks'][0])

    def test_task_detail_status_api_returns_single_task(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_POD_GENERATION,
            status=BackgroundTask.STATUS_RUNNING,
            title='POD 生成',
            total=4,
            completed=2,
            current_step='正在生成第 3 个产品',
        )

        response = self.client.get(f'/tasks/{task.id}/status/')

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['task']['id'], task.id)
        self.assertEqual(payload['task']['percent'], 50)
        self.assertEqual(payload['task']['current_step'], '正在生成第 3 个产品')
```

Append this test to `tests/test_product_list_pagination.py`:

```python
    def test_sidebar_places_background_tasks_below_product_library(self):
        template = Path('src/apps/dashboard/templates/dashboard/base.html').read_text(encoding='utf-8')

        product_index = template.index("{% url 'product_list' %}")
        task_index = template.index("{% url 'background_task_list' %}")
        export_index = template.index("{% url 'tiktok_export_job_list' %}")

        self.assertLess(product_index, task_index)
        self.assertLess(task_index, export_index)
        self.assertIn('<span>后台任务</span>', template)
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```powershell
python -m pytest tests/test_background_tasks.py::TestBackgroundTaskViews tests/test_product_list_pagination.py::TestProductListPagination::test_sidebar_places_background_tasks_below_product_library -q
```

Expected: failures because URLs, views, and nav link do not exist.

- [ ] **Step 3: Add views and JSON endpoints**

Add imports near existing imports in `src/apps/dashboard/views.py`:

```python
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_GET
```

If `HttpResponse` is already imported, change that import to include `JsonResponse`.

Add these view functions near the product views:

```python
def _background_task_queryset():
    from apps.dashboard.models import BackgroundTask

    return BackgroundTask.objects.select_related('created_by').order_by('-created_at')


def _background_task_stats(tasks_qs):
    from apps.dashboard.models import BackgroundTask

    return {
        'total': tasks_qs.count(),
        'active': tasks_qs.filter(status__in=[BackgroundTask.STATUS_PENDING, BackgroundTask.STATUS_RUNNING]).count(),
        'done': tasks_qs.filter(status=BackgroundTask.STATUS_DONE).count(),
        'failed': tasks_qs.filter(status=BackgroundTask.STATUS_FAILED).count(),
    }


@staff_required
def background_task_list(request):
    tasks_qs = _background_task_queryset()
    return render(request, 'dashboard/background_task_list.html', {
        'tasks': list(tasks_qs[:50]),
        'stats': _background_task_stats(tasks_qs),
    })


@staff_required
def background_task_detail(request, task_id):
    task = get_object_or_404(_background_task_queryset(), id=task_id)
    return render(request, 'dashboard/background_task_detail.html', {'task': task})


@staff_required
@require_GET
def background_task_status(request):
    from apps.dashboard.background_tasks import serialize_background_task

    tasks_qs = _background_task_queryset()
    tasks = [serialize_background_task(task) for task in tasks_qs[:50]]
    return JsonResponse({
        'stats': _background_task_stats(tasks_qs),
        'tasks': tasks,
        'has_active': any(task['active'] for task in tasks),
    })


@staff_required
@require_GET
def background_task_detail_status(request, task_id):
    from apps.dashboard.background_tasks import serialize_background_task

    task = get_object_or_404(_background_task_queryset(), id=task_id)
    return JsonResponse({'task': serialize_background_task(task)})
```

- [ ] **Step 4: Add URLs**

Add these paths to `src/apps/dashboard/urls.py` above product URLs:

```python
    # Background Tasks
    path('tasks/', views.background_task_list, name='background_task_list'),
    path('tasks/status/', views.background_task_status, name='background_task_status'),
    path('tasks/<int:task_id>/', views.background_task_detail, name='background_task_detail'),
    path('tasks/<int:task_id>/status/', views.background_task_detail_status, name='background_task_detail_status'),
```

- [ ] **Step 5: Add sidebar navigation**

In `src/apps/dashboard/templates/dashboard/base.html`, insert this link immediately after the product library link:

```html
        <a href="{% url 'background_task_list' %}" class="nav-link {% if 'background_task' in request.resolver_match.url_name %}active{% endif %}">
            <i class="bi bi-list-task"></i> <span>后台任务</span>
        </a>
```

- [ ] **Step 6: Add list template with fetch polling**

Create `src/apps/dashboard/templates/dashboard/background_task_list.html`:

```html
{% extends 'dashboard/base.html' %}
{% block title %}后台任务{% endblock %}
{% block content %}
<div class="topbar">
    <h5><i class="bi bi-list-task"></i> 后台任务</h5>
    <a href="{% url 'product_list' %}" class="btn btn-sm btn-outline-secondary rounded-pill">
        <i class="bi bi-arrow-left"></i> 产品库
    </a>
</div>

<div class="row g-3 mb-3" data-task-stats>
    <div class="col-md-3"><div class="stat-card"><div class="icon bg-primary-subtle text-primary"><i class="bi bi-list-task"></i></div><div><div class="value" data-stat="total">{{ stats.total }}</div><div class="label">全部任务</div></div></div></div>
    <div class="col-md-3"><div class="stat-card"><div class="icon bg-info-subtle text-info"><i class="bi bi-hourglass-split"></i></div><div><div class="value" data-stat="active">{{ stats.active }}</div><div class="label">进行中</div></div></div></div>
    <div class="col-md-3"><div class="stat-card"><div class="icon bg-success-subtle text-success"><i class="bi bi-check2-circle"></i></div><div><div class="value" data-stat="done">{{ stats.done }}</div><div class="label">已完成</div></div></div></div>
    <div class="col-md-3"><div class="stat-card"><div class="icon bg-danger-subtle text-danger"><i class="bi bi-exclamation-triangle"></i></div><div><div class="value" data-stat="failed">{{ stats.failed }}</div><div class="label">失败</div></div></div></div>
</div>

<div class="card-table" data-task-center data-status-url="{% url 'background_task_status' %}">
    <div class="card-header">
        <h6>任务列表</h6>
        <span class="text-muted small" data-refresh-label>实时更新中</span>
    </div>
    <div class="table-responsive">
        <table class="table table-hover align-middle">
            <thead>
                <tr>
                    <th>任务</th>
                    <th>类型</th>
                    <th>状态</th>
                    <th style="min-width:180px;">进度</th>
                    <th>当前步骤</th>
                    <th>创建人</th>
                    <th>创建时间</th>
                    <th>完成时间</th>
                    <th class="text-end">操作</th>
                </tr>
            </thead>
            <tbody data-task-rows>
                {% for task in tasks %}
                <tr data-task-id="{{ task.id }}">
                    <td><strong>{{ task.title }}</strong></td>
                    <td>{{ task.task_type_label }}</td>
                    <td><span class="badge {{ task.status_badge_class }}">{{ task.status_label }}</span></td>
                    <td>
                        <div class="d-flex justify-content-between small mb-1"><span>{{ task.done_count }} / {{ task.total }}</span><span>{{ task.percent }}%</span></div>
                        <div class="progress" style="height:8px;"><div class="progress-bar" style="width: {{ task.percent }}%;"></div></div>
                    </td>
                    <td>{{ task.current_step|default:'-' }}</td>
                    <td>{% if task.created_by %}{{ task.created_by.username }}{% else %}<span class="text-muted">-</span>{% endif %}</td>
                    <td>{{ task.created_at|date:'Y-m-d H:i:s' }}</td>
                    <td>{% if task.completed_at %}{{ task.completed_at|date:'Y-m-d H:i:s' }}{% else %}<span class="text-muted">-</span>{% endif %}</td>
                    <td class="text-end"><a href="{% url 'background_task_detail' task.id %}" class="btn btn-sm btn-outline-primary rounded-pill">查看</a></td>
                </tr>
                {% empty %}
                <tr data-empty-row><td colspan="9" class="text-center py-5 text-muted">还没有后台任务。</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>

<script>
(function() {
    const root = document.querySelector('[data-task-center]');
    if (!root) return;
    const rows = root.querySelector('[data-task-rows]');
    const statusUrl = root.dataset.statusUrl;
    const refreshLabel = root.querySelector('[data-refresh-label]');
    const escapeHtml = (value) => String(value || '').replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
    function renderTask(task) {
        const action = task.result_url
            ? `<a href="${escapeHtml(task.result_url)}" class="btn btn-sm btn-success rounded-pill">打开结果</a>`
            : `<a href="${escapeHtml(task.detail_url)}" class="btn btn-sm btn-outline-primary rounded-pill">查看</a>`;
        return `
            <tr data-task-id="${task.id}">
                <td><strong>${escapeHtml(task.title)}</strong></td>
                <td>${escapeHtml(task.task_type_label)}</td>
                <td><span class="badge ${escapeHtml(task.status_badge_class)}">${escapeHtml(task.status_label)}</span></td>
                <td>
                    <div class="d-flex justify-content-between small mb-1"><span>${task.done_count} / ${task.total}</span><span>${task.percent}%</span></div>
                    <div class="progress" style="height:8px;"><div class="progress-bar" style="width:${task.percent}%;"></div></div>
                </td>
                <td>${escapeHtml(task.current_step || '-')}</td>
                <td>${escapeHtml(task.created_by || '-')}</td>
                <td>${escapeHtml(task.created_at)}</td>
                <td>${escapeHtml(task.completed_at || '-')}</td>
                <td class="text-end">${action}</td>
            </tr>`;
    }
    async function refresh() {
        const response = await fetch(statusUrl, {headers: {'X-Requested-With': 'fetch'}});
        if (!response.ok) return;
        const payload = await response.json();
        document.querySelector('[data-stat="total"]').textContent = payload.stats.total;
        document.querySelector('[data-stat="active"]').textContent = payload.stats.active;
        document.querySelector('[data-stat="done"]').textContent = payload.stats.done;
        document.querySelector('[data-stat="failed"]').textContent = payload.stats.failed;
        rows.innerHTML = payload.tasks.length
            ? payload.tasks.map(renderTask).join('')
            : '<tr data-empty-row><td colspan="9" class="text-center py-5 text-muted">还没有后台任务。</td></tr>';
        if (!payload.has_active) {
            refreshLabel.textContent = '没有进行中的任务';
            clearInterval(timer);
        }
    }
    const timer = setInterval(refresh, 2000);
})();
</script>
{% endblock %}
```

- [ ] **Step 7: Add detail template with fetch polling**

Create `src/apps/dashboard/templates/dashboard/background_task_detail.html`:

```html
{% extends 'dashboard/base.html' %}
{% block title %}后台任务详情{% endblock %}
{% block content %}
<div class="topbar">
    <h5><i class="bi bi-list-task"></i> 后台任务详情</h5>
    <a href="{% url 'background_task_list' %}" class="btn btn-sm btn-outline-secondary rounded-pill">
        <i class="bi bi-arrow-left"></i> 后台任务
    </a>
</div>

<div class="card-table p-3" data-task-detail data-status-url="{% url 'background_task_detail_status' task.id %}">
    <div class="d-flex justify-content-between align-items-start mb-3">
        <div>
            <h5 class="mb-1" data-field="title">{{ task.title }}</h5>
            <div class="text-muted small"><span data-field="task_type_label">{{ task.task_type_label }}</span> · <span data-field="created_at">{{ task.created_at|date:'Y-m-d H:i:s' }}</span></div>
        </div>
        <span class="badge {{ task.status_badge_class }}" data-field="status_label">{{ task.status_label }}</span>
    </div>

    <div class="mb-3">
        <div class="d-flex justify-content-between small mb-1">
            <span data-field="done_count">{{ task.done_count }}</span><span><span data-field="percent">{{ task.percent }}</span>%</span>
        </div>
        <div class="progress" style="height:12px;"><div class="progress-bar" data-field="progress_bar" style="width: {{ task.percent }}%;"></div></div>
    </div>

    <div class="row g-3">
        <div class="col-md-3"><div class="stat-card"><div><div class="value" data-field="total">{{ task.total }}</div><div class="label">总数</div></div></div></div>
        <div class="col-md-3"><div class="stat-card"><div><div class="value" data-field="completed">{{ task.completed }}</div><div class="label">成功</div></div></div></div>
        <div class="col-md-3"><div class="stat-card"><div><div class="value" data-field="failed_count">{{ task.failed_count }}</div><div class="label">失败</div></div></div></div>
        <div class="col-md-3"><div class="stat-card"><div><div class="value" data-field="completed_at">{% if task.completed_at %}{{ task.completed_at|date:'H:i:s' }}{% else %}-{% endif %}</div><div class="label">完成时间</div></div></div></div>
    </div>

    <hr>
    <p class="mb-1"><strong>当前步骤：</strong><span data-field="current_step">{{ task.current_step|default:'-' }}</span></p>
    <p class="mb-1 text-danger" data-error {% if not task.error_message %}style="display:none"{% endif %}><strong>错误：</strong><span data-field="error_message">{{ task.error_message }}</span></p>
    <p class="mb-0" data-result {% if not task.result_url %}style="display:none"{% endif %}><a href="{{ task.result_url }}" class="btn btn-sm btn-success rounded-pill">打开结果</a></p>
</div>

<script>
(function() {
    const root = document.querySelector('[data-task-detail]');
    if (!root) return;
    const statusUrl = root.dataset.statusUrl;
    function setText(name, value) {
        const el = root.querySelector(`[data-field="${name}"]`);
        if (el) el.textContent = value || '-';
    }
    async function refresh() {
        const response = await fetch(statusUrl, {headers: {'X-Requested-With': 'fetch'}});
        if (!response.ok) return;
        const task = (await response.json()).task;
        setText('title', task.title);
        setText('task_type_label', task.task_type_label);
        setText('status_label', task.status_label);
        setText('done_count', `${task.done_count} / ${task.total}`);
        setText('percent', task.percent);
        setText('total', task.total);
        setText('completed', task.completed);
        setText('failed_count', task.failed_count);
        setText('completed_at', task.completed_at || '-');
        setText('current_step', task.current_step || '-');
        setText('error_message', task.error_message || '');
        const bar = root.querySelector('[data-field="progress_bar"]');
        if (bar) bar.style.width = `${task.percent}%`;
        const badge = root.querySelector('[data-field="status_label"]');
        if (badge) badge.className = `badge ${task.status_badge_class}`;
        const error = root.querySelector('[data-error]');
        if (error) error.style.display = task.error_message ? '' : 'none';
        const result = root.querySelector('[data-result]');
        if (result) {
            result.style.display = task.result_url ? '' : 'none';
            result.innerHTML = task.result_url ? `<a href="${task.result_url}" class="btn btn-sm btn-success rounded-pill">打开结果</a>` : '';
        }
        if (!task.active) clearInterval(timer);
    }
    const timer = setInterval(refresh, 1000);
})();
</script>
{% endblock %}
```

- [ ] **Step 8: Add product list link**

In `src/apps/dashboard/templates/dashboard/product_list.html`, inside the topbar button group, add:

```html
        <a href="{% url 'background_task_list' %}" class="btn btn-outline-primary rounded-pill">
            <i class="bi bi-list-task"></i> 后台任务
        </a>
```

- [ ] **Step 9: Run view/template tests**

Run:

```powershell
python -m pytest tests/test_background_tasks.py tests/test_product_list_pagination.py -q
python src\manage.py check
```

Expected: tests pass and Django system check reports no issues.

- [ ] **Step 10: Commit**

Run:

```powershell
git add src\apps\dashboard\views.py src\apps\dashboard\urls.py src\apps\dashboard\templates\dashboard\base.html src\apps\dashboard\templates\dashboard\background_task_list.html src\apps\dashboard\templates\dashboard\background_task_detail.html src\apps\dashboard\templates\dashboard\product_list.html tests\test_background_tasks.py tests\test_product_list_pagination.py
git commit -m "feat: add background task center"
```

---

### Task 3: Wire Product Generation Celery Tasks To `BackgroundTask`

**Files:**
- Modify: `src/apps/dashboard/views.py`
- Modify: `src/apps/dashboard/tasks.py`
- Modify: `tests/test_deferred_generation_jobs.py`
- Modify: `tests/test_background_tasks.py`

- [ ] **Step 1: Write failing tests for product task creation**

In `tests/test_deferred_generation_jobs.py`, update existing Celery enqueue tests to assert a `BackgroundTask` is created.

For direct create, extend `test_direct_create_queues_local_jobs_without_creating_products`:

```python
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.get()
        self.assertEqual(task.task_type, BackgroundTask.TYPE_PRODUCT_GENERATION)
        self.assertEqual(task.total, 3)
        self.assertEqual(task.created_by, self.user)
        self.assertEqual(task.metadata['job_file'], 'jobs.json')
        enqueue_batch.assert_called_once_with(jobs, 'jobs.json', task.id)
```

For source image create, extend `test_source_image_create_queues_local_jobs_without_creating_products`:

```python
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.get()
        self.assertEqual(task.task_type, BackgroundTask.TYPE_PRODUCT_GENERATION)
        self.assertEqual(task.total, 1)
        self.assertEqual(task.metadata['job_file'], 'jobs.json')
        enqueue_batch.assert_called_once_with(jobs, 'jobs.json', task.id)
```

For text backfill, extend `test_backfill_text_accepts_completed_products_with_missing_title`:

```python
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.get()
        self.assertEqual(task.task_type, BackgroundTask.TYPE_TEXT_BACKFILL)
        self.assertEqual(task.total, 1)
        enqueue_batch.assert_called_once_with([product.id], task.id)
```

For regenerate, batch regenerate, and generate all, assert `BackgroundTask` exists and `enqueue_product_generation` receives `background_task_id`:

```python
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.get()
        self.assertEqual(task.total, 1)
        enqueue_generation.assert_called_once_with(product.id, task.id)
```

Batch regenerate should assert all calls share the same task id:

```python
        task = BackgroundTask.objects.get()
        self.assertEqual(task.total, 2)
        self.assertEqual(
            [call.args for call in enqueue_generation.call_args_list],
            [(first.id, task.id), (second.id, task.id)],
        )
```

- [ ] **Step 2: Write failing tests for task progress reporting**

Append to `tests/test_background_tasks.py`:

```python
class TestProductGenerationBackgroundProgress(TestCase):
    def test_deferred_generation_batch_updates_background_task_progress(self):
        from apps.dashboard.models import BackgroundTask
        import apps.dashboard.views as views

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='Direct 生成',
            total=2,
        )
        jobs = [
            {'job_index': 1, 'job_type': 'direct'},
            {'job_index': 2, 'job_type': 'direct'},
        ]

        with patch('apps.dashboard.views._run_deferred_direct_generation', side_effect=[101, 102]), \
             patch('apps.dashboard.views._update_generation_job_file'):
            views._run_deferred_generation_batch(jobs, job_file='', background_task_id=task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(task.completed, 2)
        self.assertEqual(task.failed_count, 0)
        self.assertEqual(task.percent, 100)

    def test_deferred_generation_batch_counts_failed_items(self):
        from apps.dashboard.models import BackgroundTask
        import apps.dashboard.views as views

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='Direct 生成',
            total=2,
        )
        jobs = [
            {'job_index': 1, 'job_type': 'direct'},
            {'job_index': 2, 'job_type': 'direct'},
        ]

        with patch('apps.dashboard.views._run_deferred_direct_generation', side_effect=[101, RuntimeError('bad image')]), \
             patch('apps.dashboard.views._update_generation_job_file'):
            views._run_deferred_generation_batch(jobs, job_file='', background_task_id=task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(task.completed, 1)
        self.assertEqual(task.failed_count, 1)
        self.assertIn('完成 1', task.current_step)
```

- [ ] **Step 3: Run tests to verify they fail**

Run:

```powershell
python -m pytest tests/test_deferred_generation_jobs.py::TestDeferredProductCreation tests/test_background_tasks.py::TestProductGenerationBackgroundProgress -q
```

Expected: failures because product views do not create `BackgroundTask`, enqueue signatures do not accept ids, and batch functions do not update progress.

- [ ] **Step 4: Update enqueue functions and Celery task signatures**

In `src/apps/dashboard/views.py`, change enqueue wrappers:

```python
def enqueue_product_generation(product_id, background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import generate_product_task

    result = generate_product_task.delay(product_id, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def enqueue_deferred_generation_batch(jobs, job_file='', background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import run_deferred_generation_batch_task

    result = run_deferred_generation_batch_task.delay(jobs, job_file, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def enqueue_deferred_pod_generation_batch(jobs, job_file='', background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import run_deferred_pod_generation_batch_task

    result = run_deferred_pod_generation_batch_task.delay(jobs, job_file, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def enqueue_text_backfill_batch(product_ids, background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import run_text_backfill_batch_task

    result = run_text_backfill_batch_task.delay(product_ids, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result
```

In `src/apps/dashboard/tasks.py`, update signatures:

```python
@shared_task
def generate_product_task(product_id, background_task_id=None):
    ...

@shared_task
def run_deferred_generation_batch_task(jobs, job_file='', background_task_id=None):
    ...

@shared_task
def run_deferred_pod_generation_batch_task(jobs, job_file='', background_task_id=None):
    ...

@shared_task
def run_text_backfill_batch_task(product_ids, background_task_id=None):
    ...
```

Each task should pass the id into the existing runner:

```python
views._run_deferred_generation_batch(jobs, job_file, background_task_id=background_task_id)
```

- [ ] **Step 5: Create background tasks in product entry views**

Add import inside each view block, not at top level:

```python
from apps.dashboard.background_tasks import create_background_task
from apps.dashboard.models import BackgroundTask
```

For direct product create after `job_file`:

```python
background_task = create_background_task(
    task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
    title=f'Direct 生成 {total} 个产品',
    total=total,
    created_by=request.user,
    metadata={'job_file': job_file, 'mode': 'direct'},
)
enqueue_deferred_generation_batch(jobs, job_file, background_task.id)
```

For POD create:

```python
background_task = create_background_task(
    task_type=BackgroundTask.TYPE_POD_GENERATION,
    title=f'POD 生成 {total} 个产品',
    total=total,
    created_by=request.user,
    metadata={'job_file': job_file, 'mode': 'pod'},
)
enqueue_deferred_pod_generation_batch(jobs, job_file, background_task.id)
```

For image asset product create:

```python
background_task = create_background_task(
    task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
    title=f'素材图生成 {len(jobs)} 个产品',
    total=len(jobs),
    created_by=request.user,
    metadata={'job_file': job_file, 'mode': 'source_image'},
)
enqueue_deferred_generation_batch(jobs, job_file, background_task.id)
```

For text backfill:

```python
background_task = create_background_task(
    task_type=BackgroundTask.TYPE_TEXT_BACKFILL,
    title=f'文本补全 {len(product_ids)} 个产品',
    total=len(product_ids),
    created_by=request.user,
    metadata={'product_ids': product_ids},
)
enqueue_text_backfill_batch(product_ids, background_task.id)
```

For single regenerate:

```python
background_task = create_background_task(
    task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
    title=f'重新生成产品 #{p.id}',
    total=1,
    created_by=request.user,
    metadata={'product_ids': [p.id]},
)
enqueue_product_generation(p.id, background_task.id)
```

For batch regenerate and generate all, create one task with `total=len(products)` and pass the same id into each `enqueue_product_generation`.

- [ ] **Step 6: Update runner functions to report progress**

Change function signatures in `src/apps/dashboard/views.py`:

```python
def _run_deferred_generation_batch(jobs, job_file='', background_task_id=None):
def _run_deferred_pod_generation_batch(jobs, job_file='', background_task_id=None):
def _run_text_backfill_batch(product_ids, max_workers=None, background_task_id=None):
```

At the start of each function:

```python
from apps.dashboard.background_tasks import (
    increment_task_progress,
    mark_task_done,
    mark_task_running,
    mark_task_stopped,
)

if background_task_id:
    mark_task_running(background_task_id, current_step='任务已开始')
```

After each successful item:

```python
if background_task_id:
    increment_task_progress(
        background_task_id,
        succeeded=True,
        current_step=f'已完成 {idx}/{total}',
    )
```

After each failed item:

```python
if background_task_id:
    increment_task_progress(
        background_task_id,
        succeeded=False,
        current_step=f'失败 {idx}/{total}: {str(e)[:120]}',
    )
```

When stop is requested:

```python
if background_task_id:
    mark_task_stopped(background_task_id)
```

At function end, if not stopped:

```python
if background_task_id:
    mark_task_done(background_task_id, result_url='/products/')
```

For `_run_text_backfill_batch`, increment inside the `as_completed` loop after `ok` is known.

- [ ] **Step 7: Update single product task progress**

In `src/apps/dashboard/tasks.py`, inside `generate_product_task`, wrap the runner:

```python
from apps.dashboard.background_tasks import increment_task_progress, mark_task_done, mark_task_failed, mark_task_running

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
        mark_task_done(background_task_id, result_url='/products/')
except Exception as exc:
    if background_task_id:
        increment_task_progress(background_task_id, succeeded=False, current_step=f'产品 #{product_id} 失败')
        mark_task_failed(background_task_id, str(exc))
    raise
```

When multiple single product tasks share one `BackgroundTask`, do not call `mark_task_done` from every child after implementation. Instead, add helper `complete_task_if_finished(background_task_id, result_url='/products/')` in `background_tasks.py`:

```python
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
```

Use `complete_task_if_finished` for single product Celery tasks after incrementing progress.

- [ ] **Step 8: Run product generation integration tests**

Run:

```powershell
python -m pytest tests/test_deferred_generation_jobs.py tests/test_background_tasks.py -q
python src\manage.py check
```

Expected: tests pass and system check reports no issues.

- [ ] **Step 9: Commit**

Run:

```powershell
git add src\apps\dashboard\views.py src\apps\dashboard\tasks.py src\apps\dashboard\background_tasks.py tests\test_deferred_generation_jobs.py tests\test_background_tasks.py
git commit -m "feat: track product generation background tasks"
```

---

### Task 4: Wire TikTok Export Jobs To Task Center And Remove Full-Page Refresh

**Files:**
- Modify: `src/apps/export_app/tiktok_export_jobs.py`
- Modify: `src/apps/dashboard/templates/dashboard/tiktok_export_job_list.html`
- Modify: `tests/test_tiktok_export.py`
- Modify: `tests/test_background_tasks.py`

- [ ] **Step 1: Write failing TikTok export task tests**

In `tests/test_tiktok_export.py`, extend `test_export_count_selects_unexported_products_by_default` with:

```python
        from apps.dashboard.models import BackgroundTask

        background_task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_TIKTOK_EXPORT)
        self.assertEqual(background_task.total, len(job.product_ids))
        self.assertEqual(background_task.metadata['tiktok_export_job_id'], job.id)
        self.assertEqual(background_task.created_by, self.user)
```

In `test_process_tiktok_export_job_generates_xlsx_and_marks_ready_variant_used`, after processing:

```python
        from apps.dashboard.models import BackgroundTask

        background_task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_TIKTOK_EXPORT)
        self.assertEqual(background_task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(background_task.completed, len(job.product_ids))
        self.assertIn(f'/exports/tiktok/{job.id}/download/', background_task.result_url)
```

Add a template test:

```python
    def test_tiktok_export_job_list_uses_fetch_progress_not_meta_refresh(self):
        template = Path('src/apps/dashboard/templates/dashboard/tiktok_export_job_list.html').read_text(encoding='utf-8')

        self.assertNotIn('http-equiv="refresh"', template)
        self.assertIn('fetch(', template)
        self.assertIn("{% url 'background_task_status' %}", template)
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```powershell
python -m pytest tests/test_tiktok_export.py::TestTikTokExportJobs -q
```

Expected: failures because TikTok export does not create/update `BackgroundTask` and template still uses meta refresh.

- [ ] **Step 3: Create `BackgroundTask` when export job is created**

In `src/apps/export_app/tiktok_export_jobs.py`, update `create_tiktok_export_job` after creating `TikTokExportJob`:

```python
    from apps.dashboard.background_tasks import create_background_task
    from apps.dashboard.models import BackgroundTask

    background_task = create_background_task(
        task_type=BackgroundTask.TYPE_TIKTOK_EXPORT,
        title=f'TikTok 导出 {len(job.product_ids)} 个产品',
        total=len(job.product_ids),
        created_by=created_by,
        metadata={'tiktok_export_job_id': job.id, 'product_ids': job.product_ids},
    )
    metadata = dict(background_task.metadata or {})
    metadata['tiktok_export_job_id'] = job.id
    background_task.metadata = metadata
    background_task.save(update_fields=['metadata', 'updated_at'])
```

Then pass `background_task.id` into enqueue:

```python
    enqueue_tiktok_export_job(job.id, background_task.id)
```

Update enqueue signature:

```python
def enqueue_tiktok_export_job(job_id, background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from .tasks import process_tiktok_export_job

    result = process_tiktok_export_job.delay(job_id, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
```

- [ ] **Step 4: Update Celery task and processing function**

In `src/apps/export_app/tasks.py`:

```python
@shared_task(bind=True, max_retries=None)
def process_tiktok_export_job(self, job_id, background_task_id=None):
    ...
    job = process_tiktok_export_job_now(job_id, background_task_id=background_task_id)
```

In `src/apps/export_app/tiktok_export_jobs.py`:

```python
def process_tiktok_export_job_now(job_id, background_task_id=None):
```

At start:

```python
    from apps.dashboard.background_tasks import increment_task_progress, mark_task_done, mark_task_failed, mark_task_running
```

When status becomes exporting:

```python
        if background_task_id:
            mark_task_running(background_task_id, current_step='正在生成 TikTok XLSX')
```

After export bytes are built and product export counts updated:

```python
        if background_task_id:
            for _ in job.product_ids:
                increment_task_progress(background_task_id, succeeded=True, current_step='TikTok XLSX 已生成')
            mark_task_done(background_task_id, result_url=f'/exports/tiktok/{job.id}/download/')
```

In exception:

```python
        if background_task_id:
            mark_task_failed(background_task_id, str(exc))
```

- [ ] **Step 5: Replace export page meta refresh**

Remove this block from `src/apps/dashboard/templates/dashboard/tiktok_export_job_list.html`:

```html
{% block extra_head %}
{% if has_active_jobs %}
<meta http-equiv="refresh" content="5">
{% endif %}
{% endblock %}
```

Add a small link and refresh label in the header:

```html
<a href="{% url 'background_task_list' %}" class="btn btn-sm btn-outline-primary rounded-pill">
    <i class="bi bi-list-task"></i> 后台任务
</a>
```

Add a lightweight script that refreshes when there are active jobs:

```html
{% if has_active_jobs %}
<script>
(function() {
    const statusUrl = "{% url 'background_task_status' %}";
    const timer = setInterval(async function() {
        const response = await fetch(statusUrl, {headers: {'X-Requested-With': 'fetch'}});
        if (!response.ok) return;
        const payload = await response.json();
        if (!payload.has_active) {
            clearInterval(timer);
            window.location.reload();
        }
    }, 2000);
})();
</script>
{% endif %}
```

This still reloads once when all active jobs finish so download buttons appear, but avoids fixed full-page refresh every 5 seconds while tasks are running. Task center itself provides fully local row updates.

- [ ] **Step 6: Run TikTok export tests**

Run:

```powershell
python -m pytest tests/test_tiktok_export.py tests/test_background_tasks.py -q
python src\manage.py check
```

Expected: tests pass and system check reports no issues.

- [ ] **Step 7: Commit**

Run:

```powershell
git add src\apps\export_app\tiktok_export_jobs.py src\apps\export_app\tasks.py src\apps\dashboard\templates\dashboard\tiktok_export_job_list.html tests\test_tiktok_export.py tests\test_background_tasks.py
git commit -m "feat: track tiktok export background tasks"
```

---

### Task 5: Wire TikTok Image Variant Refresh To Task Center

**Files:**
- Modify: `src/apps/export_app/tiktok_image_variants.py`
- Modify: `src/apps/export_app/tasks.py`
- Modify: `src/apps/dashboard/templates/dashboard/tiktok_profile_list.html`
- Modify: `tests/test_tiktok_export.py`

- [ ] **Step 1: Write failing image variant task tests**

In `tests/test_tiktok_export.py`, extend `test_profile_refresh_variants_queues_task_and_marks_progress`:

```python
        from apps.dashboard.models import BackgroundTask

        background_task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_TIKTOK_VARIANT_REFRESH)
        self.assertEqual(background_task.total, len(variant.metadata['source_urls']))
        self.assertEqual(background_task.metadata['profile_id'], profile.id)
        self.assertEqual(background_task.metadata['variant_id'], variant.id)
```

Extend the image variant processing test to assert progress is mirrored:

```python
        background_task.refresh_from_db()
        self.assertEqual(background_task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(background_task.completed, background_task.total)
```

Update `test_profile_list_shows_refresh_variant_progress` to expect no full-page refresh and a task-center polling hook:

```python
        self.assertNotContains(resp, 'http-equiv="refresh"')
        self.assertContains(resp, '/tasks/status/')
        self.assertContains(resp, '后台任务')
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```powershell
python -m pytest tests/test_tiktok_export.py -q
```

Expected: failures because variant refresh does not create/update `BackgroundTask`.

- [ ] **Step 3: Create task on refresh enqueue**

In `src/apps/export_app/tiktok_image_variants.py`, update `dispatch_tiktok_image_variant_refresh`:

```python
def dispatch_tiktok_image_variant_refresh(profile_id, background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from .tasks import refresh_tiktok_image_variants_task

    result = refresh_tiktok_image_variants_task.delay(profile_id, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
```

Update `enqueue_tiktok_image_variant_refresh`:

```python
def enqueue_tiktok_image_variant_refresh(profile_id):
    from apps.dashboard.background_tasks import create_background_task
    from apps.dashboard.models import BackgroundTask

    variant = mark_tiktok_image_variant_refresh_queued(profile_id)
    profile = variant.profile
    source_urls = (variant.metadata or {}).get('source_urls') or {}
    background_task = create_background_task(
        task_type=BackgroundTask.TYPE_TIKTOK_VARIANT_REFRESH,
        title=f'TikTok 图片变体刷新：{profile.name}',
        total=len(source_urls),
        metadata={'profile_id': profile.id, 'variant_id': variant.id},
    )
    dispatch_tiktok_image_variant_refresh(profile_id, background_task.id)
```

Update `test_manual_refresh_variants_queues_profile_refresh` patched assertion:

```python
        background_task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_TIKTOK_VARIANT_REFRESH)
        mocked.assert_called_once_with(self.profile.id, background_task.id)
```

- [ ] **Step 4: Update Celery task signature**

In `src/apps/export_app/tasks.py`:

```python
@shared_task
def refresh_tiktok_image_variants_task(profile_id, background_task_id=None):
    variant = refresh_tiktok_image_variants(profile_id, background_task_id=background_task_id)
    return variant.id
```

In `src/apps/export_app/tiktok_image_variants.py`, update:

```python
def refresh_tiktok_image_variants(profile_id, background_task_id=None):
```

At start:

```python
from apps.dashboard.background_tasks import increment_task_progress, mark_task_done, mark_task_failed, mark_task_running
```

When refresh starts:

```python
if background_task_id:
    mark_task_running(background_task_id, current_step='正在刷新图片变体')
```

After each field succeeds:

```python
if background_task_id:
    increment_task_progress(background_task_id, succeeded=True, current_step=f'已刷新 {field_name}')
```

After each field fails:

```python
if background_task_id:
    increment_task_progress(background_task_id, succeeded=False, current_step=f'{field_name} 刷新失败')
```

When variant status becomes ready:

```python
if background_task_id:
    mark_task_done(background_task_id)
```

In exception handler:

```python
if background_task_id:
    mark_task_failed(background_task_id, str(exc))
```

- [ ] **Step 5: Replace TikTok profile page meta refresh**

Remove this block from `src/apps/dashboard/templates/dashboard/tiktok_profile_list.html`:

```html
{% block extra_head %}
{% if has_refreshing_variants %}
<meta http-equiv="refresh" content="5">
{% endif %}
{% endblock %}
```

Add a task-center link beside “新建配置”:

```html
    <div class="d-flex gap-2">
        <a href="{% url 'background_task_list' %}" class="btn btn-outline-primary rounded-pill btn-sm">
            <i class="bi bi-list-task"></i> 后台任务
        </a>
        <a href="{% url 'tiktok_profile_create' %}" class="btn btn-primary rounded-pill btn-sm">
            <i class="bi bi-plus-lg"></i> 新建配置
        </a>
    </div>
```

Add this script before `{% endblock %}`:

```html
{% if has_refreshing_variants %}
<script>
(function() {
    const statusUrl = "{% url 'background_task_status' %}";
    const timer = setInterval(async function() {
        const response = await fetch(statusUrl, {headers: {'X-Requested-With': 'fetch'}});
        if (!response.ok) return;
        const payload = await response.json();
        const hasVariantRefresh = payload.tasks.some((task) => task.task_type === 'tiktok_variant_refresh' && task.active);
        if (!hasVariantRefresh) {
            clearInterval(timer);
            window.location.reload();
        }
    }, 2000);
})();
</script>
{% endif %}
```

- [ ] **Step 6: Run variant tests**

Run:

```powershell
python -m pytest tests/test_tiktok_export.py -q
python src\manage.py check
```

Expected: tests pass and system check reports no issues.

- [ ] **Step 7: Commit**

Run:

```powershell
git add src\apps\export_app\tiktok_image_variants.py src\apps\export_app\tasks.py src\apps\dashboard\templates\dashboard\tiktok_profile_list.html tests\test_tiktok_export.py
git commit -m "feat: track tiktok variant refresh tasks"
```

---

### Task 6: Final Verification And Cleanup

**Files:**
- Verify: all files changed by previous tasks

- [ ] **Step 1: Run full test suite**

Run:

```powershell
python -m pytest -q
```

Expected: all tests pass.

- [ ] **Step 2: Run Django checks and migration check**

Run:

```powershell
python src\manage.py check
python src\manage.py makemigrations --check --dry-run
```

Expected:

- `System check identified no issues`
- `No changes detected`

- [ ] **Step 3: Check for unwanted meta refresh on task pages**

Run:

```powershell
rg -n "http-equiv=\"refresh\"|meta http-equiv" src\apps\dashboard\templates
```

Expected: no match in background task templates or TikTok export job list. Category task pages may still use existing progress UI if not part of this implementation.

- [ ] **Step 4: Check git status**

Run:

```powershell
git status --short
```

Expected: clean working tree.

- [ ] **Step 5: Manual smoke test with dev server and Celery worker**

Run a Celery worker in one terminal:

```powershell
cd src
..\.venv\Scripts\python.exe -m celery -A config worker --loglevel=info -P solo
```

Run the Django app in another terminal:

```powershell
python src\manage.py runserver
```

Smoke checks:

- Open `/tasks/` and confirm the page renders.
- Start a Direct or POD generation batch.
- Confirm a new “后台任务” row appears.
- Confirm progress updates without full page refresh.
- Open the task detail page and confirm progress updates.
- Start a TikTok export and confirm the task appears with a download link after completion.

- [ ] **Step 6: Confirm no final cleanup is pending**

Run:

```powershell
git status --short
```

Expected: no output. If there is output, inspect the diff and either commit a scoped cleanup with exact file paths or remove generated temporary files that are outside the implementation.

---

## Self-Review Checklist

- Spec coverage:
  - `BackgroundTask` model is covered in Task 1.
  - Task center pages and JSON APIs are covered in Task 2.
  - Product generation Celery progress is covered in Task 3.
  - TikTok export progress and less disruptive refresh are covered in Task 4.
  - TikTok variant refresh progress and profile-page refresh removal are covered in Task 5.
  - Full verification is covered in Task 6.
- Type consistency:
  - Model name is `BackgroundTask`.
  - Route names are `background_task_list`, `background_task_status`, `background_task_detail`, `background_task_detail_status`.
  - Celery argument name is `background_task_id`.
  - Helper names are defined before first use.
- Scope control:
  - No WebSocket, SSE, or Channels are introduced.
  - Existing product JSON progress files remain compatible.
  - Existing TikTok export business model remains the download source.
