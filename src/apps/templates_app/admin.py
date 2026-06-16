from django.contrib import admin
from django.utils.html import format_html
from .models import TShirtTemplate, TikTokListingProfile


@admin.register(TShirtTemplate)
class TShirtTemplateAdmin(admin.ModelAdmin):
    list_display = ['name', 'color', 'is_active', 'tiktok_listing_profile', 'created_at']
    list_filter = ['color', 'is_active', 'is_pod_template']
    search_fields = ['name', 'prompt_body']
    readonly_fields = ['created_at']
    fields = ['name', 'image', 'color', 'prompt_body', 'fabric', 'sizes',
              'is_pod_template', 'template_view', 'tiktok_listing_profile',
              'print_area_x', 'print_area_y', 'print_area_width', 'print_area_height',
              'is_active', 'created_at']


@admin.register(TikTokListingProfile)
class TikTokListingProfileAdmin(admin.ModelAdmin):
    list_display = ['name', 'category', 'retail_price', 'quantity', 'is_active', 'updated_at']
    list_filter = ['is_active']
    search_fields = ['name', 'category']
    readonly_fields = ['created_at', 'updated_at']
