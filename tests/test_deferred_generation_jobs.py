from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import TestCase
from unittest.mock import call, patch

from apps.categories.models import PrintDesignPreset, PromptPreset
from apps.core.models import Country
from apps.dashboard.models import BackgroundTask
from apps.products.models import ImageAsset, Product, ProductSKU
from apps.templates_app.models import TShirtTemplate


class TestDeferredProductCreation(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('jobadmin', 'job@test.com', 'test123')
        self.user.profile.role = 'admin'
        self.user.profile.save()
        self.client.force_login(self.user)
        self.country = Country.objects.create(code='ID', name='Indonesia')

    def test_direct_create_queues_local_jobs_without_creating_products(self):
        PromptPreset.objects.create(
            name='Deferred Direct',
            slug='deferred-direct',
            content='clean t-shirt product photo',
        )

        with patch('apps.dashboard.views._save_generation_job_batch', return_value='jobs.json') as save_jobs, \
             patch('apps.dashboard.views.enqueue_deferred_generation_batch') as enqueue_batch:
            response = self.client.post('/products/create/', {
                'mode': 'direct',
                'country': 'ID',
                'count': '3',
                'preset': ['1'],
            })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(ProductSKU.objects.count(), 0)
        jobs = save_jobs.call_args.args[0]
        self.assertEqual(len(jobs), 3)
        self.assertEqual({job['job_type'] for job in jobs}, {'direct'})
        task = BackgroundTask.objects.get()
        self.assertEqual(task.task_type, BackgroundTask.TYPE_PRODUCT_GENERATION)
        self.assertEqual(task.total, 3)
        self.assertEqual(task.created_by, self.user)
        self.assertEqual(task.metadata['job_file'], 'jobs.json')
        enqueue_batch.assert_called_once_with(jobs, 'jobs.json', task.id)

    def test_source_image_create_queues_local_jobs_without_creating_products(self):
        asset = ImageAsset.objects.create(
            color='black',
            original_filename='black-shirt.jpg',
            file_hash='asset-hash',
        )
        asset.image.save('black-shirt.jpg', ContentFile(b'fake-image'), save=True)

        with patch('apps.dashboard.views._save_generation_job_batch', return_value='jobs.json') as save_jobs, \
             patch('apps.dashboard.views.enqueue_deferred_generation_batch') as enqueue_batch:
            response = self.client.post('/image-assets/create-products/', {
                'country': 'ID',
                'ids': [str(asset.id)],
            })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(ProductSKU.objects.count(), 0)
        jobs = save_jobs.call_args.args[0]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['job_type'], 'source_image')
        task = BackgroundTask.objects.get()
        self.assertEqual(task.task_type, BackgroundTask.TYPE_PRODUCT_GENERATION)
        self.assertEqual(task.total, 1)
        self.assertEqual(task.metadata['job_file'], 'jobs.json')
        enqueue_batch.assert_called_once_with(jobs, 'jobs.json', task.id)

    def test_pod_create_queues_background_task_for_batch_worker(self):
        template = TShirtTemplate.objects.create(
            name='POD Template',
            color='black',
            is_active=True,
            is_pod_template=True,
            print_area_x=10,
            print_area_y=20,
            print_area_width=200,
            print_area_height=220,
        )
        print_preset = PrintDesignPreset.objects.create(
            name='Deferred Print',
            slug='deferred-print',
            content='print-ready chest graphic',
        )

        with patch('apps.dashboard.views.ComfyUIProvider') as provider_cls, \
             patch('apps.dashboard.views._save_pod_job_batch', return_value='pod.json') as save_jobs, \
             patch('apps.dashboard.views.enqueue_deferred_pod_generation_batch') as enqueue_batch:
            provider_cls.return_value.get_available_pod_models.return_value = [
                {'key': 'sdxl_logo_redmond', 'weight': 1, 'sort_order': 10},
            ]
            response = self.client.post('/products/create/', {
                'mode': 'pod',
                'country': 'ID',
                'count': '2',
                'template': str(template.id),
                'print_preset_mode': 'manual',
                'print_preset': [str(print_preset.id)],
            })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(ProductSKU.objects.count(), 0)
        jobs = save_jobs.call_args.args[0]
        self.assertEqual(len(jobs), 2)
        task = BackgroundTask.objects.get()
        self.assertEqual(task.task_type, BackgroundTask.TYPE_POD_GENERATION)
        self.assertEqual(task.total, 2)
        self.assertEqual(task.created_by, self.user)
        self.assertEqual(task.metadata['job_file'], 'pod.json')
        enqueue_batch.assert_called_once_with(jobs, 'pod.json', task.id)

    def test_backfill_text_accepts_completed_products_with_missing_title(self):
        product = Product.objects.create(
            country=self.country,
            generation_mode='pod',
            status='completed',
            title='',
            description='',
            created_by=self.user,
        )

        with patch('apps.dashboard.views.enqueue_text_backfill_batch') as enqueue_batch:
            response = self.client.post('/products/backfill-text/', {'ids': str(product.id)})

        self.assertEqual(response.status_code, 302)
        product.refresh_from_db()
        self.assertEqual(product.status, 'text_processing')
        task = BackgroundTask.objects.get()
        self.assertEqual(task.task_type, BackgroundTask.TYPE_TEXT_BACKFILL)
        self.assertEqual(task.total, 1)
        enqueue_batch.assert_called_once_with([product.id], task.id)

    def test_backfill_text_ignores_products_with_title_even_without_description(self):
        product = Product.objects.create(
            country=self.country,
            generation_mode='pod',
            status='completed',
            title='Kaos Grafis Keren',
            description='',
            created_by=self.user,
        )

        with patch('apps.dashboard.views.enqueue_text_backfill_batch') as enqueue_batch:
            response = self.client.post('/products/backfill-text/', {'ids': str(product.id)})

        self.assertEqual(response.status_code, 302)
        product.refresh_from_db()
        self.assertEqual(product.status, 'completed')
        enqueue_batch.assert_not_called()

    def test_product_regenerate_queues_celery_generation_task(self):
        product = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='completed',
            created_by=self.user,
        )

        with patch('apps.dashboard.views.enqueue_product_generation') as enqueue_generation:
            response = self.client.get(f'/products/{product.id}/regenerate/')

        self.assertEqual(response.status_code, 302)
        product.refresh_from_db()
        self.assertEqual(product.status, 'processing')
        task = BackgroundTask.objects.get()
        self.assertEqual(task.total, 1)
        enqueue_generation.assert_called_once_with(product.id, task.id)

    def test_product_batch_regenerate_queues_celery_generation_tasks(self):
        first = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='completed',
            created_by=self.user,
        )
        second = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='completed',
            created_by=self.user,
        )

        with patch('apps.dashboard.views.enqueue_product_generation') as enqueue_generation:
            response = self.client.get('/products/batch-regenerate/', {
                'ids': [str(first.id), str(second.id)],
            })

        self.assertEqual(response.status_code, 302)
        task = BackgroundTask.objects.get()
        self.assertEqual(task.total, 2)
        self.assertEqual(
            [call.args for call in enqueue_generation.call_args_list],
            [(first.id, task.id), (second.id, task.id)],
        )

    def test_product_generate_all_queues_celery_generation_tasks(self):
        pending = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='pending',
            created_by=self.user,
        )
        Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='completed',
            created_by=self.user,
        )

        with patch('apps.dashboard.views.enqueue_product_generation') as enqueue_generation:
            response = self.client.get('/products/generate-all/')

        self.assertEqual(response.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'processing')
        task = BackgroundTask.objects.get()
        self.assertEqual(task.total, 1)
        enqueue_generation.assert_called_once_with(pending.id, task.id)


class TestTextCompletionState(TestCase):
    def setUp(self):
        self.country = Country.objects.create(code='ID', name='Indonesia')
        self.product = Product.objects.create(
            country=self.country,
            generation_mode='pod',
            status='text_processing',
        )

    def test_text_generation_with_empty_title_returns_failure(self):
        import apps.dashboard.views as views

        with patch('apps.dashboard.views._generate_text_v2') as generate_text:
            generate_text.side_effect = lambda product_id: None

            ok, err = views._generate_text_with_retry(self.product.id, retries=1, sleep_seconds=0)

        self.assertFalse(ok)
        self.assertIn('empty title', err)

    def test_text_generation_with_title_and_empty_description_is_success(self):
        import apps.dashboard.views as views

        def write_title(product_id):
            Product.objects.filter(id=product_id).update(title='Kaos Grafis Keren', description='')

        with patch('apps.dashboard.views._generate_text_v2', side_effect=write_title):
            ok, err = views._generate_text_with_retry(self.product.id, retries=1, sleep_seconds=0)

        self.assertTrue(ok)
        self.assertEqual(err, '')

    def test_single_text_backfill_failure_keeps_existing_title_completed(self):
        import apps.dashboard.views as views

        Product.objects.filter(id=self.product.id).update(
            title='Kaos Grafis Keren',
            description='',
            status='text_processing',
        )

        with patch('apps.dashboard.views._generate_text_with_retry', return_value=(False, 'api error')):
            ok = views._run_single_text_backfill(self.product.id)

        self.assertTrue(ok)
        self.product.refresh_from_db()
        self.assertEqual(self.product.status, 'completed')
        self.assertEqual(self.product.error_message, '')

    def test_text_backfill_batch_runs_with_small_parallel_pool(self):
        import apps.dashboard.views as views

        p2 = Product.objects.create(
            country=self.country,
            generation_mode='pod',
            status='text_processing',
        )

        with patch('apps.dashboard.views._run_single_text_backfill', return_value=True) as worker:
            views._run_text_backfill_batch([self.product.id, p2.id], max_workers=2)

        self.assertEqual(worker.call_count, 2)


class TestDashboardCeleryTasks(TestCase):
    def setUp(self):
        self.country = Country.objects.create(code='ID', name='Indonesia')

    def test_generate_product_task_routes_direct_products_to_v2_runner(self):
        from apps.dashboard.tasks import generate_product_task

        product = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='processing',
        )

        with patch('apps.dashboard.views._run_generation_v2') as generate_v2, \
             patch('apps.dashboard.views._run_preset_generation') as preset_generation:
            result = generate_product_task.run(product.id)

        self.assertEqual(result, product.id)
        generate_v2.assert_called_once_with(product.id, 0)
        preset_generation.assert_not_called()

    def test_generate_product_task_routes_preset_products_to_preset_runner(self):
        from apps.dashboard.tasks import generate_product_task

        preset = PromptPreset.objects.create(
            name='Preset Product',
            slug='preset-product',
            content='prompt',
        )
        product = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='processing',
            prompt_preset=preset,
        )

        with patch('apps.dashboard.views._run_generation_v2') as generate_v2, \
             patch('apps.dashboard.views._run_preset_generation') as preset_generation:
            result = generate_product_task.run(product.id)

        self.assertEqual(result, product.id)
        preset_generation.assert_called_once_with(product.id)
        generate_v2.assert_not_called()

    def test_generate_product_task_updates_background_task_progress(self):
        from apps.dashboard.tasks import generate_product_task

        product = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='processing',
        )
        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='重新生成产品',
            total=1,
        )

        with patch('apps.dashboard.views._run_generation_v2'):
            result = generate_product_task.run(product.id, task.id)

        self.assertEqual(result, product.id)
        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(task.completed, 1)
        self.assertEqual(task.failed_count, 0)
        self.assertEqual(task.result_url, '/products/')

    def test_generate_product_task_keeps_shared_background_task_running_until_all_finish(self):
        from apps.dashboard.tasks import generate_product_task

        first = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='processing',
        )
        second = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='processing',
        )
        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='批量重新生成',
            total=2,
        )

        with patch('apps.dashboard.views._run_generation_v2'):
            generate_product_task.run(first.id, task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_RUNNING)
        self.assertEqual(task.completed, 1)
        self.assertIsNone(task.completed_at)

        with patch('apps.dashboard.views._run_generation_v2'):
            generate_product_task.run(second.id, task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(task.completed, 2)
        self.assertEqual(task.result_url, '/products/')

    def test_generate_product_task_does_not_terminal_shared_background_task_on_one_exception(self):
        from apps.dashboard.tasks import generate_product_task

        product = Product.objects.create(
            country=self.country,
            generation_mode='direct',
            status='processing',
        )
        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title='批量重新生成',
            total=2,
        )

        with patch('apps.dashboard.views._run_generation_v2', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                generate_product_task.run(product.id, task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_RUNNING)
        self.assertEqual(task.completed, 0)
        self.assertEqual(task.failed_count, 1)

    def test_generation_batch_tasks_call_existing_runners(self):
        from apps.dashboard.tasks import (
            complete_pod_text_task,
            run_deferred_generation_batch_task,
            run_deferred_pod_generation_batch_task,
            run_text_backfill_batch_task,
        )

        jobs = [{'job_index': 1}]

        with patch('apps.dashboard.views._run_deferred_generation_batch') as direct_batch, \
             patch('apps.dashboard.views._run_deferred_pod_generation_batch') as pod_batch, \
             patch('apps.dashboard.views._run_text_backfill_batch') as text_batch, \
             patch('apps.dashboard.views._run_pod_text_completion') as pod_text:
            self.assertEqual(run_deferred_generation_batch_task.run(jobs, 'direct.json'), 1)
            self.assertEqual(run_deferred_pod_generation_batch_task.run(jobs, 'pod.json'), 1)
            self.assertEqual(run_text_backfill_batch_task.run([12, 13]), 2)
            self.assertEqual(complete_pod_text_task.run(99, 1000), 99)

        direct_batch.assert_called_once_with(jobs, 'direct.json', background_task_id=None)
        pod_batch.assert_called_once_with(jobs, 'pod.json', background_task_id=None)
        text_batch.assert_called_once_with([12, 13], background_task_id=None)
        pod_text.assert_called_once_with(99, 1000)
