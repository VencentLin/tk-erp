"""产品导出 — CSV + 图片包 (V2) + TikTok XLSX"""
import csv, io, zipfile, os, copy
from pathlib import Path
from openpyxl import load_workbook
from django.http import HttpResponse
from apps.products.models import Product
from apps.templates_app.models import (
    TikTokImageVariantSet,
    TikTokListingProfile,
    TShirtTemplateTikTokProfile,
)
from apps.storage.image_helpers import get_image_bytes

# TikTok 模板路径
_TEMPLATE_DIR = Path(__file__).resolve().parent / 'resources'
_TIKTOK_TEMPLATE = _TEMPLATE_DIR / 'tiktok_listing_template.xlsx'


def export_products_csv(product_ids):
    products = Product.objects.filter(id__in=product_ids).prefetch_related('skus__template').select_related('country', 'category', 'prompt_preset')
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Product ID', 'Title', 'Description', 'Size', 'Country', 'Category', 'SKU Colors', 'Status', 'Created At'])
    for p in products:
        sku_colors = ', '.join(
            (s.sku_name if s.sku_name else (s.template.get_color_display() if s.template else f'SKU#{s.id}'))
            for s in p.skus.all()
        )
        # V7: category fallback — source_image > prompt_preset > category > '-'
        if p.generation_mode == 'source_image':
            category_name = '图片素材库'
        elif p.prompt_preset:
            category_name = p.prompt_preset.name
        elif p.category:
            category_name = p.category.name
        else:
            category_name = '-'
        writer.writerow([p.id, p.title, p.description, p.size_info, p.country.name, category_name, sku_colors, p.get_status_display(), p.created_at.strftime('%Y-%m-%d %H:%M')])
    return output.getvalue()


def export_products_zip(product_ids):
    products = Product.objects.filter(id__in=product_ids).prefetch_related('skus').select_related('country', 'category', 'prompt_preset')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('products.csv', export_products_csv(product_ids))
        for p in products:
            for sku in p.skus.all():
                try:
                    img_bytes = get_image_bytes(sku, 'mockup_image')
                    zf.writestr(f'images/{p.id}_sku{sku.id}.jpg', img_bytes)
                except Exception:
                    pass
    buf.seek(0)
    return buf.getvalue()


def build_export_response(product_ids, filename='export'):
    return HttpResponse(export_products_zip(product_ids), content_type='application/zip',
                        headers={'Content-Disposition': f'attachment; filename="{filename}.zip"'})


# ============================================================
# TikTok XLSX Export
# ============================================================

TIKTOK_COLUMNS = {
    'A': 'category', 'B': 'brand', 'C': 'product_name', 'D': 'description',
    'E': 'main_image', 'F': 'image_2', 'G': 'image_3', 'H': 'image_4',
    'I': 'image_5', 'J': 'image_6', 'K': 'image_7', 'L': 'image_8',
    'M': 'image_9', 'N': 'primary_variation_name', 'O': 'primary_variation_value',
    'P': 'primary_variation_image', 'Q': 'secondary_variation_name',
    'R': 'secondary_variation_value', 'S': 'package_weight_g',
    'T': 'package_length_cm', 'U': 'package_width_cm', 'V': 'package_height_cm',
    'W': 'delivery', 'X': 'retail_price', 'Y': 'pre_order_time',
    'Z': 'quantity', 'AA': 'seller_sku', 'AB': 'size_chart', 'AC': 'cod',
    'AD': 'materials', 'AE': 'pattern', 'AF': 'neckline',
    'AG': 'sleeve_length', 'AH': 'season', 'AI': 'style', 'AJ': 'fit',
    'AK': 'stretch', 'AL': 'washing_instructions', 'AM': 'waist_height',
}

TIKTOK_VARIANT_IMAGE_FIELDS = (
    'image_2', 'image_3', 'image_4', 'image_5', 'image_6', 'image_7', 'image_8', 'image_9',
    'primary_variation_image', 'size_chart',
)


def _load_template_workbook():
    if not _TIKTOK_TEMPLATE.exists():
        raise FileNotFoundError(
            f'TikTok template not found at {_TIKTOK_TEMPLATE}. '
        )
    return load_workbook(_TIKTOK_TEMPLATE)


def _sheet_column_values(ws, col, key_col=None, key_value=None):
    values = []
    seen = set()
    for row in range(1, ws.max_row + 1):
        if key_col is not None and ws.cell(row, key_col).value != key_value:
            continue
        value = ws.cell(row, col).value
        if value in (None, ''):
            continue
        value = str(value).strip()
        if value and value not in seen:
            values.append(value)
            seen.add(value)
    return values


def get_tiktok_template_form_options(category=None):
    wb = _load_template_workbook()
    category_value = category or "Men's Tops/T-shirts"
    hidden_attr = wb['HiddenAttr']
    categories = _sheet_column_values(wb['Category'], 1)
    attribute_map = {
        item: {
            'materials': _sheet_column_values(hidden_attr, 2, key_col=1, key_value=item),
            'pattern': _sheet_column_values(hidden_attr, 4, key_col=3, key_value=item),
            'neckline': _sheet_column_values(hidden_attr, 6, key_col=5, key_value=item),
            'sleeve_length': _sheet_column_values(hidden_attr, 8, key_col=7, key_value=item),
            'season': _sheet_column_values(hidden_attr, 10, key_col=9, key_value=item),
            'style': _sheet_column_values(hidden_attr, 12, key_col=11, key_value=item),
            'fit': _sheet_column_values(hidden_attr, 14, key_col=13, key_value=item),
            'stretch': _sheet_column_values(hidden_attr, 16, key_col=15, key_value=item),
            'washing_instructions': _sheet_column_values(hidden_attr, 18, key_col=17, key_value=item),
            'waist_height': [],
        }
        for item in categories
    }
    selected = attribute_map.get(category_value) or attribute_map.get("Men's Tops/T-shirts", {})
    return {
        'category': categories,
        'brand': _sheet_column_values(wb['Brand'], 1) or ['No brand'],
        'cod': ['Y', 'N'],
        'all_attribute_options': attribute_map,
        **selected,
    }


def _resolve_profile(product):
    """按 product.template + product.country 精确匹配绑定关系，无绑定时报错（不回退）"""
    if not product.template_id:
        raise ValueError(f'Product #{product.id} has no T-shirt template.')

    binding = (
        TShirtTemplateTikTokProfile.objects
        .select_related('profile')
        .filter(
            template_id=product.template_id,
            country_id=product.country_id,
            profile__is_active=True,
        )
        .first()
    )
    if binding:
        return binding.profile

    # 明确报错，不做静默回退
    country_name = product.country.name if product.country else 'unknown'
    template_name = product.template.name if product.template else 'unknown'
    raise ValueError(
        f'Missing TikTok profile binding for template "{template_name}" '
        f'and country "{country_name}".'
    )


def _get_main_image_url(product):
    sku = product.skus.first()
    if sku:
        url = sku.display_image_url
        if url:
            return url
    return ''


def _make_seller_sku(profile, product_id, size):
    prefix = (profile.seller_sku_prefix or '').strip()
    if prefix:
        sku = f'{prefix}-{product_id}-{size}'
    else:
        sku = f'TK-{product_id}-{size}'
    return sku[:50]


def resolve_tiktok_profile_image_urls(profile):
    urls = {field: getattr(profile, field, '') for field in TIKTOK_VARIANT_IMAGE_FIELDS}
    variant = (
        TikTokImageVariantSet.objects
        .filter(profile=profile, status=TikTokImageVariantSet.STATUS_READY)
        .order_by('-created_at', '-id')
        .first()
    )
    if not variant:
        return urls
    for field in TIKTOK_VARIANT_IMAGE_FIELDS:
        variant_url = (variant.image_urls or {}).get(field)
        if variant_url:
            urls[field] = variant_url
    return urls


def export_products_tiktok_xlsx(product_ids) -> bytes:
    products = list(Product.objects.filter(id__in=product_ids)
                    .prefetch_related('skus')
                    .select_related('template', 'country'))

    if not products:
        raise ValueError('No products selected for export.')

    # 同国家验证：TikTok 导出仅允许同一国家的产品
    country_ids = set(p.country_id for p in products)
    if len(country_ids) > 1:
        country_names = sorted(set(p.country.name for p in products))
        raise ValueError(
            f'TikTok 导出仅支持同一国家的产品，当前选择了 {len(country_names)} 个国家：'
            f'{", ".join(country_names)}。请先筛选国家后再导出。'
        )

    missing = [p.id for p in products if not _get_main_image_url(p)]
    if missing:
        raise ValueError(
            f'Products {", ".join(str(i) for i in missing)} have no main image. '
        )

    wb = _load_template_workbook()
    ws = wb['Template']

    DATA_START_ROW = 6
    max_data_row = max(ws.max_row, 5000)
    for row in range(DATA_START_ROW, max_data_row + 1):
        for col_letter in TIKTOK_COLUMNS:
            cell = ws[f'{col_letter}{row}']
            cell.value = None

    current_row = DATA_START_ROW
    col_ref = {v: k for k, v in TIKTOK_COLUMNS.items()}

    for product in products:
        profile = _resolve_profile(product)
        if profile is None:
            raise ValueError(
                'No TikTok listing profile available. '
            )

        sizes = profile.size_list
        if not sizes:
            sizes = ['One Size']

        main_image = _get_main_image_url(product)
        description = profile.product_description or product.description or ''
        profile_image_urls = resolve_tiktok_profile_image_urls(profile)

        for idx, size in enumerate(sizes):
            r = current_row

            ws[f'{col_ref["category"]}{r}'] = profile.category
            ws[f'{col_ref["brand"]}{r}'] = profile.brand or 'No brand'
            ws[f'{col_ref["product_name"]}{r}'] = product.title or 'Untitled'
            ws[f'{col_ref["description"]}{r}'] = description
            ws[f'{col_ref["main_image"]}{r}'] = main_image
            ws[f'{col_ref["image_2"]}{r}'] = profile_image_urls['image_2']
            ws[f'{col_ref["image_3"]}{r}'] = profile_image_urls['image_3']
            ws[f'{col_ref["image_4"]}{r}'] = profile_image_urls['image_4']
            ws[f'{col_ref["image_5"]}{r}'] = profile_image_urls['image_5']
            ws[f'{col_ref["image_6"]}{r}'] = profile_image_urls['image_6']
            ws[f'{col_ref["image_7"]}{r}'] = profile_image_urls['image_7']
            ws[f'{col_ref["image_8"]}{r}'] = profile_image_urls['image_8']
            ws[f'{col_ref["image_9"]}{r}'] = profile_image_urls['image_9']
            ws[f'{col_ref["primary_variation_name"]}{r}'] = profile.primary_variation_name
            ws[f'{col_ref["primary_variation_value"]}{r}'] = profile.primary_variation_value
            ws[f'{col_ref["primary_variation_image"]}{r}'] = profile_image_urls['primary_variation_image'] or ''
            ws[f'{col_ref["secondary_variation_name"]}{r}'] = profile.secondary_variation_name
            ws[f'{col_ref["secondary_variation_value"]}{r}'] = size
            ws[f'{col_ref["package_weight_g"]}{r}'] = float(profile.package_weight_g)
            ws[f'{col_ref["package_length_cm"]}{r}'] = float(profile.package_length_cm)
            ws[f'{col_ref["package_width_cm"]}{r}'] = float(profile.package_width_cm)
            ws[f'{col_ref["package_height_cm"]}{r}'] = float(profile.package_height_cm)
            if idx == 0:
                ws[f'{col_ref["delivery"]}{r}'] = profile.delivery
            else:
                ws[f'{col_ref["delivery"]}{r}'] = ''
            ws[f'{col_ref["retail_price"]}{r}'] = float(profile.retail_price)
            ws[f'{col_ref["pre_order_time"]}{r}'] = None
            ws[f'{col_ref["quantity"]}{r}'] = profile.quantity
            ws[f'{col_ref["seller_sku"]}{r}'] = _make_seller_sku(profile, product.id, size)
            ws[f'{col_ref["size_chart"]}{r}'] = profile_image_urls['size_chart']
            ws[f'{col_ref["cod"]}{r}'] = profile.cod
            ws[f'{col_ref["materials"]}{r}'] = profile.materials
            ws[f'{col_ref["pattern"]}{r}'] = profile.pattern
            ws[f'{col_ref["neckline"]}{r}'] = profile.neckline
            ws[f'{col_ref["sleeve_length"]}{r}'] = profile.sleeve_length
            ws[f'{col_ref["season"]}{r}'] = profile.season
            ws[f'{col_ref["style"]}{r}'] = profile.style
            ws[f'{col_ref["fit"]}{r}'] = profile.fit
            ws[f'{col_ref["stretch"]}{r}'] = profile.stretch
            ws[f'{col_ref["washing_instructions"]}{r}'] = profile.washing_instructions
            ws[f'{col_ref["waist_height"]}{r}'] = profile.waist_height

            current_row += 1

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def build_tiktok_export_response(product_ids, filename='tiktok_export'):
    import datetime
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    full_name = f'{filename}_{ts}'
    return HttpResponse(
        export_products_tiktok_xlsx(product_ids),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{full_name}.xlsx"'},
    )
