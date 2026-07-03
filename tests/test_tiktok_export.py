"""TikTok XLSX Export tests"""
import io
from pathlib import Path
import pytest
from unittest.mock import patch
from openpyxl import load_workbook
from PIL import Image
from django.test import TestCase, Client
from django.http import HttpResponse
from django.contrib.auth.models import User
from django.core.management import call_command
from django.utils import timezone
from apps.core.models import Country
from apps.storage.easyimage import EasyImageUploadResult
from apps.templates_app.models import (
    TikTokImageVariantSet,
    TikTokListingProfile,
    TShirtTemplate,
    TShirtTemplateTikTokProfile,
)
from apps.products.models import Product, ProductSKU
from apps.export_app.models import TikTokExportJob
from apps.export_app.services import (
    export_products_tiktok_xlsx, _resolve_profile, _load_template_workbook,
    build_tiktok_export_response, get_tiktok_template_form_options,
)


class TestTikTokExport(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.country = Country.objects.create(code='ID', name='Indonesia')
        cls.country2 = Country.objects.create(code='MY', name='Malaysia')
        cls.profile = TikTokListingProfile.objects.create(
            name='Test Profile', category='Men\'s Tops/T-shirts',
            brand='TestBrand', size_values='S,M,L', retail_price=150,
            quantity=100, cod='Y', materials='Cotton',
            country=cls.country,
        )
        cls.profile_my = TikTokListingProfile.objects.create(
            name='MY Profile', category='Men\'s Tops/T-shirts',
            brand='MYBrand', size_values='M,L', retail_price=200,
            quantity=50, cod='Y', materials='Cotton',
            country=cls.country2,
        )
        cls.template = TShirtTemplate.objects.create(
            name='Test Template', color='white', is_pod_template=True,
            tiktok_listing_profile=cls.profile,
        )
        # Create binding: template + ID -> profile (ID price)
        cls.binding = TShirtTemplateTikTokProfile.objects.create(
            template=cls.template, country=cls.country, profile=cls.profile,
        )

    def _create_product_with_image(self, title='Test Product', **kw):
        p = Product.objects.create(
            country=self.country, title=title, generation_mode='pod',
            template=self.template, **kw,
        )
        sku = ProductSKU.objects.create(product=p)
        sku.mockup_image_url = 'https://example.com/img/test.jpg'
        sku.save()
        return p

    def test_template_present(self):
        wb = _load_template_workbook()
        assert 'Template' in wb.sheetnames

    def test_template_matches_current_official_layout(self):
        wb = _load_template_workbook()
        ws = wb['Template']

        assert ws.max_column == 39
        assert ws['A2'].value == 'V5.0.2'
        assert ws['Y1'].value == 'pre_order_time'
        assert ws['Z1'].value == 'quantity'
        assert ws['AA1'].value == 'seller_sku'
        assert ws['AD1'].value == 'product_property/100157'
        assert ws['AM1'].value == 'product_property/100403'

    def test_resource_template_has_no_prefilled_product_rows(self):
        wb = _load_template_workbook()
        ws = wb['Template']

        for row in (6, 7, 5000, 5005):
            assert ws[f'A{row}'].value is None
            assert ws[f'C{row}'].value is None
            assert ws[f'E{row}'].value is None

    def test_template_form_options_come_from_official_workbook(self):
        options = get_tiktok_template_form_options("Men's Tops/T-shirts")

        assert "Men's Tops/T-shirts" in options['category']
        assert 'No brand' in options['brand']
        assert options['cod'] == ['Y', 'N']
        assert 'Cotton' in options['materials']
        assert 'Digital Print' in options['pattern']
        assert 'Crew Neck' in options['neckline']
        assert '3/4 Sleeve' in options['sleeve_length']
        assert 'All Seasons' in options['season']
        assert 'Basic' in options['style']
        assert 'Fitted' in options['fit']
        assert options['washing_instructions'] == []

    def test_hidden_sheets_preserved(self):
        wb = _load_template_workbook()
        hidden = {'HiddenStyle', 'HiddenAttr', 'Category', 'Brand',
                   'ShippingInsurance', 'Condition', 'SpecialProductListingType', 'TemplateConfig'}
        assert hidden.issubset(set(wb.sheetnames))

    def test_rows_1_5_preserved(self):
        p = self._create_product_with_image('T-Shirt')
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        assert ws['A1'].value is not None or ws['B1'].value is not None or ws['C1'].value is not None

    def test_one_row_per_size(self):
        p = self._create_product_with_image('Multi Size Tee')
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        sizes_found = []
        for r in range(6, 14):
            val = ws[f'R{r}'].value
            if val:
                sizes_found.append(val)
        assert sizes_found == ['S', 'M', 'L']

    def test_export_clears_stale_template_data_rows(self):
        p = self._create_product_with_image('Clean Tail Tee')
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']

        assert ws['A5005'].value is None
        assert ws['C5005'].value is None
        assert ws['E5005'].value is None

    def test_product_title_in_column_c(self):
        p = self._create_product_with_image('Awesome Graphic Tee')
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        assert ws['C6'].value == 'Awesome Graphic Tee'

    def test_main_image_in_column_e(self):
        p = self._create_product_with_image('Image Test')
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        assert ws['E6'].value == 'https://example.com/img/test.jpg'

    def test_static_columns_from_profile(self):
        p = self._create_product_with_image('Profile Test')
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        assert ws['A6'].value == 'Men\'s Tops/T-shirts'  # category
        assert ws['B6'].value == 'TestBrand'  # brand
        assert ws['X6'].value == 150  # retail_price
        assert ws['Y6'].value is None  # pre_order_time
        assert ws['Z6'].value == 100  # quantity
        assert ws['AC6'].value == 'Y'  # cod
        assert ws['AD6'].value == 'Cotton'  # materials

    def test_static_image_columns_use_ready_variant_set_without_changing_profile(self):
        p = self._create_product_with_image('Variant URL Test')
        self.profile.image_2 = 'https://source.example/image-2.jpg'
        self.profile.primary_variation_image = 'https://source.example/color.jpg'
        self.profile.size_chart = 'https://source.example/size-chart.jpg'
        self.profile.save()
        TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_READY,
            image_urls={
                'image_2': 'https://easy.example/variant-image-2.jpg',
                'primary_variation_image': 'https://easy.example/variant-color.jpg',
                'size_chart': 'https://easy.example/variant-size-chart.jpg',
            },
            metadata={'hash': 'abc123'},
        )

        data = export_products_tiktok_xlsx([p.id])

        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        assert ws['F6'].value == 'https://easy.example/variant-image-2.jpg'
        assert ws['P6'].value == 'https://easy.example/variant-color.jpg'
        assert ws['AB6'].value == 'https://easy.example/variant-size-chart.jpg'
        self.profile.refresh_from_db()
        assert self.profile.image_2 == 'https://source.example/image-2.jpg'
        assert self.profile.primary_variation_image == 'https://source.example/color.jpg'
        assert self.profile.size_chart == 'https://source.example/size-chart.jpg'

    def test_missing_main_image_raises(self):
        p = Product.objects.create(country=self.country, generation_mode='pod', template=self.template)
        with pytest.raises(ValueError, match='没有主图'):
            export_products_tiktok_xlsx([p.id])

    def test_missing_binding_raises(self):
        """Missing binding should raise ValueError, not silently fall back"""
        p = self._create_product_with_image('No Binding Test')
        # Remove the binding
        self.binding.delete()
        with pytest.raises(ValueError, match='缺少 TikTok 上架配置绑定'):
            export_products_tiktok_xlsx([p.id])

    def test_country_specific_price(self):
        """ID product uses ID price, MY product uses MY price"""
        # Bind MY profile
        TShirtTemplateTikTokProfile.objects.create(
            template=self.template, country=self.country2, profile=self.profile_my,
        )
        # Create ID product
        p_id = self._create_product_with_image('ID Product')
        data_id = export_products_tiktok_xlsx([p_id.id])
        wb_id = load_workbook(io.BytesIO(data_id))
        ws_id = wb_id['Template']
        assert ws_id['X6'].value == 150  # ID price

        # Create MY product
        p_my = Product.objects.create(
            country=self.country2, title='MY Product', generation_mode='pod',
            template=self.template,
        )
        sku = ProductSKU.objects.create(product=p_my)
        sku.mockup_image_url = 'https://example.com/img/my.jpg'
        sku.save()
        data_my = export_products_tiktok_xlsx([p_my.id])
        wb_my = load_workbook(io.BytesIO(data_my))
        ws_my = wb_my['Template']
        assert ws_my['X6'].value == 200  # MY price

    def test_mixed_country_rejected(self):
        """Mixed-country export should raise ValueError"""
        p_id = self._create_product_with_image('ID Product')
        p_my = Product.objects.create(
            country=self.country2, title='MY Product', generation_mode='pod',
            template=self.template,
        )
        with pytest.raises(ValueError, match='仅支持同一国家'):
            export_products_tiktok_xlsx([p_id.id, p_my.id])

    def test_export_response_content_type(self):
        p = self._create_product_with_image('Response Test')
        resp = build_tiktok_export_response([p.id])
        assert resp['Content-Type'] == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        assert 'tiktok_export' in resp['Content-Disposition']

    def test_delivery_only_on_first_size_row(self):
        p = self._create_product_with_image('Delivery Test')
        self.profile.delivery = 'Fast shipping'
        self.profile.save()
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        assert ws['W6'].value == 'Fast shipping'
        assert ws['W7'].value is None or ws['W7'].value == ''
        assert ws['W8'].value is None or ws['W8'].value == ''

    def test_seller_sku_generated(self):
        p = self._create_product_with_image('SKU Test')
        self.profile.seller_sku_prefix = 'MYPREFIX'
        self.profile.save()
        data = export_products_tiktok_xlsx([p.id])
        wb = load_workbook(io.BytesIO(data))
        ws = wb['Template']
        sku = ws['AA6'].value
        assert sku.startswith('MYPREFIX-')
        assert len(sku) <= 50

    def test_refresh_tiktok_image_variants_uploads_reencoded_ready_set(self):
        from apps.dashboard.background_tasks import create_background_task
        from apps.dashboard.models import BackgroundTask
        from apps.export_app.tiktok_image_variants import refresh_tiktok_image_variants

        source_urls = {
            'image_2': 'https://source.example/image-2.png',
            'primary_variation_image': 'https://source.example/color.png',
            'size_chart': 'https://source.example/size-chart.png',
        }
        for field in (
            'image_2', 'image_3', 'image_4', 'image_5', 'image_6', 'image_7', 'image_8', 'image_9',
            'primary_variation_image', 'size_chart',
        ):
            setattr(self.profile, field, source_urls.get(field, ''))
        self.profile.save()
        raw = io.BytesIO()
        Image.new('RGB', (4, 4), color='red').save(raw, format='PNG')
        source_bytes = raw.getvalue()
        uploaded = []

        class FakeResponse:
            content = source_bytes
            headers = {'content-type': 'image/png'}

            def raise_for_status(self):
                return None

        def fake_upload(data, filename, content_type):
            uploaded.append((data, filename, content_type))
            return EasyImageUploadResult(
                url=f'https://easy.example/{filename}',
                delete_url=f'https://easy.example/delete/{filename}',
            )

        background_task = create_background_task(
            task_type=BackgroundTask.TYPE_TIKTOK_VARIANT_REFRESH,
            title='TikTok 图片变体刷新',
            total=len(source_urls),
            metadata={'profile_id': self.profile.id},
        )
        with patch('apps.export_app.tiktok_image_variants.httpx.get', return_value=FakeResponse()):
            with patch('apps.export_app.tiktok_image_variants.upload_image_bytes', side_effect=fake_upload):
                variant = refresh_tiktok_image_variants(self.profile.id, background_task_id=background_task.id)

        background_task.refresh_from_db()
        assert background_task.status == BackgroundTask.STATUS_DONE
        assert background_task.completed == background_task.total
        assert variant.status == TikTokImageVariantSet.STATUS_READY
        assert set(variant.image_urls) == set(source_urls)
        assert variant.image_urls['image_2'].startswith('https://easy.example/tiktok-profile-')
        assert variant.image_delete_urls['size_chart'].startswith('https://easy.example/delete/')
        assert len(uploaded) == 3
        assert len({item[1] for item in uploaded}) == 3
        assert all(item[0] != source_bytes for item in uploaded)
        self.profile.refresh_from_db()
        assert self.profile.image_2 == source_urls['image_2']

    def test_mark_variant_set_used_sets_expiry_for_cleanup(self):
        from apps.export_app.tiktok_image_variants import mark_variant_set_used

        variant = TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_READY,
            image_urls={'image_2': 'https://easy.example/variant.jpg'},
        )
        before = timezone.now()

        mark_variant_set_used(variant, export_job_id=987)

        variant.refresh_from_db()
        assert variant.status == TikTokImageVariantSet.STATUS_USED
        assert variant.export_job_id == 987
        assert variant.used_at >= before
        assert variant.expires_at >= before + timezone.timedelta(days=14)

    def test_cleanup_expired_tiktok_image_variants_keeps_current_ready_set(self):
        from apps.export_app.tiktok_image_variants import cleanup_expired_tiktok_image_variants

        old = timezone.now() - timezone.timedelta(days=1)
        expired = TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_USED,
            image_urls={'image_2': 'https://easy.example/old.jpg'},
            image_delete_urls={'image_2': 'https://easy.example/delete-old'},
            expires_at=old,
        )
        ready = TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_READY,
            image_urls={'image_2': 'https://easy.example/ready.jpg'},
            image_delete_urls={'image_2': 'https://easy.example/delete-ready'},
            expires_at=old,
        )

        with patch('apps.export_app.tiktok_image_variants.delete_image') as mocked_delete:
            deleted_count = cleanup_expired_tiktok_image_variants()

        assert deleted_count == 1
        assert not TikTokImageVariantSet.objects.filter(id=expired.id).exists()
        assert TikTokImageVariantSet.objects.filter(id=ready.id).exists()
        mocked_delete.assert_called_once_with('https://easy.example/delete-old')


class TestTikTokProfileSave(TestCase):
    """Regression: _save_tiktok_profile_from_post type conversion"""

    def setUp(self):
        from django.test import Client
        from django.contrib.auth.models import User
        self.client = Client()
        self.country = Country.objects.create(code='ID', name='Indonesia')
        self.user = User.objects.create_superuser('testadmin', 'admin@test.com', 'test123')
        self.user.profile.role = 'admin'
        self.user.profile.save()
        self.client.force_login(self.user)
        self.profile = TikTokListingProfile.objects.create(
            name='Save Test Profile', quantity=200, retail_price=150,
            package_weight_g=200, package_length_cm=10, package_width_cm=10,
            package_height_cm=5, is_active=True,
        )

    def test_blank_min_order_quantity_saves_as_none(self):
        resp = self.client.post(
            f'/tiktok-profiles/{self.profile.id}/edit/',
            {'name': 'Save Test Profile', 'minimum_order_quantity': '',
             'quantity': '200', 'retail_price': '150.00',
             'package_weight_g': '200', 'package_length_cm': '10',
             'package_width_cm': '10', 'package_height_cm': '5'},
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.minimum_order_quantity)

    def test_valid_min_order_quantity_saves_as_int(self):
        resp = self.client.post(
            f'/tiktok-profiles/{self.profile.id}/edit/',
            {'name': 'Save Test Profile', 'minimum_order_quantity': '5',
             'quantity': '200', 'retail_price': '150.00',
             'package_weight_g': '200', 'package_length_cm': '10',
             'package_width_cm': '10', 'package_height_cm': '5'},
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.minimum_order_quantity, 5)

    def test_uncheck_is_active_saves_false(self):
        resp = self.client.post(
            f'/tiktok-profiles/{self.profile.id}/edit/',
            {'name': 'Save Test Profile', 'quantity': '200', 'retail_price': '150.00',
             'package_weight_g': '200', 'package_length_cm': '10',
             'package_width_cm': '10', 'package_height_cm': '5'},
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.is_active)

    def test_valid_decimal_fields_save_correctly(self):
        from decimal import Decimal
        resp = self.client.post(
            f'/tiktok-profiles/{self.profile.id}/edit/',
            {'name': 'Save Test Profile', 'quantity': '500',
             'retail_price': '299.99', 'package_weight_g': '350',
             'package_length_cm': '15', 'package_width_cm': '12',
             'package_height_cm': '8'},
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.quantity, 500)
        self.assertEqual(self.profile.retail_price, Decimal('299.99'))
        self.assertEqual(self.profile.package_weight_g, Decimal('350'))
        self.assertEqual(float(self.profile.package_length_cm), 15.0)

    def test_save_profile_with_country(self):
        """Setting country on a profile should persist"""
        resp = self.client.post(
            f'/tiktok-profiles/{self.profile.id}/edit/',
            {'name': 'Save Test Profile', 'country': str(self.country.id),
             'quantity': '200', 'retail_price': '150.00',
             'package_weight_g': '200', 'package_length_cm': '10',
             'package_width_cm': '10', 'package_height_cm': '5'},
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.country_id, self.country.id)

    def test_save_profile_clear_country(self):
        """Clearing country on a profile should set it to None"""
        self.profile.country = self.country
        self.profile.save()
        resp = self.client.post(
            f'/tiktok-profiles/{self.profile.id}/edit/',
            {'name': 'Save Test Profile', 'country': '',
             'quantity': '200', 'retail_price': '150.00',
             'package_weight_g': '200', 'package_length_cm': '10',
             'package_width_cm': '10', 'package_height_cm': '5'},
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.country_id)

    def test_profile_form_includes_template_dropdown_options(self):
        from pathlib import Path
        from apps.dashboard.views import _tiktok_profile_form_context

        context = _tiktok_profile_form_context(self.profile, False)
        options = context['tiktok_options']
        template_source = Path('src/apps/dashboard/templates/dashboard/tiktok_profile_form.html').read_text(encoding='utf-8')
        self.assertIn("Men's Tops/T-shirts", options['category'])
        self.assertIn('Cotton', options['materials'])
        self.assertIn('<select name="category"', template_source)
        self.assertIn('<select name="materials"', template_source)

    def test_delete_profile_removes_template_bindings_first(self):
        template = TShirtTemplate.objects.create(
            name='Bound Template',
            color='white',
            is_pod_template=True,
        )
        TShirtTemplateTikTokProfile.objects.create(
            template=template,
            country=self.country,
            profile=self.profile,
        )

        resp = self.client.post(f'/tiktok-profiles/{self.profile.id}/delete/')

        self.assertEqual(resp.status_code, 302)
        self.assertFalse(TikTokListingProfile.objects.filter(id=self.profile.id).exists())
        self.assertFalse(TShirtTemplateTikTokProfile.objects.filter(profile=self.profile).exists())

    def test_profile_list_shows_variant_status_and_refresh_action(self):
        TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_READY,
            image_urls={'image_2': 'https://easy.example/variant.jpg'},
        )

        resp = self.client.get('/tiktok-profiles/')

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '图片变体')
        self.assertContains(resp, '已就绪')
        self.assertContains(resp, f'/tiktok-profiles/{self.profile.id}/refresh-variants/')

    def test_profile_list_only_highlights_tiktok_menu(self):
        resp = self.client.get('/tiktok-profiles/')

        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertNotIn('href="/templates/" class="nav-link active"', html)
        self.assertIn('href="/tiktok-profiles/" class="nav-link px-4 active"', html)

    def test_manual_refresh_variants_queues_profile_refresh(self):
        with patch('apps.export_app.tiktok_image_variants.dispatch_tiktok_image_variant_refresh') as mocked:
            resp = self.client.post(f'/tiktok-profiles/{self.profile.id}/refresh-variants/', follow=True)

        self.assertEqual(resp.status_code, 200)
        variant = TikTokImageVariantSet.objects.get(profile=self.profile)
        self.assertEqual(variant.status, TikTokImageVariantSet.STATUS_REFRESHING)
        progress = variant.metadata['progress']
        self.assertEqual(progress['completed'], 0)
        self.assertEqual(progress['total'], len(variant.metadata['source_urls']))
        self.assertEqual(progress['phase'], 'queued')
        from apps.dashboard.models import BackgroundTask

        background_task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_TIKTOK_VARIANT_REFRESH)
        self.assertEqual(background_task.total, len(variant.metadata['source_urls']))
        self.assertEqual(background_task.metadata['profile_id'], self.profile.id)
        self.assertEqual(background_task.metadata['variant_id'], variant.id)
        mocked.assert_called_once_with(self.profile.id, background_task.id)
        self.assertContains(resp, '刷新中')
        self.assertContains(resp, f'0 / {progress["total"]}')

    def test_profile_list_shows_refresh_variant_progress(self):
        TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_REFRESHING,
            metadata={
                'progress': {
                    'completed': 3,
                    'total': 9,
                    'current_field': 'image_5',
                    'phase': 'running',
                    'percent': 33,
                },
            },
        )

        resp = self.client.get('/tiktok-profiles/')

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '3 / 9')
        self.assertContains(resp, 'image_5')
        self.assertNotContains(resp, 'http-equiv="refresh"')
        self.assertContains(resp, '/tasks/status/')
        self.assertContains(resp, '后台任务')

    def test_allow_variant_cleanup_marks_used_variants_expired(self):
        future = timezone.now() + timezone.timedelta(days=14)
        variant = TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_USED,
            image_urls={'image_2': 'https://easy.example/old.jpg'},
            expires_at=future,
        )

        resp = self.client.post(f'/tiktok-profiles/{self.profile.id}/allow-variant-cleanup/')

        self.assertEqual(resp.status_code, 302)
        variant.refresh_from_db()
        self.assertLessEqual(variant.expires_at, timezone.now())

    def test_prepare_tiktok_image_variants_command_refreshes_active_profiles(self):
        with patch('apps.templates_app.management.commands.prepare_tiktok_image_variants.refresh_tiktok_image_variants') as mocked:
            call_command('prepare_tiktok_image_variants', profile_id=[self.profile.id])

        mocked.assert_called_once_with(self.profile.id)


class TestTikTokProfileCopy(TestCase):
    """Test profile copy functionality"""

    def setUp(self):
        from django.contrib.auth.models import User
        self.client = Client()
        self.country = Country.objects.create(code='ID', name='Indonesia')
        self.user = User.objects.create_superuser('testadmin', 'admin@test.com', 'test123')
        self.user.profile.role = 'admin'
        self.user.profile.save()
        self.client.force_login(self.user)
        self.profile = TikTokListingProfile.objects.create(
            name='Original Profile', quantity=200, retail_price=150,
            country=self.country, is_active=True,
        )

    def test_copy_creates_new_profile(self):
        resp = self.client.get(f'/tiktok-profiles/{self.profile.id}/copy/')
        self.assertEqual(resp.status_code, 302)  # redirect to edit page

        new_profile = TikTokListingProfile.objects.filter(
            name='Original Profile - Copy'
        ).first()
        self.assertIsNotNone(new_profile)
        self.assertNotEqual(new_profile.id, self.profile.id)
        self.assertEqual(new_profile.quantity, 200)
        self.assertEqual(new_profile.retail_price, 150)
        self.assertEqual(new_profile.country_id, self.country.id)

    def test_copy_generates_unique_name(self):
        # Copy first time
        self.client.get(f'/tiktok-profiles/{self.profile.id}/copy/')
        # Copy second time
        resp = self.client.get(f'/tiktok-profiles/{self.profile.id}/copy/')
        self.assertEqual(resp.status_code, 302)

        names = TikTokListingProfile.objects.filter(
            name__startswith='Original Profile - Copy'
        ).values_list('name', flat=True).order_by('name')
        self.assertIn('Original Profile - Copy', names)
        self.assertIn('Original Profile - Copy 2', names)


class TestTikTokExportSelection(TestCase):
    """Dashboard TikTok export selection and export-count behavior."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_superuser('exportadmin', 'export@test.com', 'test123')
        self.user.profile.role = 'admin'
        self.user.profile.save()
        self.client.force_login(self.user)
        self.country = Country.objects.create(code='ID', name='Indonesia')

    def _product(self, title, export_count=0, status='completed'):
        product = Product.objects.create(
            country=self.country,
            title=title,
            status=status,
            created_by=self.user,
            tiktok_export_count=export_count,
        )
        return product

    def test_export_count_selects_unexported_products_by_default(self):
        already_exported = self._product('Already Exported', export_count=1)
        first = self._product('First Unexported')
        second = self._product('Second Unexported')

        with patch('apps.export_app.tiktok_export_jobs.enqueue_tiktok_export_job') as mocked:
            response = self.client.get('/products/export/', {'export_count': '2', 'country': 'ID'})

        self.assertEqual(response.status_code, 302)
        job = TikTokExportJob.objects.get()
        self.assertEqual(set(job.product_ids), {first.id, second.id})
        self.assertEqual(job.status, TikTokExportJob.STATUS_PENDING)
        self.assertEqual(response['Location'], '/exports/tiktok/')
        mocked.assert_called_once()
        from apps.dashboard.models import BackgroundTask

        background_task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_TIKTOK_EXPORT)
        self.assertEqual(background_task.total, len(job.product_ids))
        self.assertEqual(background_task.metadata['tiktok_export_job_id'], job.id)
        self.assertEqual(background_task.created_by, self.user)

        already_exported.refresh_from_db()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(already_exported.tiktok_export_count, 1)
        self.assertEqual(first.tiktok_export_count, 0)
        self.assertEqual(second.tiktok_export_count, 0)

    def test_exported_filter_orders_by_export_count_ascending(self):
        high_count = self._product('High Count', export_count=5)
        low_count = self._product('Low Count', export_count=1)
        mid_count = self._product('Mid Count', export_count=3)
        self._product('Never Exported', export_count=0)

        with patch('apps.export_app.tiktok_export_jobs.enqueue_tiktok_export_job') as mocked:
            response = self.client.get('/products/export/', {
                'export_count': '2',
                'country': 'ID',
                'export_status': 'exported',
            })

        self.assertEqual(response.status_code, 302)
        job = TikTokExportJob.objects.get()
        selected_ids = job.product_ids
        self.assertEqual(selected_ids, [low_count.id, mid_count.id])
        mocked.assert_called_once()

        low_count.refresh_from_db()
        mid_count.refresh_from_db()
        high_count.refresh_from_db()
        self.assertEqual(low_count.tiktok_export_count, 1)
        self.assertEqual(mid_count.tiktok_export_count, 3)
        self.assertEqual(high_count.tiktok_export_count, 5)

    def test_failed_auto_export_does_not_increment_count(self):
        product = self._product('Will Fail')

        with patch('apps.export_app.tiktok_export_jobs.create_tiktok_export_job', side_effect=ValueError('boom')):
            response = self.client.get('/products/export/', {'export_count': '1', 'country': 'ID'})

        self.assertEqual(response.status_code, 302)
        product.refresh_from_db()
        self.assertEqual(product.tiktok_export_count, 0)

    def test_product_list_links_to_tiktok_export_jobs(self):
        response = self.client.get('/products/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '/exports/tiktok/')
        self.assertContains(response, '导出记录')

    def test_tiktok_export_jobs_nav_is_below_product_library(self):
        response = self.client.get('/products/')

        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertLess(
            html.index('href="/products/"'),
            html.index('href="/exports/tiktok/"'),
        )

    def test_export_job_list_uses_chinese_copy_and_download_actions(self):
        pending = TikTokExportJob.objects.create(
            product_ids=[1, 2],
            status=TikTokExportJob.STATUS_PENDING,
            filename_prefix='tiktok_export_ID',
            created_by=self.user,
        )
        done = TikTokExportJob.objects.create(
            product_ids=[3],
            status=TikTokExportJob.STATUS_DONE,
            filename_prefix='tiktok_export_ID',
            output=b'xlsx',
            output_filename='tiktok_export_ID_20260617_153012.xlsx',
            completed_at=timezone.now(),
            created_by=self.user,
        )

        response = self.client.get('/exports/tiktok/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'TikTok 导出记录')
        self.assertContains(response, '等待处理')
        self.assertContains(response, '已完成')
        self.assertContains(response, f'tiktok_export_ID_{pending.created_at:%Y%m%d_%H%M%S}.xlsx')
        self.assertContains(response, done.output_filename)
        self.assertContains(response, f'/exports/tiktok/{done.id}/download/')
        self.assertNotContains(response, 'http-equiv="refresh"')
        self.assertContains(response, '/tasks/status/')
        self.assertContains(response, '后台任务')

    def test_tiktok_export_job_list_uses_fetch_progress_not_meta_refresh(self):
        template = Path('src/apps/dashboard/templates/dashboard/tiktok_export_job_list.html').read_text(encoding='utf-8')

        self.assertNotIn('http-equiv="refresh"', template)
        self.assertIn('fetch(', template)
        self.assertIn("{% url 'background_task_status' %}", template)

    def test_legacy_export_job_detail_url_is_removed(self):
        job = TikTokExportJob.objects.create(
            product_ids=[],
            status=TikTokExportJob.STATUS_PENDING,
            filename_prefix='tiktok_export_ID',
            created_by=self.user,
        )

        response = self.client.get(f'/exports/tiktok/{job.id}/')

        self.assertEqual(response.status_code, 404)

    def test_unready_export_download_redirects_to_export_list(self):
        job = TikTokExportJob.objects.create(
            product_ids=[],
            status=TikTokExportJob.STATUS_PENDING,
            filename_prefix='tiktok_export_ID',
            created_by=self.user,
        )

        response = self.client.get(f'/exports/tiktok/{job.id}/download/')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/exports/tiktok/')


class TestTikTokExportJobProcessing(TestCase):
    def setUp(self):
        self.country = Country.objects.create(code='ID', name='Indonesia')
        self.profile = TikTokListingProfile.objects.create(
            name='Job Profile', category='Men\'s Tops/T-shirts',
            brand='JobBrand', size_values='S,M', retail_price=150,
            quantity=100, cod='Y', materials='Cotton',
            country=self.country,
        )
        self.template = TShirtTemplate.objects.create(
            name='Job Template', color='white', is_pod_template=True,
        )
        TShirtTemplateTikTokProfile.objects.create(
            template=self.template, country=self.country, profile=self.profile,
        )

    def _product(self):
        product = Product.objects.create(
            country=self.country,
            title='Job Product',
            generation_mode='pod',
            template=self.template,
            tiktok_export_count=0,
        )
        sku = ProductSKU.objects.create(product=product)
        sku.mockup_image_url = 'https://example.com/job-product.jpg'
        sku.save()
        return product

    def test_process_tiktok_export_job_generates_xlsx_and_marks_ready_variant_used(self):
        from apps.dashboard.background_tasks import create_background_task
        from apps.dashboard.models import BackgroundTask
        from apps.export_app.tiktok_export_jobs import process_tiktok_export_job_now

        product = self._product()
        variant = TikTokImageVariantSet.objects.create(
            profile=self.profile,
            status=TikTokImageVariantSet.STATUS_READY,
            image_urls={'image_2': 'https://easy.example/variant-image-2.jpg'},
        )
        job = TikTokExportJob.objects.create(
            product_ids=[product.id],
            status=TikTokExportJob.STATUS_PENDING,
            filename_prefix='tiktok_export_ID',
        )
        background_task = create_background_task(
            task_type=BackgroundTask.TYPE_TIKTOK_EXPORT,
            title='TikTok 导出 1 个产品',
            total=len(job.product_ids),
            metadata={'tiktok_export_job_id': job.id, 'product_ids': job.product_ids},
        )

        with patch('apps.export_app.tiktok_export_jobs.enqueue_tiktok_variant_refresh') as mocked_refresh:
            process_tiktok_export_job_now(job.id, background_task_id=background_task.id)

        job.refresh_from_db()
        background_task.refresh_from_db()
        product.refresh_from_db()
        variant.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(job.status, TikTokExportJob.STATUS_DONE)
        self.assertEqual(background_task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(background_task.completed, len(job.product_ids))
        self.assertIn(f'/exports/tiktok/{job.id}/download/', background_task.result_url)
        self.assertTrue(bytes(job.output).startswith(b'PK'))
        self.assertEqual(product.tiktok_export_count, 1)
        self.assertEqual(variant.status, TikTokImageVariantSet.STATUS_USED)
        self.assertEqual(variant.export_job_id, job.id)
        self.assertTrue(self.profile.image_variant_needs_refresh)
        mocked_refresh.assert_called_once_with(self.profile.id)

    def test_process_missing_tiktok_export_job_is_noop(self):
        from apps.export_app.tiktok_export_jobs import process_tiktok_export_job_now

        result = process_tiktok_export_job_now(999999)

        self.assertIsNone(result)
