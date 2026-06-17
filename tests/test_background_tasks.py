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
