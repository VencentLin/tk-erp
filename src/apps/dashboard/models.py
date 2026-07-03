from django.conf import settings
from django.db import models


class BackgroundTask(models.Model):
    TYPE_PRODUCT_GENERATION = 'product_generation'
    TYPE_POD_GENERATION = 'pod_generation'
    TYPE_TEXT_BACKFILL = 'text_backfill'
    TYPE_TIKTOK_EXPORT = 'tiktok_export'
    TYPE_TIKTOK_VARIANT_REFRESH = 'tiktok_variant_refresh'
    TYPE_SPREADSHEET_IMAGE_REPLACE = 'spreadsheet_image_replace'
    TASK_TYPE_CHOICES = [
        (TYPE_PRODUCT_GENERATION, '产品生成'),
        (TYPE_POD_GENERATION, 'POD 生成'),
        (TYPE_TEXT_BACKFILL, '文本补全'),
        (TYPE_TIKTOK_EXPORT, 'TikTok 导出'),
        (TYPE_TIKTOK_VARIANT_REFRESH, 'TikTok 图片变体刷新'),
        (TYPE_SPREADSHEET_IMAGE_REPLACE, '表格图片替换'),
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
