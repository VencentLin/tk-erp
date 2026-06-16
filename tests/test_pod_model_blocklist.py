from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import TestCase
from unittest.mock import patch

from apps.categories.models import PrintDesign, PrintDesignPreset, PODModelBlock
from apps.core.models import Country
from apps.products.models import Product


class TestPODModelBlocklistView(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('blockadmin', 'block@test.com', 'test123')
        self.user.profile.role = 'admin'
        self.user.profile.save()
        self.client.force_login(self.user)
        self.country = Country.objects.create(code='ID', name='Indonesia')
        self.preset = PrintDesignPreset.objects.create(
            name='Bad Text',
            slug='bad-text',
            content='TEXT: "GOOD VIBES"',
            text_mode='text',
        )

    def test_marks_product_model_as_blocked_for_text_generation(self):
        design = PrintDesign.objects.create(
            preset=self.preset,
            prompt='TEXT: "GOOD VIBES"',
            seed=7,
            variation_metadata={
                'pod_model_key': 'flux_pixel_art',
                'pod_model_name': 'FLUX Pixel Art',
            },
        )
        product = Product.objects.create(
            country=self.country,
            generation_mode='pod',
            print_design=design,
            status='completed',
            title='Bad text product',
            created_by=self.user,
        )

        response = self.client.post(f'/products/{product.id}/block-pod-text-model/')

        self.assertEqual(response.status_code, 302)
        block = PODModelBlock.objects.get(model_key='flux_pixel_art', applies_to='text')
        self.assertEqual(block.model_name, 'FLUX Pixel Art')
        self.assertEqual(block.sample_product, product)
        self.assertIn(str(product.id), block.reason)

    def test_product_list_marks_already_blocked_text_models(self):
        design = PrintDesign.objects.create(
            preset=self.preset,
            prompt='TEXT: "GOOD VIBES"',
            seed=7,
            variation_metadata={
                'pod_model_key': 'flux_pixel_art',
                'pod_model_name': 'FLUX Pixel Art',
            },
        )
        product = Product.objects.create(
            country=self.country,
            generation_mode='pod',
            print_design=design,
            status='completed',
            title='Already blocked text model',
            created_by=self.user,
        )
        PODModelBlock.objects.create(
            model_key='flux_pixel_art',
            model_name='FLUX Pixel Art',
            applies_to='text',
            sample_product=product,
        )

        with patch('apps.dashboard.views.render', return_value=HttpResponse('ok')) as mocked_render:
            response = self.client.get('/products/', {'export_status': 'all'})

        self.assertEqual(response.status_code, 200)
        context = mocked_render.call_args.args[2]
        self.assertIn('flux_pixel_art', context['blocked_text_pod_model_keys'])
