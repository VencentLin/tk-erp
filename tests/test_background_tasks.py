import json
import tempfile
from pathlib import Path

from django.contrib.auth.models import User
from django.test import TestCase
from unittest.mock import patch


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

        image_task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            status=BackgroundTask.STATUS_PENDING,
            title='Spreadsheet image replacement',
            total=3,
        )

        self.assertEqual(image_task.task_type_label, '表格图片替换')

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


class TestGenerationJobFileHelpers(TestCase):
    def test_generation_job_file_reader_accepts_utf8_bom(self):
        from apps.dashboard.views import _read_generation_job_file

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / 'job.json'
            payload = {'job_type': 'pod', 'jobs': []}
            path.write_bytes(b'\xef\xbb\xbf' + json.dumps(payload).encode('utf-8'))

            self.assertEqual(_read_generation_job_file(path), payload)

    def test_stopping_pod_job_preserves_completed_status(self):
        from apps.dashboard.views import _read_generation_job_file, _update_pod_job_file

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / 'pod_job.json'
            path.write_text(
                json.dumps({
                    'job_type': 'pod',
                    'jobs': [
                        {'job_index': 1, 'status': 'completed', 'product_id': 123},
                        {'job_index': 2, 'status': 'running'},
                    ],
                }),
                encoding='utf-8',
            )

            _update_pod_job_file(path, 1, 'stopped')
            _update_pod_job_file(path, 2, 'stopped')

            data = _read_generation_job_file(path)
            self.assertEqual(data['jobs'][0]['status'], 'completed')
            self.assertEqual(data['jobs'][0]['product_id'], 123)
            self.assertEqual(data['jobs'][1]['status'], 'stopped')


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

    def test_current_step_is_clamped_to_field_length(self):
        from apps.dashboard.background_tasks import (
            create_background_task,
            increment_task_progress,
            mark_task_running,
        )
        from apps.dashboard.models import BackgroundTask

        long_step = 'x' * 300
        running = create_background_task(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='Long running step',
            total=1,
        )
        mark_task_running(running.id, current_step=long_step)

        running.refresh_from_db()
        self.assertEqual(len(running.current_step), 255)
        self.assertEqual(running.current_step, long_step[:255])

        progressed = create_background_task(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='Long progress step',
            total=1,
        )
        increment_task_progress(progressed.id, current_step=long_step)

        progressed.refresh_from_db()
        self.assertEqual(len(progressed.current_step), 255)
        self.assertEqual(progressed.current_step, long_step[:255])

    def test_terminal_tasks_are_not_overwritten_by_later_helper_calls(self):
        from apps.dashboard.background_tasks import (
            create_background_task,
            increment_task_progress,
            mark_task_done,
            mark_task_failed,
            mark_task_running,
            mark_task_stopped,
        )
        from apps.dashboard.models import BackgroundTask

        helper_calls = [
            ('mark_task_done', lambda task: mark_task_done(task.id, result_url='/new-result/')),
            ('mark_task_failed', lambda task: mark_task_failed(task.id, 'new error')),
            ('mark_task_stopped', lambda task: mark_task_stopped(task.id)),
            ('mark_task_running', lambda task: mark_task_running(task.id, current_step='new step')),
            (
                'increment_task_progress',
                lambda task: increment_task_progress(task.id, succeeded=False, current_step='new step'),
            ),
        ]

        for status in BackgroundTask.TERMINAL_STATUSES:
            for helper_name, call_helper in helper_calls:
                with self.subTest(status=status, helper=helper_name):
                    task = create_background_task(
                        task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
                        title=f'Terminal {status}',
                        total=10,
                    )
                    BackgroundTask.objects.filter(id=task.id).update(
                        status=status,
                        completed=3,
                        failed_count=2,
                        result_url='/original-result/',
                        error_message='original error',
                        current_step='original step',
                    )
                    before = BackgroundTask.objects.get(id=task.id)

                    returned = call_helper(before)

                    after = BackgroundTask.objects.get(id=task.id)
                    self.assertEqual(after.status, before.status)
                    self.assertEqual(after.completed, before.completed)
                    self.assertEqual(after.failed_count, before.failed_count)
                    self.assertEqual(after.result_url, before.result_url)
                    self.assertEqual(after.error_message, before.error_message)
                    self.assertEqual(after.current_step, before.current_step)
                    if returned is not None:
                        self.assertEqual(returned.id, before.id)

    def test_serialize_background_task_uses_created_by_get_username(self):
        from apps.dashboard.background_tasks import create_background_task, serialize_background_task
        from apps.dashboard.models import BackgroundTask

        task = create_background_task(
            task_type=BackgroundTask.TYPE_POD_GENERATION,
            title='Serialize username',
            created_by=self.user,
        )
        task.created_by.username = 'raw-worker'
        task.created_by.get_username = lambda: 'worker'

        payload = serialize_background_task(task)

        self.assertEqual(payload['created_by'], 'worker')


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

    def test_task_center_status_api_marks_celery_failures_failed(self):
        from django_celery_results.models import TaskResult

        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_POD_GENERATION,
            status=BackgroundTask.STATUS_PENDING,
            title='POD generation',
            total=1,
            celery_task_id='missing-task-id',
        )
        TaskResult.objects.create(
            task_id='missing-task-id',
            status='FAILURE',
            result='{"exc_type":"NotRegistered","exc_message":["apps.dashboard.tasks.run_deferred_pod_generation_batch_task"]}',
        )

        response = self.client.get('/tasks/status/')

        self.assertEqual(response.status_code, 200)
        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_FAILED)
        self.assertIn('NotRegistered', task.error_message)
        payload = response.json()
        self.assertEqual(payload['stats']['active'], 0)
        self.assertEqual(payload['stats']['failed'], 1)
        self.assertEqual(payload['tasks'][0]['status'], BackgroundTask.STATUS_FAILED)

    def test_task_center_status_api_uses_bounded_query_count_for_stats(self):
        from apps.dashboard.models import BackgroundTask

        for index in range(6):
            BackgroundTask.objects.create(
                task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
                status=BackgroundTask.STATUS_RUNNING if index % 2 else BackgroundTask.STATUS_DONE,
                title=f'Task {index}',
                total=1,
                completed=1,
            )

        with self.assertNumQueries(4):
            response = self.client.get('/tasks/status/')

        self.assertEqual(response.status_code, 200)

    def test_task_detail_page_renders_realtime_shell(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_POD_GENERATION,
            status=BackgroundTask.STATUS_RUNNING,
            title='POD 生成',
            total=4,
            completed=2,
        )

        response = self.client.get(f'/tasks/{task.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '后台任务详情')
        self.assertContains(response, 'data-task-detail')
        self.assertContains(response, f'/tasks/{task.id}/status/')
        self.assertNotContains(response, 'http-equiv="refresh"')

    def test_task_detail_page_preserves_zero_values_during_polling(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_TEXT_BACKFILL,
            status=BackgroundTask.STATUS_RUNNING,
            title='Zero value task',
        )

        response = self.client.get(f'/tasks/{task.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value === null || value === undefined || value ===')
        self.assertNotContains(response, 'value ||')

    def test_result_url_filters_unsafe_javascript_links(self):
        from apps.dashboard.models import BackgroundTask

        for result_url in [
            'javascript:alert(1)',
            '//evil.example/download',
            r'/\evil.example/download',
            r'/\\evil.example/download',
        ]:
            with self.subTest(result_url=result_url):
                task = BackgroundTask.objects.create(
                    task_type=BackgroundTask.TYPE_TIKTOK_EXPORT,
                    status=BackgroundTask.STATUS_DONE,
                    title='Unsafe result',
                    total=1,
                    completed=1,
                    result_url=result_url,
                )

                response = self.client.get(f'/tasks/{task.id}/status/')

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['task']['result_url'], '')

    def test_result_url_allows_internal_links(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            status=BackgroundTask.STATUS_DONE,
            title='Safe result',
            total=1,
            completed=1,
            result_url='/products/',
        )

        response = self.client.get(f'/tasks/{task.id}/status/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['task']['result_url'], '/products/')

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
