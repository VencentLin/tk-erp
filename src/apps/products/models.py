from django.db import models
from django.conf import settings
from apps.core.models import Country
from apps.templates_app.models import TShirtTemplate
from apps.categories.models import PrintCategory, PromptPreset


class Product(models.Model):
    STATUS_CHOICES = [
        ('pending', '等待生成'), ('processing', '生成中'),
        ('completed', '已完成'), ('failed', '生成失败'),
        ('text_pending', '待补全文本'), ('text_processing', '文本补全中'),
    ]
    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name='products')
    category = models.ForeignKey(PrintCategory, on_delete=models.PROTECT, related_name='products', null=True, blank=True)
    template = models.ForeignKey(TShirtTemplate, on_delete=models.PROTECT, related_name='products', null=True, blank=True)
    prompt_preset = models.ForeignKey(PromptPreset, on_delete=models.PROTECT, related_name='products', null=True, blank=True, help_text='直接使用 .md 提示词预设')
    template_key = models.CharField(max_length=64, blank=True, default='', help_text='V6 产品模板 key，如 tshirt_white')
    generation_mode = models.CharField(max_length=16, choices=[('direct', 'AI 直出'), ('pod', 'POD 贴图'), ('source_image', '图片素材')], default='direct')
    print_design = models.ForeignKey('categories.PrintDesign', on_delete=models.PROTECT, null=True, blank=True, related_name='products')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='generated_products', db_index=True)

    title = models.CharField(max_length=512, blank=True, default='')
    description = models.TextField(blank=True, default='')
    size_info = models.CharField(max_length=256, blank=True, default='')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True)
    seed = models.IntegerField(default=0)
    background = models.CharField(max_length=256, blank=True, default='')
    error_message = models.TextField(blank=True, default='')
    tiktok_export_count = models.PositiveIntegerField(default=0, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '生成产品'
        verbose_name_plural = '生成产品'
        ordering = ['-created_at']

    def __str__(self):
        return f'Product #{self.id} - {self.title[:50]}'


class ProductSKU(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='skus')
    template = models.ForeignKey(TShirtTemplate, on_delete=models.PROTECT, null=True, blank=True)
    mockup_image = models.ImageField(upload_to='products/skus/%Y/%m/', blank=True, null=True)
    mockup_image_url = models.URLField(max_length=1024, blank=True, default='')
    mockup_image_delete_url = models.URLField(max_length=1024, blank=True, default='')
    sku_name = models.CharField(max_length=128, blank=True, default='', help_text='SKU 显示名称（如 Black/White）')

    @property
    def display_image_url(self):
        return self.mockup_image_url or (self.mockup_image.url if self.mockup_image else '')

    class Meta:
        verbose_name = '产品SKU'
        verbose_name_plural = '产品SKU'

    def __str__(self):
        if self.sku_name:
            return f'SKU #{self.id} - {self.sku_name}'
        if self.template:
            return f'SKU #{self.id} - {self.template.color}'
        return f'SKU #{self.id}'


class ImageAsset(models.Model):
    """图片素材库 — 采集的成品 T 恤图，不需要 ComfyUI 生成"""
    COLOR_CHOICES = [
        ('black', '黑色'),
        ('white', '白色'),
    ]
    image = models.ImageField(upload_to='assets/source/%Y/%m/')
    image_url = models.URLField(max_length=1024, blank=True, default='')
    image_delete_url = models.URLField(max_length=1024, blank=True, default='')
    color = models.CharField(max_length=16, choices=COLOR_CHOICES)
    original_filename = models.CharField(max_length=512, blank=True, default='')
    source_folder = models.CharField(max_length=512, blank=True, default='')
    file_hash = models.CharField(max_length=64, blank=True, default='', db_index=True)
    is_active = models.BooleanField(default=True)
    created_product = models.ForeignKey(
        Product, null=True, blank=True, on_delete=models.SET_NULL, related_name='source_assets',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = '图片素材'
        verbose_name_plural = '图片素材'
        ordering = ['-created_at']

    @property
    def display_image_url(self):
        return self.image_url or (self.image.url if self.image else '')

    def __str__(self):
        return self.original_filename or f'Asset #{self.id}'
