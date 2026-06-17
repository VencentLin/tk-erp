from django.conf import settings
from django.db import models


class TikTokExportJob(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_WAITING_FOR_VARIANT = 'waiting_for_variant'
    STATUS_EXPORTING = 'exporting'
    STATUS_REFRESHING_NEXT = 'refreshing_next'
    STATUS_DONE = 'done'
    STATUS_FAILED = 'failed'
    TERMINAL_STATUSES = (STATUS_DONE, STATUS_FAILED)
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_WAITING_FOR_VARIANT, 'Waiting for variant'),
        (STATUS_EXPORTING, 'Exporting'),
        (STATUS_REFRESHING_NEXT, 'Refreshing next'),
        (STATUS_DONE, 'Done'),
        (STATUS_FAILED, 'Failed'),
    ]

    product_ids = models.JSONField(default=list)
    profile = models.ForeignKey(
        'templates_app.TikTokListingProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='tiktok_export_jobs',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='tiktok_export_jobs',
    )
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    filename_prefix = models.CharField(max_length=128, default='tiktok_export')
    output = models.BinaryField(null=True, blank=True)
    output_filename = models.CharField(max_length=255, blank=True, default='')
    error_message = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['profile', 'status', 'id'], name='export_app_profile_2d0379_idx'),
            models.Index(fields=['status', 'created_at'], name='export_app_status_127493_idx'),
        ]

    @property
    def is_terminal(self):
        return self.status in self.TERMINAL_STATUSES

    @property
    def can_download(self):
        return self.status == self.STATUS_DONE and bool(self.output)
