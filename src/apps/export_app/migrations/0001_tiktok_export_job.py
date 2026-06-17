from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('templates_app', '0008_tiktok_image_variant_set'),
    ]

    operations = [
        migrations.CreateModel(
            name='TikTokExportJob',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('product_ids', models.JSONField(default=list)),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('waiting_for_variant', 'Waiting for variant'), ('exporting', 'Exporting'), ('refreshing_next', 'Refreshing next'), ('done', 'Done'), ('failed', 'Failed')], db_index=True, default='pending', max_length=32)),
                ('filename_prefix', models.CharField(default='tiktok_export', max_length=128)),
                ('output', models.BinaryField(blank=True, null=True)),
                ('output_filename', models.CharField(blank=True, default='', max_length=255)),
                ('error_message', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='tiktok_export_jobs', to=settings.AUTH_USER_MODEL)),
                ('profile', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='tiktok_export_jobs', to='templates_app.tiktoklistingprofile')),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='tiktokexportjob',
            index=models.Index(fields=['profile', 'status', 'id'], name='export_app_profile_2d0379_idx'),
        ),
        migrations.AddIndex(
            model_name='tiktokexportjob',
            index=models.Index(fields=['status', 'created_at'], name='export_app_status_127493_idx'),
        ),
    ]
