from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('templates_app', '0007_tiktoklistingprofile_country_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='TikTokImageVariantSet',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('status', models.CharField(choices=[('ready', 'Ready'), ('used', 'Used'), ('refreshing', 'Refreshing'), ('failed', 'Failed'), ('superseded', 'Superseded')], db_index=True, max_length=16)),
                ('image_urls', models.JSONField(blank=True, default=dict)),
                ('image_delete_urls', models.JSONField(blank=True, default=dict)),
                ('metadata', models.JSONField(blank=True, default=dict)),
                ('export_job_id', models.PositiveBigIntegerField(blank=True, db_index=True, null=True)),
                ('used_at', models.DateTimeField(blank=True, null=True)),
                ('expires_at', models.DateTimeField(blank=True, db_index=True, null=True)),
                ('error_message', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('profile', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='image_variant_sets', to='templates_app.tiktoklistingprofile')),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='tiktokimagevariantset',
            index=models.Index(fields=['profile', 'status', 'created_at'], name='templates_a_profile_a8ecce_idx'),
        ),
        migrations.AddIndex(
            model_name='tiktokimagevariantset',
            index=models.Index(fields=['status', 'expires_at'], name='templates_a_status_eb13bf_idx'),
        ),
    ]
