from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import TestCase
from unittest.mock import patch
import json
import tempfile
from pathlib import Path

from apps.core.models import Country
from apps.products.models import Product


class TestProductListPagination(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('pageadmin', 'page@test.com', 'test123')
        self.user.profile.role = 'admin'
        self.user.profile.save()
        self.client.force_login(self.user)
        self.country = Country.objects.create(code='ID', name='Indonesia')

    def _create_products(self, count):
        for idx in range(count):
            Product.objects.create(
                country=self.country,
                title=f'Product {idx:03d}',
                status='completed',
                created_by=self.user,
            )

    def test_product_list_defaults_to_50_products_per_page(self):
        self._create_products(55)

        with patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
            response = self.client.get('/products/', {'export_status': 'all'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        self.assertEqual(len(context['products']), 50)
        self.assertEqual(context['page_obj'].paginator.count, 55)
        self.assertEqual(context['selected_page_size'], 50)

    def test_product_list_accepts_allowed_page_sizes(self):
        self._create_products(75)

        with patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
            response = self.client.get('/products/', {'export_status': 'all', 'page_size': '20'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        self.assertEqual(len(context['products']), 20)
        self.assertEqual(context['selected_page_size'], 20)
        self.assertEqual(context['page_size_options'], [20, 50, 100, 200, 500, 1000])

    def test_product_list_rejects_unknown_page_size(self):
        self._create_products(75)

        with patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
            response = self.client.get('/products/', {'export_status': 'all', 'page_size': '999'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        self.assertEqual(len(context['products']), 50)
        self.assertEqual(context['selected_page_size'], 50)

    def test_product_list_page_two_uses_same_page_size(self):
        self._create_products(55)

        with patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
            response = self.client.get('/products/', {'export_status': 'all', 'page_size': '20', 'page': '2'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        self.assertEqual(len(context['products']), 20)
        self.assertEqual(context['page_obj'].number, 2)

    def test_product_list_includes_local_generation_job_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / 'pod_jobs'
            job_dir.mkdir()
            (job_dir / 'pod_batch_test.json').write_text(json.dumps({
                'jobs': [
                    {'job_index': 1, 'status': 'completed'},
                    {'job_index': 2, 'status': 'pending'},
                    {'job_index': 3, 'status': 'failed'},
                ]
            }), encoding='utf-8')

            with patch('apps.dashboard.views._JOB_PROGRESS_DIRS', [job_dir]), \
                 patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
                response = self.client.get('/products/', {'export_status': 'all'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        self.assertEqual(context['local_generation_progress']['total'], 3)
        self.assertEqual(context['local_generation_progress']['completed'], 1)
        self.assertEqual(context['local_generation_progress']['pending'], 1)
        self.assertEqual(context['local_generation_progress']['failed'], 1)
        self.assertTrue(context['local_generation_progress']['active'])
        self.assertFalse(context['local_generation_progress']['can_resume'])

    def test_clear_local_generation_progress_dismisses_completed_latest_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / 'pod_jobs'
            job_dir.mkdir()
            job_file = job_dir / 'pod_batch_done.json'
            job_file.write_text(json.dumps({
                'jobs': [
                    {'job_index': 1, 'status': 'completed'},
                    {'job_index': 2, 'status': 'failed'},
                ]
            }), encoding='utf-8')

            with patch('apps.dashboard.views._JOB_PROGRESS_DIRS', [job_dir]):
                response = self.client.post('/products/local-progress/clear/')

            self.assertEqual(response.status_code, 302)
            self.assertFalse(job_file.exists())
            self.assertTrue((job_dir / 'dismissed' / job_file.name).exists())

    def test_clear_local_generation_progress_keeps_active_job_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / 'pod_jobs'
            job_dir.mkdir()
            job_file = job_dir / 'pod_batch_running.json'
            job_file.write_text(json.dumps({
                'jobs': [
                    {'job_index': 1, 'status': 'completed'},
                    {'job_index': 2, 'status': 'running'},
                ]
            }), encoding='utf-8')

            with patch('apps.dashboard.views._JOB_PROGRESS_DIRS', [job_dir]):
                response = self.client.post('/products/local-progress/clear/')

            self.assertEqual(response.status_code, 302)
            self.assertTrue(job_file.exists())
            self.assertFalse((job_dir / 'dismissed' / job_file.name).exists())

    def test_product_list_auto_refresh_is_slow_and_pauses_when_products_selected(self):
        template = Path('src/apps/dashboard/templates/dashboard/product_list.html').read_text(encoding='utf-8')

        self.assertIn('const refreshMs = 30000;', template)
        self.assertIn("document.querySelectorAll('.product-check:checked')", template)
        self.assertNotIn('window.location.reload()}, 5000)', template)

    def test_product_list_does_not_render_legacy_local_generation_progress(self):
        template = Path('src/apps/dashboard/templates/dashboard/product_list.html').read_text(encoding='utf-8')

        self.assertNotIn('local_generation_progress', template)
        self.assertNotIn('product_resume_local_progress', template)
        self.assertNotIn('product_stop_local_progress', template)
        self.assertNotIn('product_clear_local_progress', template)
        self.assertIn("{% url 'background_task_list' %}", template)

    def test_stop_local_generation_progress_sets_stop_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / 'pod_jobs'
            job_dir.mkdir()
            job_file = job_dir / 'pod_batch_running.json'
            job_file.write_text(json.dumps({
                'job_type': 'pod',
                'jobs': [
                    {'job_index': 1, 'status': 'running'},
                    {'job_index': 2, 'status': 'pending'},
                ],
            }), encoding='utf-8')

            with patch('apps.dashboard.views._JOB_PROGRESS_DIRS', [job_dir]):
                response = self.client.post('/products/local-progress/stop/')

            self.assertEqual(response.status_code, 302)
            data = json.loads(job_file.read_text(encoding='utf-8'))
            self.assertTrue(data['stop_requested'])

    def test_resume_local_generation_progress_starts_unfinished_pod_jobs(self):
        from apps.dashboard.models import BackgroundTask

        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / 'pod_jobs'
            job_dir.mkdir()
            job_file = job_dir / 'pod_batch_stopped.json'
            job_file.write_text(json.dumps({
                'job_type': 'pod',
                'stop_requested': True,
                'jobs': [
                    {'job_index': 1, 'status': 'completed'},
                    {'job_index': 2, 'status': 'stopped'},
                    {'job_index': 3, 'status': 'failed'},
                ],
            }), encoding='utf-8')
            task = BackgroundTask.objects.create(
                task_type=BackgroundTask.TYPE_POD_GENERATION,
                status=BackgroundTask.STATUS_STOPPED,
                title='POD generation',
                total=3,
                completed=1,
                failed_count=1,
                metadata={'job_file': str(job_file)},
            )

            with patch('apps.dashboard.views._JOB_PROGRESS_DIRS', [job_dir]), \
                 patch('apps.dashboard.views.enqueue_deferred_pod_generation_batch') as enqueue_batch:
                response = self.client.post('/products/local-progress/resume/')

            self.assertEqual(response.status_code, 302)
            data = json.loads(job_file.read_text(encoding='utf-8'))
            self.assertFalse(data['stop_requested'])
            self.assertEqual(data['jobs'][1]['status'], 'pending')
            self.assertEqual(data['jobs'][2]['status'], 'pending')
            enqueue_batch.assert_called_once()
            resumed_jobs = enqueue_batch.call_args.args[0]
            self.assertEqual(enqueue_batch.call_args.args[1], str(job_file))
            self.assertEqual(enqueue_batch.call_args.args[2], task.id)
            self.assertEqual([job['job_index'] for job in resumed_jobs], [2, 3])
            task.refresh_from_db()
            self.assertEqual(task.status, BackgroundTask.STATUS_PENDING)
            self.assertEqual(task.completed, 1)
            self.assertEqual(task.failed_count, 0)
            self.assertIsNone(task.completed_at)

    def test_product_list_progress_exposes_control_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / 'pod_jobs'
            job_dir.mkdir()
            (job_dir / 'pod_batch_stopped.json').write_text(json.dumps({
                'job_type': 'pod',
                'stop_requested': True,
                'jobs': [
                    {'job_index': 1, 'status': 'completed'},
                    {'job_index': 2, 'status': 'stopped'},
                ],
            }), encoding='utf-8')

            with patch('apps.dashboard.views._JOB_PROGRESS_DIRS', [job_dir]), \
                 patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
                response = self.client.get('/products/', {'export_status': 'all'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        progress = context['local_generation_progress']
        self.assertTrue(progress['stop_requested'])
        self.assertTrue(progress['can_resume'])
        self.assertFalse(progress['active'])

    def test_product_list_shows_active_for_pending_celery_job_not_running_in_current_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / 'pod_jobs'
            job_dir.mkdir()
            (job_dir / 'pod_batch_pending.json').write_text(json.dumps({
                'job_type': 'pod',
                'jobs': [
                    {'job_index': 1, 'status': 'completed'},
                    {'job_index': 2, 'status': 'pending'},
                ],
            }), encoding='utf-8')

            with patch('apps.dashboard.views._JOB_PROGRESS_DIRS', [job_dir]), \
                 patch('apps.dashboard.views._ACTIVE_LOCAL_JOB_FILES', set()), \
                 patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
                response = self.client.get('/products/', {'export_status': 'all'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        progress = context['local_generation_progress']
        self.assertTrue(progress['active'])
        self.assertFalse(progress['can_resume'])

    def test_sidebar_places_background_tasks_below_product_library(self):
        template = Path('src/apps/dashboard/templates/dashboard/base.html').read_text(encoding='utf-8')

        product_index = template.index("{% url 'product_list' %}")
        task_index = template.index("{% url 'background_task_list' %}")
        export_index = template.index("{% url 'tiktok_export_job_list' %}")

        self.assertLess(product_index, task_index)
        self.assertLess(task_index, export_index)
        self.assertIn('<span>后台任务</span>', template)
