from django.db import models


class TikTokListingProfile(models.Model):
    """TikTok 上架模板配置 — 可复用的静态字段配置，多个 TShirtTemplate 共享"""
    name = models.CharField(max_length=128, unique=True)
    is_active = models.BooleanField(default=True)

    country = models.ForeignKey(
        'core.Country', on_delete=models.PROTECT, null=True, blank=True,
        related_name='tiktok_listing_profiles',
        help_text='该配置适用于哪个 TikTok 国家/市场',
    )

    category = models.CharField(max_length=255, default="Men's Tops/T-shirts")
    brand = models.CharField(max_length=255, default='No brand', blank=True)
    product_description = models.TextField(blank=True, default='')
    image_2 = models.URLField(max_length=1024, blank=True, default='https://erpsystem-lazada.oss-cn-hongkong.aliyuncs.com/futu/22.png')
    image_3 = models.URLField(max_length=1024, blank=True, default='https://erpsystem-lazada.oss-cn-hongkong.aliyuncs.com/futu/16.jpg')
    image_4 = models.URLField(max_length=1024, blank=True, default='https://erpsystem-lazada.oss-cn-hongkong.aliyuncs.com/futu/8.jpeg')
    image_5 = models.URLField(max_length=1024, blank=True, default='https://erpsystem-lazada.oss-cn-hongkong.aliyuncs.com/futu/25.jpeg')
    image_6 = models.URLField(max_length=1024, blank=True, default='https://erpsystem-lazada.oss-cn-hongkong.aliyuncs.com/futu/15.png')
    image_7 = models.URLField(max_length=1024, blank=True, default='https://erpsystem-lazada.oss-cn-hongkong.aliyuncs.com/futu/2.jpg')
    image_8 = models.URLField(max_length=1024, blank=True, default='https://erpsystem-lazada.oss-cn-hongkong.aliyuncs.com/futu/6.jpeg')
    image_9 = models.URLField(max_length=1024, blank=True, default='https://img.lazcdn.com/g/p/6bd0f1a342b3ff394276c50855610469.jpg')

    primary_variation_name = models.CharField(max_length=30, default='COLOR')
    primary_variation_value = models.CharField(max_length=255, default='Default')
    primary_variation_image = models.URLField(max_length=1024, blank=True, default='')
    secondary_variation_name = models.CharField(max_length=30, default='SIZE')
    size_values = models.CharField(max_length=255, default='S,M,L,XL,2XL,3XL,4XL')

    package_weight_g = models.DecimalField(max_digits=10, decimal_places=2, default=200)
    package_length_cm = models.DecimalField(max_digits=10, decimal_places=2, default=10)
    package_width_cm = models.DecimalField(max_digits=10, decimal_places=2, default=10)
    package_height_cm = models.DecimalField(max_digits=10, decimal_places=2, default=5)
    delivery = models.TextField(blank=True, default='The delivery options for this product are the same as the delivery options for the shop.  ')
    retail_price = models.DecimalField(max_digits=12, decimal_places=2, default=300)
    quantity = models.PositiveIntegerField(default=200)
    seller_sku_prefix = models.CharField(max_length=32, blank=True, default='')
    minimum_order_quantity = models.PositiveIntegerField(null=True, blank=True)
    size_chart = models.URLField(max_length=1024, blank=True, default='https://img.lazcdn.com/g/p/6bd0f1a342b3ff394276c50855610469.jpg')
    cod = models.CharField(max_length=1, choices=[('Y', 'Y'), ('N', 'N')], default='Y')
    shipping_insurance = models.CharField(max_length=32, default='Optional')

    materials = models.CharField(max_length=255, blank=True, default='Cotton')
    pattern = models.CharField(max_length=255, blank=True, default='Digital Print')
    neckline = models.CharField(max_length=255, blank=True, default='Crew Neck')
    sleeve_length = models.CharField(max_length=255, blank=True, default='3/4 Sleeve')
    season = models.CharField(max_length=255, blank=True, default='All Seasons')
    style = models.CharField(max_length=255, blank=True, default='Basic')
    fit = models.CharField(max_length=255, blank=True, default='Fitted')
    stretch = models.CharField(max_length=255, blank=True, default='')
    washing_instructions = models.CharField(max_length=255, blank=True, default='Machine Washable')
    waist_height = models.CharField(max_length=255, blank=True, default='')
    image_variant_needs_refresh = models.BooleanField(default=False, db_index=True)
    image_variant_error = models.TextField(blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'TikTok 上架配置'
        verbose_name_plural = 'TikTok 上架配置'
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({"active" if self.is_active else "inactive"})'

    @property
    def size_list(self):
        """返回清洗后的尺码列表"""
        return [s.strip() for s in self.size_values.split(',') if s.strip()]

    @property
    def image_variant_status(self):
        if self.image_variant_sets.filter(status=TikTokImageVariantSet.STATUS_REFRESHING).exists():
            return 'Refreshing'
        if self.image_variant_needs_refresh:
            return 'Failed'
        if self.image_variant_sets.filter(status=TikTokImageVariantSet.STATUS_READY).exists():
            return 'Ready'
        return 'Missing'

    @property
    def current_refreshing_variant_set(self):
        return (
            self.image_variant_sets
            .filter(status=TikTokImageVariantSet.STATUS_REFRESHING)
            .order_by('-created_at', '-id')
            .first()
        )

    @property
    def image_variant_progress(self):
        variant = self.current_refreshing_variant_set
        if not variant:
            return {}
        metadata = variant.metadata or {}
        progress = metadata.get('progress') or {}
        source_urls = metadata.get('source_urls') or {}
        total = progress.get('total') or len(source_urls)
        completed = progress.get('completed') or 0
        if progress.get('percent') is not None:
            percent = progress.get('percent')
        else:
            percent = int(completed * 100 / total) if total else 0
        return {
            'phase': progress.get('phase') or 'queued',
            'total': total,
            'completed': completed,
            'current_field': progress.get('current_field') or '',
            'current_index': progress.get('current_index') or 0,
            'percent': percent,
        }


class TikTokImageVariantSet(models.Model):
    """EasyImage-hosted rotated copies for fixed TikTok profile image URLs."""
    STATUS_READY = 'ready'
    STATUS_USED = 'used'
    STATUS_REFRESHING = 'refreshing'
    STATUS_FAILED = 'failed'
    STATUS_SUPERSEDED = 'superseded'
    STATUS_CHOICES = [
        (STATUS_READY, 'Ready'),
        (STATUS_USED, 'Used'),
        (STATUS_REFRESHING, 'Refreshing'),
        (STATUS_FAILED, 'Failed'),
        (STATUS_SUPERSEDED, 'Superseded'),
    ]

    profile = models.ForeignKey(
        TikTokListingProfile,
        on_delete=models.CASCADE,
        related_name='image_variant_sets',
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, db_index=True)
    image_urls = models.JSONField(default=dict, blank=True)
    image_delete_urls = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    export_job_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True)
    used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    error_message = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['profile', 'status', 'created_at'], name='templates_a_profile_a8ecce_idx'),
            models.Index(fields=['status', 'expires_at'], name='templates_a_status_eb13bf_idx'),
        ]

    def __str__(self):
        return f'{self.profile_id}:{self.status}:{self.created_at:%Y%m%d%H%M%S}'


class TShirtTemplateTikTokProfile(models.Model):
    """模板+国家 → TikTok 上架配置的绑定关系"""
    template = models.ForeignKey(
        'TShirtTemplate', on_delete=models.CASCADE,
        related_name='tiktok_profile_bindings',
    )
    country = models.ForeignKey(
        'core.Country', on_delete=models.PROTECT,
        related_name='template_tiktok_profile_bindings',
    )
    profile = models.ForeignKey(
        TikTokListingProfile, on_delete=models.PROTECT,
        related_name='template_bindings',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '模板-国家 TikTok 绑定'
        verbose_name_plural = '模板-国家 TikTok 绑定'
        unique_together = [('template', 'country')]
        ordering = ['template', 'country']

    def __str__(self):
        return f'{self.template.name} + {self.country.code} → {self.profile.name}'


class TShirtTemplate(models.Model):
    COLOR_CHOICES = [
        ('white', '白色'), ('black', '黑色'), ('gray', '灰色'),
        ('navy', '深蓝'), ('red', '红色'), ('other', '其他颜色'),
    ]
    name = models.CharField(max_length=128)
    image = models.ImageField(upload_to='templates/%Y/%m/', blank=True)
    image_url = models.URLField(max_length=1024, blank=True, default='')
    image_delete_url = models.URLField(max_length=1024, blank=True, default='')
    color = models.CharField(max_length=16, choices=COLOR_CHOICES, default='white')
    prompt_body = models.TextField(blank=True, default='', help_text='豆包生成的版型提示词（含版型/颜色/领型/袖长）')
    fabric = models.CharField(max_length=256, blank=True, default='', help_text='面料描述，如 premium cotton, 230gsm')
    sizes = models.CharField(max_length=128, blank=True, default='XS,S,M,L,XL,XXL,3XL,4XL', help_text='可选尺码，逗号分隔')
    # POD 字段
    is_pod_template = models.BooleanField(default=False, help_text='可用于 POD 贴图模式')
    template_view = models.CharField(max_length=16, default='front', help_text='模板视图 (front only in v1)')
    print_area_x = models.IntegerField(null=True, blank=True, help_text='印花区域 X 坐标 (px)')
    print_area_y = models.IntegerField(null=True, blank=True, help_text='印花区域 Y 坐标 (px)')
    print_area_width = models.IntegerField(null=True, blank=True, help_text='印花区域宽度 (px)')
    print_area_height = models.IntegerField(null=True, blank=True, help_text='印花区域高度 (px)')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    tiktok_listing_profile = models.ForeignKey(
        TikTokListingProfile, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='templates', verbose_name='TikTok 上架配置',
    )

    class Meta:
        verbose_name = 'T恤模板'
        verbose_name_plural = 'T恤模板'
        ordering = ['-created_at']

    @property
    def display_image_url(self):
        return self.image_url or (self.image.url if self.image else '')

    def __str__(self):
        return f'{self.name} ({self.color})'
