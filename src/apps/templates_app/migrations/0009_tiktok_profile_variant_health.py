from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('templates_app', '0008_tiktok_image_variant_set'),
    ]

    operations = [
        migrations.AddField(
            model_name='tiktoklistingprofile',
            name='image_variant_error',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='tiktoklistingprofile',
            name='image_variant_needs_refresh',
            field=models.BooleanField(db_index=True, default=False),
        ),
    ]
