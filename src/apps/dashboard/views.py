"""运营面板视图 — V2 分类驱动生成"""
import json, io, threading, sys, os, random, time, re, uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
os.environ.setdefault('ORT_PROVIDERS', 'CPUExecutionProvider')

_ACTIVE_LOCAL_JOB_FILES = set()

from pathlib import Path
from PIL import Image
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.contrib.auth.models import User
from django.db.models import Count, F, Q
from django.db import close_old_connections
from django.core.paginator import Paginator
from django.conf import settings
from django.core.files.base import ContentFile
from django.views.decorators.http import require_GET
from django.utils import timezone
from django.utils.text import get_valid_filename

from apps.templates_app.models import TShirtTemplate, TikTokImageVariantSet, TikTokListingProfile
from apps.products.models import Product, ProductSKU, ImageAsset
from apps.generation.pod_models import (
    POD_MODEL_POOL,
    get_pod_model_by_key,
    group_jobs_by_pod_model,
    select_pod_model,
)
from apps.core.models import Country, Store
from apps.categories.models import PrintCategory, PromptPreset, PrintDesignPreset, PrintDesign, PODModelBlock
from apps.dashboard.background_tasks import serialize_background_task, sync_celery_failures
from apps.dashboard.models import BackgroundTask


def _enabled_pod_model_options():
    return [
        model for model in sorted(POD_MODEL_POOL, key=lambda m: (m.get('sort_order', 999), m['key']))
        if model.get('enabled', True)
    ]


def _get_visible_products(user):
    """Return queryset of products visible to user.
    - completed: visible to all users
    - other statuses: visible only to creator
    - NULL created_by (legacy): completed = all visible, others = staff-only
    """
    qs = Product.objects.all()
    if user.is_staff:
        return qs  # Admin sees everything
    return qs.filter(
        Q(status='completed') | Q(created_by=user) |
        Q(status__in=['pending', 'processing', 'text_processing', 'text_pending', 'failed'],
          created_by__isnull=True)  # won't match due to Q logic — NULL products hidden from regular users
    ).filter(
        Q(status='completed') | Q(created_by=user)
    )


def _get_product_visible_queryset(user, account_filter='me'):
    """Get products filtered by account.
    account_filter: 'me' (default), 'all' (staff only), or user_id string
    """
    if not user.is_staff or account_filter == 'me':
        return _get_visible_products(user).filter(created_by=user)
    elif account_filter == 'all':
        return Product.objects.all()
    elif account_filter.isdigit():
        return Product.objects.filter(created_by_id=int(account_filter))
    return _get_visible_products(user).filter(created_by=user)


def _apply_product_filters(products, country_code='', status='', export_status='unexported'):
    if country_code:
        products = products.filter(country__code=country_code)
    if status:
        products = products.filter(status=status)
    if export_status == 'exported':
        products = products.filter(tiktok_export_count__gt=0)
    elif export_status != 'all':
        products = products.filter(tiktok_export_count=0)
    return products


def _order_products_for_tiktok_export(products, export_status='unexported'):
    if export_status == 'exported':
        return products.order_by('tiktok_export_count', '-created_at', 'id')
    return products.order_by('-created_at', 'id')


def _parse_positive_int(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


PRODUCT_PAGE_SIZE_OPTIONS = [20, 50, 100, 200, 500, 1000]


def _get_product_page_size(value):
    parsed = _parse_positive_int(value)
    if parsed in PRODUCT_PAGE_SIZE_OPTIONS:
        return parsed
    return 50


def _get_latest_local_generation_progress():
    files = []
    for job_dir in _JOB_PROGRESS_DIRS:
        if job_dir.exists():
            files.extend(job_dir.glob('*.json'))
    if not files:
        return None
    latest = max(files, key=lambda path: path.stat().st_mtime)
    try:
        data = json.loads(latest.read_text(encoding='utf-8'))
    except Exception:
        return None
    jobs = data.get('jobs') or []
    if not jobs:
        return None
    counts = {'completed': 0, 'failed': 0, 'pending': 0, 'running': 0, 'stopped': 0}
    for job in jobs:
        status = job.get('status') or 'pending'
        if status in {'processing', 'running'}:
            status = 'running'
        if status not in counts:
            status = 'pending'
        counts[status] += 1
    total = len(jobs)
    done = counts['completed'] + counts['failed']
    raw_active = str(latest.resolve()) in _ACTIVE_LOCAL_JOB_FILES
    file_active = counts['pending'] > 0 or counts['running'] > 0
    stop_requested = bool(data.get('stop_requested'))
    active = (raw_active or file_active) and not stop_requested
    can_resume = counts['pending'] > 0 or counts['running'] > 0 or counts['stopped'] > 0 or counts['failed'] > 0
    return {
        **counts,
        'total': total,
        'done': done,
        'percent': int(done * 100 / total) if total else 0,
        'active': active,
        'can_resume': can_resume and not active,
        'stop_requested': stop_requested,
        'job_type': data.get('job_type') or _infer_job_type_from_path(latest),
        'filename': latest.name,
        'updated_at': latest.stat().st_mtime,
    }


def _find_latest_local_generation_job_file():
    files = []
    for job_dir in _JOB_PROGRESS_DIRS:
        if job_dir.exists():
            files.extend(job_dir.glob('*.json'))
    if not files:
        return None
    return max(files, key=lambda path: path.stat().st_mtime)


def _local_generation_job_is_active(path):
    try:
        data = _read_generation_job_file(path)
    except Exception:
        return False
    if data.get('stop_requested'):
        return False
    for job in data.get('jobs') or []:
        status = job.get('status') or 'pending'
        if status in {'pending', 'processing', 'running'}:
            return True
    return False


def _infer_job_type_from_path(path):
    if 'pod_jobs' in path.parts or path.name.startswith('pod_'):
        return 'pod'
    return 'generation'


def _read_generation_job_file(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _write_generation_job_file(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _set_local_generation_stop_requested(path, requested=True):
    data = _read_generation_job_file(path)
    data['stop_requested'] = requested
    if requested:
        for job in data.get('jobs') or []:
            if (job.get('status') or 'pending') in {'pending', 'running', 'processing'}:
                job['status'] = 'stopped'
    _write_generation_job_file(path, data)


def _local_generation_stop_requested(path):
    if not path:
        return False
    try:
        return bool(_read_generation_job_file(Path(path)).get('stop_requested'))
    except Exception:
        return False


def _unfinished_generation_jobs(data):
    return [
        job for job in data.get('jobs') or []
        if (job.get('status') or 'pending') != 'completed'
    ]


def _find_background_task_for_job_file(job_file):
    resolved = str(Path(job_file).resolve())
    raw = str(job_file)
    for value in (resolved, raw):
        task = BackgroundTask.objects.filter(metadata__job_file=value).order_by('-id').first()
        if task:
            return task
    return None


def _reopen_background_task_for_local_resume(job_file, data, jobs, user):
    task = _find_background_task_for_job_file(job_file)
    job_type = data.get('job_type') or _infer_job_type_from_path(Path(job_file))
    all_jobs = data.get('jobs') or jobs
    completed_count = sum(
        1 for job in all_jobs
        if (job.get('status') or 'pending') == 'completed'
    )
    if not task:
        task_type = (
            BackgroundTask.TYPE_POD_GENERATION
            if job_type == 'pod'
            else BackgroundTask.TYPE_PRODUCT_GENERATION
        )
        title_prefix = 'POD' if job_type == 'pod' else 'Direct'
        task = BackgroundTask.objects.create(
            task_type=task_type,
            title=f'继续{title_prefix}生成 {len(jobs)} 个产品',
            total=len(jobs),
            created_by=user if getattr(user, 'is_authenticated', False) else None,
            metadata={'job_file': str(job_file), 'mode': job_type},
        )
        return task

    task.status = BackgroundTask.STATUS_PENDING
    task.total = max(len(all_jobs), len(jobs), task.total)
    task.completed = min(completed_count, task.total)
    task.failed_count = 0
    task.current_step = f'等待继续 {len(jobs)} 个任务'
    task.celery_task_id = ''
    task.error_message = ''
    task.result_url = ''
    task.completed_at = None
    task.save(update_fields=[
        'status', 'total', 'completed', 'failed_count', 'current_step',
        'celery_task_id', 'error_message', 'result_url', 'completed_at', 'updated_at',
    ])
    return task

staff_required = user_passes_test(lambda u: u.is_staff, login_url='/admin/login/')
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
SPREADSHEET_IMAGE_REPLACE_INPUT_DIR = PROJECT_ROOT / 'src' / 'reports' / 'spreadsheet_image_replace' / 'inputs'
_JOB_PROGRESS_DIRS = [
    PROJECT_ROOT / 'src' / 'reports' / 'pod_jobs',
    PROJECT_ROOT / 'src' / 'reports' / 'generation_jobs',
]
CATEGORY_MD_DIR = Path(__file__).resolve().parent.parent / 'categories' / 'prompts'
TEMPLATE_DIR = PROJECT_ROOT / 'data' / 'prompts' / 'base'


def _save_spreadsheet_replace_upload(uploaded_file):
    SPREADSHEET_IMAGE_REPLACE_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    original_name = Path(uploaded_file.name or 'input.xlsx').name
    safe_name = get_valid_filename(original_name) or 'input.xlsx'
    filename = f"{timezone.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}_{safe_name}"
    path = SPREADSHEET_IMAGE_REPLACE_INPUT_DIR / filename
    with path.open('wb') as output:
        for chunk in uploaded_file.chunks():
            output.write(chunk)
    return path


def _recent_spreadsheet_replace_tasks(user):
    tasks = BackgroundTask.objects.select_related('created_by').filter(
        task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
    )
    if not getattr(user, 'is_staff', False):
        tasks = tasks.filter(created_by=user)
    return tasks.order_by('-created_at', '-id')[:20]

# ============================================================
# V6 Architecture — 固定 Prompt 组件
# ============================================================
SYSTEM_PROMPT = (
    'You are generating ecommerce apparel product photography.\n'
    'The garment is always the primary subject.\n'
    'The garment must occupy most of the image.\n'
    'Graphics must be physically printed on the garment fabric.\n'
    'Graphics must follow fabric folds.\n'
    'Graphics are attached to the garment surface.\n'
    'Never generate standalone artwork.\n'
    'Never generate posters.\n'
    'Never generate illustrations.\n'
    'Never generate floating graphics.\n'
    'Never generate isolated prints.\n'
    'Always generate a real apparel product photo.\n'
    'The final image must look like a Taobao clothing listing photo.'
)

V6_NEGATIVE_PROMPT = (
    'poster, canvas, illustration, standalone artwork, '
    'floating graphic, detached print, sticker, logo only, '
    'wall art, framed picture, art print, '
    'human, person, face, body, fashion model, '
    'anime character, manga, cartoon screenshot, game screenshot, '
    'watermark, text overlay, low quality, blurry, '
    # V7.1: 禁止拼色/口袋/立体印花
    'two-tone shirt, color-block shirt, contrast sleeves, raglan sleeves, '
    'beige body panel, diagonal stripe, large diagonal band, '
    'oversized print, large print, full shirt print, all-over print, '
    'back print, print touching sleeves, print crossing side seams, '
    'print reaching collar, print reaching hem, '
    'chest pocket, shirt pocket, real pocket, sewn pocket, '
    'embroidered patch, embroidery, raised embroidery, '
    '3d print, raised print, thick applique, applique, '
    'fabric patch, sewn-on badge, puffy print, rubber patch'
)

BACKGROUNDS = [
    'office chair background', 'wooden bookshelf background',
    'minimalist interior background', 'coffee shop background',
    'light gray clean background', 'cream white wall background',
    'modern room background', 'wood furniture background',
]

# ============================================================
# Settings
# ============================================================

@staff_required
def settings_page(request):
    from apps.generation.comfyui import ComfyUIProvider
    provider = ComfyUIProvider()
    models = provider.get_available_checkpoints()
    current_model = provider.model
    config_path = PROJECT_ROOT / 'data' / 'config.json'

    if request.method == 'POST':
        selected_model = request.POST.get('model', current_model)
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, 'w') as f:
            json.dump({'comfyui_model': selected_model}, f)
        messages.success(request, f'已切换模型: {selected_model}')
        return redirect('settings_page')

    return render(request, 'dashboard/settings.html', {'models': models, 'current_model': current_model})

# ============================================================
# Dashboard
# ============================================================
@staff_required
def index(request):
    visible = _get_visible_products(request.user)
    ctx = {
        'category_count': PrintCategory.objects.filter(is_active=True).count(),
        'template_count': TShirtTemplate.objects.filter(is_active=True).count(),
        'product_count': visible.count(),
        'completed_count': visible.filter(status='completed').count(),
        'recent_products': visible.prefetch_related('skus').select_related('category', 'country', 'prompt_preset').order_by('-created_at')[:8],
        'countries': Country.objects.all(),
    }
    return render(request, 'dashboard/index.html', ctx)

# ============================================================
# Country & Store (unchanged from V1)
# ============================================================
@staff_required
def country_list(request):
    return render(request, 'dashboard/country_list.html', {
        'countries': Country.objects.all(),
        'stores': Store.objects.select_related('country', 'owner').all()
    })

@staff_required
def country_save(request):
    if request.method == 'POST':
        cid = request.POST.get('id')
        code = request.POST.get('code', '').strip().upper()
        name = request.POST.get('name', '').strip()
        if code and name:
            if cid: c = get_object_or_404(Country, id=int(cid)); c.code, c.name = code, name; c.save()
            else: Country.objects.create(code=code, name=name)
    return redirect('country_list')

@staff_required
def country_delete(request, cid): Country.objects.filter(id=cid).delete(); return redirect('country_list')

@staff_required
def store_save(request):
    if request.method == 'POST':
        sid = request.POST.get('id')
        country = get_object_or_404(Country, id=int(request.POST['country_id']))
        name = request.POST.get('name', '').strip()
        if name:
            if sid: s = get_object_or_404(Store, id=int(sid)); s.name, s.country, s.owner = name, country, request.user; s.save()
            else: Store.objects.create(name=name, country=country, owner=request.user)
    return redirect('country_list')

@staff_required
def store_delete(request, sid): Store.objects.filter(id=sid).delete(); return redirect('country_list')

# ============================================================
# User Management
# ============================================================
@staff_required
def user_list(request):
    return render(request, 'dashboard/user_list.html', {'users': User.objects.select_related('profile').all()})

@staff_required
def user_save(request):
    if request.method == 'POST':
        uid = request.POST.get('id')
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        role = request.POST.get('role', 'operator')
        if uid:
            u = get_object_or_404(User, id=int(uid)); u.username = username
            if password: u.set_password(password)
            u.profile.role = role; u.profile.save(); u.save()
        elif username and password:
            u = User.objects.create_user(username=username, password=password)
            u.profile.role = role; u.profile.save()
    return redirect('user_list')

@staff_required
def user_delete(request, uid):
    if request.user.id != int(uid): User.objects.filter(id=uid).delete()
    return redirect('user_list')

# ============================================================
# Template Management (V2 upgrade - Doubao analysis + manual input)
# ============================================================
@staff_required
def template_list(request):
    return render(request, 'dashboard/template_list.html', {
        'templates': TShirtTemplate.objects.filter(is_active=True)
            .prefetch_related('tiktok_profile_bindings__profile__country')
            .order_by('-created_at')
    })

@staff_required
def template_upload(request):
    if request.method == 'POST':
        name = request.POST.get('name', '')
        color = request.POST.get('color', 'white')
        image = request.FILES.get('image')
        fabric = request.POST.get('fabric', '')
        sizes = request.POST.get('sizes', 'XS,S,M,L,XL,XXL,3XL,4XL')
        is_pod = request.POST.get('is_pod_template') == 'on'
        if image and name:
            tpl = TShirtTemplate.objects.create(
                name=name, color=color, image=image,
                fabric=fabric, sizes=sizes,
                prompt_body=request.POST.get('prompt_body', ''),
                is_pod_template=is_pod,
                template_view='front',
            )
            # Upload to EasyImage
            if easyimage_configured():
                try:
                    data = image.read()
                    image.seek(0)
                    result = upload_image_bytes(data, image.name, image.content_type or 'image/jpeg')
                    tpl.image_url = result.url
                    tpl.image_delete_url = result.delete_url
                    tpl.save(update_fields=['image_url', 'image_delete_url'])
                except Exception as e:
                    print(f'EasyImage upload template failed: {e}')
            if tpl.is_pod_template:
                messages.success(request, 'POD 模板上传成功，请框选胸口印花区域')
                return redirect('template_edit', tid=tpl.id)
            messages.success(request, '模板上传成功')
            return redirect('template_list')
    return render(request, 'dashboard/template_upload.html')

@staff_required
def template_edit(request, tid):
    t = get_object_or_404(TShirtTemplate, id=tid)
    if request.method == 'POST':
        t.name = request.POST.get('name', t.name)
        t.color = request.POST.get('color', t.color)
        t.fabric = request.POST.get('fabric', t.fabric)
        t.prompt_body = request.POST.get('prompt_body', t.prompt_body)
        t.sizes = request.POST.get('sizes', t.sizes)
        t.is_pod_template = request.POST.get('is_pod_template') == 'on'
        if t.is_pod_template:
            t.print_area_x = request.POST.get('print_area_x') or None
            t.print_area_y = request.POST.get('print_area_y') or None
            t.print_area_width = request.POST.get('print_area_width') or None
            t.print_area_height = request.POST.get('print_area_height') or None
        if request.FILES.get('image'):
            t.image = request.FILES['image']
            # 替换图片后清空 print_area，需重新框选
            t.print_area_x = None
            t.print_area_y = None
            t.print_area_width = None
            t.print_area_height = None
            if t.is_pod_template:
                messages.warning(request, '图片已更换，请重新框选胸口印花区域')
        t.is_active = request.POST.get('is_active') == 'on'
        # TikTok listing profile (legacy, kept for backward compat)
        pid = request.POST.get('tiktok_listing_profile')
        if pid:
            try:
                t.tiktok_listing_profile = TikTokListingProfile.objects.get(id=int(pid))
            except (ValueError, TikTokListingProfile.DoesNotExist):
                t.tiktok_listing_profile = None
        else:
            t.tiktok_listing_profile = None
        t.save()
        # TikTok country-profile bindings
        from apps.templates_app.models import TShirtTemplateTikTokProfile as Binding
        from apps.core.models import Country
        for country in Country.objects.all():
            binding_key = f'tiktok_binding_{country.id}'
            profile_id = request.POST.get(binding_key, '')
            if profile_id and profile_id.isdigit():
                profile = TikTokListingProfile.objects.filter(id=int(profile_id)).first()
                if profile:
                    Binding.objects.update_or_create(
                        template=t, country=country,
                        defaults={'profile': profile},
                    )
                else:
                    Binding.objects.filter(template=t, country=country).delete()
            else:
                Binding.objects.filter(template=t, country=country).delete()
        # Upload replaced image to EasyImage
        if request.FILES.get('image') and easyimage_configured():
            try:
                img = request.FILES['image']
                data = img.read()
                img.seek(0)
                result = upload_image_bytes(data, img.name, img.content_type or 'image/jpeg')
                t.image_url = result.url
                t.image_delete_url = result.delete_url
                t.save(update_fields=['image_url', 'image_delete_url'])
            except Exception as e:
                print(f'EasyImage upload template edit failed: {e}')
        return redirect('template_list')
    profiles = TikTokListingProfile.objects.filter(is_active=True).order_by('name')
    from apps.templates_app.models import TShirtTemplateTikTokProfile as Binding
    from apps.core.models import Country
    bindings = {b.country_id: b for b in Binding.objects.filter(template=t).select_related('profile')}
    countries = Country.objects.all().order_by('code')
    profile_by_country = {}
    for country in countries:
        profile_by_country[country.id] = TikTokListingProfile.objects.filter(
            is_active=True,
        ).filter(
            Q(country=country) | Q(country__isnull=True)
        ).order_by('name')
    return render(request, 'dashboard/template_edit.html', {
        'template': t, 'listing_profiles': profiles,
        'bindings': bindings, 'countries': countries,
        'profile_by_country': profile_by_country,
    })

@staff_required
def template_delete(request, tid):
    t = get_object_or_404(TShirtTemplate, id=tid); t.is_active = False; t.save()
    return redirect('template_list')

# ============================================================
# V5.2 Whitelist JSON Sanitizer — 白名单机制，杜绝污染
# ============================================================
_TEMPLATE_ALLOWED_KEYS = {
    'product_category', 'primary_color', 'fit',
    'neckline', 'sleeve_type', 'print_area',
}
_STYLE_ALLOWED_KEYS = {
    'background_type', 'background_elements',
    'lighting_type', 'color_palette',
}


def _sanitize_json_whitelist(data, allowed_keys):
    """V5.2: 白名单 — 只保留允许的 key，其余全部丢弃"""
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in allowed_keys}


def _style_json_to_text(data: dict) -> str:
    """V5.2: 将白名单 style JSON 转为纯文本（仅环境，无人物/服装）"""
    parts = []
    bg_type = data.get('background_type', '')
    if bg_type:
        parts.append(f'{bg_type} background')
    bg_elements = data.get('background_elements', [])
    if isinstance(bg_elements, list):
        for el in bg_elements:
            parts.append(str(el).replace('_', ' '))
    elif isinstance(bg_elements, str):
        parts.append(bg_elements.replace('_', ' '))
    lighting = data.get('lighting_type', '')
    if lighting:
        parts.append(f'{lighting} lighting')
    palette = data.get('color_palette', [])
    if isinstance(palette, list) and palette:
        parts.append('environment colors: ' + ', '.join(str(c).replace('_', ' ') for c in palette))
    elif isinstance(palette, str) and palette:
        parts.append(f'environment colors: {palette}')
    return ', '.join(parts) if parts else ''


def _sanitize_style_context(text):
    """V5.2: 保留兼容旧文本字段的清理逻辑"""
    if not text:
        return ''
    # 如果是 JSON，用白名单解析
    import json as _json
    try:
        data = _json.loads(text) if isinstance(text, str) else text
        if isinstance(data, dict):
            clean = _sanitize_json_whitelist(data, _STYLE_ALLOWED_KEYS)
            return _style_json_to_text(clean) or text
    except (_json.JSONDecodeError, TypeError):
        pass
    return text


def _sanitize_product_identity(text):
    """V5.2: 解析 JSON product_identity → 白名单 → 文本 + lock 字段"""
    if not text:
        return ''
    import json as _json
    try:
        data = _json.loads(text) if isinstance(text, str) else text
        if isinstance(data, dict):
            clean = _sanitize_json_whitelist(data, _TEMPLATE_ALLOWED_KEYS)
            lines = []
            if clean.get('primary_color') and clean.get('product_category'):
                cat = clean['product_category'].replace('tshirt', 't-shirt')
                lines.append(f'{clean["primary_color"]} {cat}')
            if clean.get('fit'):
                lines.append(f'{clean["fit"]} fit')
            if clean.get('neckline'):
                lines.append(f'{clean["neckline"].replace("_", " ")}')
            if clean.get('sleeve_type'):
                lines.append(f'{clean["sleeve_type"].replace("_", " ")}')
            lines.append('heavyweight cotton')
            lines.append('realistic cotton texture')
            lines.append('natural fabric folds')
            if clean.get('print_area'):
                lines.append(f'{clean["print_area"].replace("_", " ")} graphic print')
            lock_lines = [
                'lock_color: true', 'lock_fit: true',
                'lock_product_category: true', 'lock_print_placement: true',
            ]
            return ',\n'.join(lines + lock_lines)
    except (_json.JSONDecodeError, TypeError):
        pass
    # Fallback for old text format: 清理双逗号，避免重复 lock 字段
    text = text.replace(',,', ',').replace(',\n,', ',')
    if 'lock_color' not in text.lower():
        text = text.rstrip(',\n ') + ',\nlock_color: true,\nlock_fit: true,\nlock_product_category: true,\nlock_print_placement: true'
    return text


def _detect_human_in_style(text):
    """V5.2: 检测 style JSON 或文本是否含人物"""
    if not text:
        return False
    text_lower = text.lower()
    return any(kw in text_lower for kw in [
        'human', 'person', 'people', 'man', 'woman', 'model',
        'portrait', 'face', 'body', 'hand', 'legs', 'arms',
        'fashion', 'editorial', 'lifestyle',
    ])


def _analyze_template(image_data: bytes) -> str:
    """V5.2 Stage 1: 模板识别器 → JSON → 白名单 sanitize → 文本"""
    import base64, requests, json as json_mod
    img_b64 = base64.b64encode(image_data).decode()
    resp = requests.post(
        f'{settings.DEEPSEEK_BASE_URL}/chat/completions',
        headers={'Authorization': f'Bearer {settings.DEEPSEEK_API_KEY}', 'Content-Type': 'application/json'},
        json={'model': 'doubao-seed-2.0-lite', 'messages': [{'role': 'user', 'content': [
            {'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{img_b64}'}},
            {'type': 'text', 'text': (
                '你是服装模板识别器。\n'
                '请识别模板的:\n'
                '  - product_category\n'
                '  - primary_color\n'
                '  - fit\n'
                '  - neckline\n'
                '  - sleeve_type\n'
                '  - print_area\n\n'
                '禁止输出:\n'
                '  background, lighting, scene, model, person, style, photography\n\n'
                '输出 ONLY valid JSON, no other text:\n'
                '{\n'
                '  "product_category": "tshirt",\n'
                '  "primary_color": "black",\n'
                '  "fit": "oversized",\n'
                '  "neckline": "crew_neck",\n'
                '  "sleeve_type": "short_sleeve",\n'
                '  "print_area": "center_chest"\n'
                '}\n\n'
                'Values:\n'
                '- product_category: tshirt, polo, hoodie, sweatshirt, tank_top\n'
                '- primary_color: black, white, gray, navy, beige, brown, green, olive, red, pink, purple, yellow, orange, sky_blue\n'
                '- fit: oversized, regular, boxy, relaxed, slim\n'
                '- neckline: crew_neck, v_neck, mock_neck, polo_collar, hooded\n'
                '- sleeve_type: short_sleeve, long_sleeve, sleeveless\n'
                '- print_area: center_chest, left_chest, full_front, back, full_back, sleeve'
            )}
        ]}], 'max_tokens': 150}, timeout=60)
    resp.raise_for_status()
    text = resp.json()['choices'][0]['message']['content'].strip()
    if text.startswith('```'): text = text.split('\n', 1)[1].rsplit('```', 1)[0]
    try:
        data = json_mod.loads(text)
        # V5.2 whitelist sanitize
        data = _sanitize_json_whitelist(data, _TEMPLATE_ALLOWED_KEYS)
        return _sanitize_product_identity(json_mod.dumps(data))
    except (json_mod.JSONDecodeError, KeyError):
        if 'PRODUCT_IDENTITY:' in text:
            text = text.split('PRODUCT_IDENTITY:', 1)[1].strip()
        return _sanitize_product_identity(text)

# ============================================================
# Category Management (NEW)
# ============================================================
@staff_required
def category_list(request):
    return render(request, 'dashboard/category_list.html', {
        'categories': PrintCategory.objects.all().order_by('name')
    })

@staff_required
def category_upload(request):
    """上传图集 → 后台去重 → 豆包分析 → 创建/更新分类"""
    if request.method == 'POST':
        files = request.FILES.getlist('images')
        excel_file = request.FILES.get('excel_file')

        if not files and not excel_file:
            messages.error(request, '请上传图片或 Excel 文件')
            return redirect('category_upload')

        # 保存文件数据到内存（因为后台线程不能访问 request.FILES）
        files_data = []
        for f in files:
            if f.size > 0:
                files_data.append({'name': f.name, 'data': f.read()})
        excel_data = excel_file.read() if (excel_file and excel_file.size > 0) else None

        # 创建任务
        from apps.categories.models import ImportTask
        task = ImportTask.objects.create(status='pending', progress='准备分析...')
        task.progress = '任务已创建，等待执行...'
        task.save()

        # 后台执行
        threading.Thread(target=_run_category_import, args=(task.id, files_data, excel_data, request.user.username),
                         daemon=True).start()

        return redirect('category_task_status', task_id=task.id)

    return render(request, 'dashboard/category_upload.html', {})


def _run_category_import(task_id, files_data, excel_data, username):
    """后台执行分类导入"""
    from apps.categories.models import ImportTask
    task = ImportTask.objects.get(id=task_id)
    task.status = 'processing'
    task.progress = 'Step 1/4: 收集图片...'
    task.save()

    try:
        # Step 1: 构建文件对象列表用于去重
        from django.core.files.uploadedfile import SimpleUploadedFile
        uploaded_files = []
        for fd in files_data:
            uploaded_files.append(SimpleUploadedFile(fd['name'], fd['data']))

        # Step 2: 去重
        from apps.categories.batch_import import batch_collect_images
        task.progress = 'Step 2/4: 查重过滤中...'
        task.save()
        results, unique_images = batch_collect_images(
            files=uploaded_files if uploaded_files else None,
            excel_file=excel_data,
        )

        ok_count = sum(1 for r in results if r.status == 'ok')
        dup_count = sum(1 for r in results if r.status == 'duplicate')
        err_count = sum(1 for r in results if r.status == 'error')

        task.result = {'collected': ok_count, 'duplicates': dup_count, 'errors': err_count,
                       'created': 0, 'updated': 0}
        task.progress = f'Step 3/4: 收集 {ok_count} 张，去重 {dup_count} 张，豆包分析中...'
        task.save()

        if unique_images:
            # Step 3: 豆包分析分类
            categories = _analyze_image_collection(unique_images)
            task.progress = 'Step 3/4: 豆包已识别分类，创建中...'
            task.save()

            created_count, updated_count, human_count = 0, 0, 0
            for cat_data in categories:
                slug = cat_data['name'].lower().replace(' ', '-').replace('/', '-')
                # V5.2: style_json (whitelist) → text; 兼容旧 style_context
                raw_print = cat_data.get('print_prompt', '')
                style_json = cat_data.get('style_json', {})
                if style_json and isinstance(style_json, dict):
                    clean_json = _sanitize_json_whitelist(style_json, _STYLE_ALLOWED_KEYS)
                    clean_style = _style_json_to_text(clean_json)
                    has_human = False  # whitelist 保证不会有
                else:
                    raw_style = cat_data.get('style_context', '')
                    clean_style = _sanitize_style_context(raw_style)
                    has_human = _detect_human_in_style(raw_style)

                if has_human:
                    human_count += 1

                existing = PrintCategory.objects.filter(
                    Q(name__iexact=cat_data['name']) | Q(slug=slug)
                ).first()
                if existing:
                    existing.keywords = ', '.join(set(existing.keywords.split(', ') + cat_data['keywords']))
                    existing.print_prompt = raw_print
                    existing.style_context = clean_style
                    existing.extra_prompt = cat_data.get('extra_prompt', '')
                    existing.save()
                    _update_category_md(existing)
                    updated_count += 1
                else:
                    PrintCategory.objects.create(
                        name=cat_data['name'], slug=slug,
                        keywords=', '.join(cat_data['keywords']),
                        print_prompt=raw_print,
                        style_context=clean_style,
                        extra_prompt=cat_data.get('extra_prompt', ''),
                    )
                    # .md file
                    cat = PrintCategory.objects.get(slug=slug)
                    _create_category_md(cat)
                    created_count += 1

            task.result = {'collected': ok_count, 'duplicates': dup_count, 'errors': err_count,
                           'created': created_count, 'updated': updated_count,
                           'human_detected': human_count}
            task.progress = f'Step 4/4: 完成！{created_count} 新分类 + {updated_count} 更新（{human_count} 个检测到人物已过滤）'
        else:
            task.progress = f'完成：无新图片（去重 {dup_count} 张）'

        task.status = 'done'
        task.save()

    except Exception as e:
        import traceback
        task.status = 'error'
        task.error_message = f'{type(e).__name__}: {e}\n{traceback.format_exc()}'
        task.progress = '执行失败'
        task.save()


@staff_required
def category_task_status(request, task_id):
    """查看导入任务进度"""
    from apps.categories.models import ImportTask
    task = get_object_or_404(ImportTask, id=task_id)
    return render(request, 'dashboard/category_task_status.html', {'task': task})

@staff_required
def category_edit(request, cid):
    cat = get_object_or_404(PrintCategory, id=cid)
    if request.method == 'POST':
        cat.name = request.POST.get('name', cat.name)
        cat.keywords = request.POST.get('keywords', cat.keywords)
        cat.print_prompt = request.POST.get('print_prompt', cat.print_prompt)
        cat.extra_prompt = request.POST.get('extra_prompt', cat.extra_prompt)
        cat.negative_prompt = request.POST.get('negative_prompt', cat.negative_prompt)
        cat.is_active = request.POST.get('is_active') == 'on'
        cat.save()
        _update_category_md(cat)
        messages.success(request, '分类已更新')
        return redirect('category_list')
    # Read .md content for preview
    md_content = ''
    if cat.prompt_file:
        md_path = PROJECT_ROOT / cat.prompt_file
        if md_path.exists():
            md_content = md_path.read_text(encoding='utf-8')
    return render(request, 'dashboard/category_edit.html', {'category': cat, 'md_content': md_content})

@staff_required
def category_delete(request, cid):
    cat = get_object_or_404(PrintCategory, id=cid)
    cat.is_active = False; cat.save()
    return redirect('category_list')

@staff_required
def category_batch_delete(request):
    ids = request.GET.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    if ids:
        PrintCategory.objects.filter(id__in=ids).update(is_active=False)
        messages.success(request, f'已停用 {len(ids)} 个分类')
    return redirect('category_list')

@staff_required
def category_hard_delete(request, cid):
    """彻底删除分类（含 .md 文件），有关联产品时阻止"""
    cat = get_object_or_404(PrintCategory, id=cid)
    product_count = cat.products.count()
    if product_count > 0:
        messages.error(request, f'「{cat.name}」下有 {product_count} 个产品，请先删除产品再删除分类')
        return redirect('category_list')
    _remove_category_md(cat)
    cat.delete()
    messages.success(request, f'已彻底删除「{cat.name}」')
    return redirect('category_list')

@staff_required
def category_batch_hard_delete(request):
    """批量彻底删除分类"""
    ids = request.GET.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    if not ids:
        return redirect('category_list')
    categories = PrintCategory.objects.filter(id__in=ids)
    blocked, deleted = [], []
    for cat in categories:
        if cat.products.count() > 0:
            blocked.append(cat.name)
        else:
            _remove_category_md(cat)
            cat.delete()
            deleted.append(cat.name)
    if deleted:
        messages.success(request, f'已彻底删除 {len(deleted)} 个分类')
    if blocked:
        messages.error(request, f'以下分类有关联产品，无法删除：{", ".join(blocked)}')
    return redirect('category_list')

def _remove_category_md(category):
    """删除分类对应的 .md 文件"""
    if category.prompt_file:
        md_path = PROJECT_ROOT / category.prompt_file
        if md_path.exists():
            md_path.unlink()

@staff_required
def category_batch_regenerate(request):
    """批量重新生成分类的 .md 文件和 negative_prompt"""
    ids = request.GET.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    if ids:
        categories = PrintCategory.objects.filter(id__in=ids)
        count = 0
        for cat in categories:
            _create_category_md(cat)
            count += 1
        messages.success(request, f'已重新生成 {count} 个分类的 Prompt 文件')
    return redirect('category_list')

# ============================================================
# Prompt Preset Management — 直接上传 .md 提示词
# ============================================================
_PROMPT_MD_DIR = PROJECT_ROOT / 'data' / 'prompts'
_PRINT_PROMPT_MD_DIR = PROJECT_ROOT / 'data' / 'print_prompts'


def _parse_md_prompt(content: str) -> tuple:
    """V7: 解析 .md 文件 → (positive_prompt, negative_prompt)"""
    positive = content
    negative = ''

    # V7 分割: NEGATIVE 段
    neg_markers = ['## NEGATIVE', '## Negative', '## 负面 Prompt', '## 负面提示词']
    for marker in neg_markers:
        if marker in content:
            parts = content.split(marker, 1)
            positive = parts[0].strip()
            if len(parts) > 1:
                negative = parts[1].strip()
            break

    # Fallback: 旧的 --- 分割
    if not negative and '---' in content:
        parts = content.split('---', 1)
        positive = parts[0].strip()
        if len(parts) > 1:
            negative = parts[1].strip()

    # 清理 markdown 标题（保留内容，去掉 ## 行头）
    positive = _strip_md_headers(positive)
    negative = _strip_md_headers(negative)

    return positive, negative


def _strip_md_headers(text: str) -> str:
    """去掉 ## 标题行，仅保留正文内容（发送给 SDXL 时调用）"""
    if not text:
        return ''
    lines = []
    for line in text.split('\n'):
        stripped = line.strip()
        # 跳过纯标题行（以 # 开头）
        if stripped.startswith('#'):
            continue
        # 跳过空行和分隔线
        if not stripped or stripped == '---':
            continue
        lines.append(stripped)
    return '\n'.join(lines).strip()


def _normalize_preset_prompt(text: str) -> str:
    """V7: 替换 .md 中遗留的占位符为稳定的默认服装描述，防止占位符原样进入 ComfyUI"""
    if not text:
        return text
    text = text.replace(
        '{{template_prompt}}',
        'white cotton t-shirt, crew neck, short sleeve, regular fit, '
        'realistic fabric texture, natural folds, large printable area'
    )
    text = text.replace('{{fabric}}', 'cotton fabric')
    text = text.replace('{{background}}',
        'wooden hanger, closet background, warm indoor lighting')
    return text


def _detect_shirt_color(filename: str, dir_path: str = '') -> str:
    """V7: 从文件名/目录名识别 T 恤颜色"""
    combined = (dir_path + '/' + filename).lower()
    if 'black' in combined:
        return 'black'
    if 'white' in combined:
        return 'white'
    return 'other'


def _apply_shirt_color_lock(prompt: str, shirt_color: str) -> str:
    """V7: 根据 preset.shirt_color 在 prompt 前强制锁定服装颜色"""
    if shirt_color == 'black':
        lock = 'The garment color is locked: black cotton t-shirt.'
    elif shirt_color == 'white':
        lock = 'The garment color is locked: white cotton t-shirt.'
    else:
        return prompt
    return lock + '\n' + prompt


def _apply_print_placement_lock(prompt: str, shirt_color: str) -> str:
    """V7.1: 纯色锁定 + 印花限制在胸口安全区域"""
    if shirt_color == 'black':
        color_lock = (
            'The garment is a solid black cotton t-shirt from collar to hem. '
            'Sleeves, shoulders, side panels, collar, and body are all the same black fabric. '
            'No beige body panel. No color-block garment construction. No two-tone shirt.'
        )
    elif shirt_color == 'white':
        color_lock = (
            'The garment is a solid white cotton t-shirt from collar to hem. '
            'Sleeves, shoulders, side panels, collar, and body are all the same white fabric. '
            'No color-block garment construction. No two-tone shirt.'
        )
    else:
        color_lock = (
            'The garment is a solid color cotton t-shirt from collar to hem. '
            'No color-block garment construction. No two-tone shirt.'
        )

    placement_lock = (
        'The graphic print is chest-only. '
        'The print stays inside the front torso safe area. '
        'The print is no wider than 30 percent of the front body width. '
        'The print is no taller than 25 percent of the front body height. '
        'The print must stay far away from sleeves, shoulder seams, collar, side seams, and hem. '
        'Centered front view.'
    )
    return color_lock + '\n' + placement_lock + '\n' + prompt


def _apply_flat_print_lock(prompt: str) -> str:
    """V7.1: 强制平面油墨印花，禁止口袋/刺绣/贴布/3D"""
    flat_lock = (
        'The graphic is a flat ink print directly on the cotton fabric. '
        'No pocket. No chest pocket. No sewn pocket. '
        'No embroidery. No embroidered patch. No applique. '
        'No raised print. No 3D print. No thick rubber patch. '
        'The print has no physical thickness.'
    )
    return flat_lock + '\n' + prompt


def _normalize_risky_keywords(text: str) -> tuple:
    """V7.1: 标准化高风险词为安全表达，返回 (normalized_text, warnings)"""
    warnings = []
    replacements = [
        ('back print', 'chest print'),
        ('center back', 'center chest'),
        ('upper back', 'upper chest'),
        ('full back', 'center chest'),
        ('large graphic print', 'small to medium graphic print'),
        ('large graphic', 'small to medium graphic'),
        ('oversized print', 'small chest print'),
        ('all-over print', 'chest print'),
        ('full shirt print', 'chest print'),
        ('embroidered patch', 'flat ink print'),
        ('embroidery', 'flat ink print'),
        ('stitched patch', 'flat ink print'),
        ('applique', 'flat ink print'),
        ('3d print', 'flat ink print'),
        ('raised print', 'flat ink print'),
        ('rubber patch', 'flat ink print'),
        ('puffy print', 'flat ink print'),
        ('sewn-on badge', 'flat printed emblem'),
        ('patch-like', 'flat graphic'),
        ('diagonal crossing stroke', 'curved abstract stroke'),
        ('large diagonal band', 'small curved accent'),
        ('screen-print texture', 'flat ink texture'),
        ('sewn badge', 'flat printed emblem'),
    ]
    result = text
    for old, new in replacements:
        if old in result.lower():
            result = result.replace(old, new)
            if old not in warnings:
                warnings.append(old)
    return result, warnings


@staff_required
def preset_list(request):
    color = request.GET.get('color', '')
    ptype = request.GET.get('type', 'product')  # product / print / all
    sync_requested = request.GET.get('sync') == '1'

    # V7: 首次加载或手动触发时从磁盘同步
    from apps.categories.prompt_sync import sync_prompt_presets_from_disk, sync_print_presets_from_disk

    should_sync_product = sync_requested or not PromptPreset.objects.exists()
    should_sync_print = sync_requested or not PrintDesignPreset.objects.exists()

    if should_sync_product and ptype in ('product', 'all'):
        r = sync_prompt_presets_from_disk()
        if sync_requested:
            messages.success(request,
                f'已同步产品图提示词：新增 {r["created"]} / 更新 {r["updated"]} / 清理 {r["deactivated"]}')
    if should_sync_print and ptype in ('print', 'all'):
        r = sync_print_presets_from_disk()
        if sync_requested:
            messages.success(request,
                f'已同步印花提示词：新增 {r["created"]} / 更新 {r["updated"]} / 清理 {r["deactivated"]}')

    # Build unified preset list
    items = []
    if ptype in ('product', 'all'):
        product_presets = PromptPreset.objects.all()
        if color in ('white', 'black', 'other'):
            product_presets = product_presets.filter(shirt_color=color)
        for p in product_presets.order_by('-created_at'):
            items.append({
                'id': p.id, 'name': p.name, 'slug': p.slug,
                'content': p.content, 'shirt_color': p.shirt_color,
                'is_active': p.is_active, 'created_at': p.created_at,
                'preset_type': 'product',
                'negative_prompt': p.negative_prompt,
            })

    if ptype in ('print', 'all'):
        print_presets = PrintDesignPreset.objects.all()
        if color in ('white', 'black', 'other'):
            print_presets = print_presets.filter(shirt_color=color)
        for p in print_presets.order_by('-created_at'):
            items.append({
                'id': p.id, 'name': p.name, 'slug': p.slug,
                'content': p.content, 'shirt_color': p.shirt_color,
                'is_active': p.is_active, 'created_at': p.created_at,
                'preset_type': 'print',
                'negative_prompt': p.negative_prompt,
            })

    items.sort(key=lambda x: x['created_at'], reverse=True)
    return render(request, 'dashboard/preset_list.html', {
        'presets': items, 'selected_color': color, 'selected_type': ptype,
    })


@staff_required
def preset_upload(request):
    if request.method == 'POST':
        md_files = request.FILES.getlist('md_files')
        preset_type = request.POST.get('preset_type', 'product')
        if not md_files:
            messages.error(request, '请选择 .md 文件')
            return redirect('preset_upload')

        created = 0
        for f in md_files:
            if not f.name.endswith('.md'):
                continue
            content = f.read().decode('utf-8', errors='replace')
            if preset_type == 'print':
                from apps.categories.prompt_sync import _normalize_print_prompt_metadata, _parse_front_matter
                meta, prompt_body = _parse_front_matter(content)
                positive, negative = _parse_md_prompt(prompt_body)
                text_mode, compatible_models = _normalize_print_prompt_metadata(meta)
                text_mode = request.POST.get('text_mode') or text_mode
                compatible_models = request.POST.getlist('compatible_models') or compatible_models
            else:
                positive, negative = _parse_md_prompt(content)
                text_mode = 'no_text'
                compatible_models = []
            if preset_type == 'product':
                positive = _normalize_preset_prompt(positive)  # V7: 替换遗留占位符
                positive, _warnings = _normalize_risky_keywords(positive)  # V7.1: 标准化高风险词

            name = f.name.replace('.md', '').replace('-', ' ').replace('_', ' ').strip()
            slug = name.lower().replace(' ', '-').replace('/', '-')
            base_slug = slug
            counter = 1
            shirt_color = _detect_shirt_color(f.name)

            if preset_type == 'print':
                model_class = PrintDesignPreset
                slug_check = lambda s: PrintDesignPreset.objects.filter(slug=s).exists()
                target_dir = _PRINT_PROMPT_MD_DIR
            else:
                model_class = PromptPreset
                slug_check = lambda s: PromptPreset.objects.filter(slug=s).exists()
                target_dir = _PROMPT_MD_DIR

            while slug_check(slug):
                slug = f'{base_slug}-{counter}'
                counter += 1

            target_dir.mkdir(parents=True, exist_ok=True)
            filepath = target_dir / f'{slug}.md'
            filepath.write_text(content, encoding='utf-8')

            create_kwargs = dict(
                name=name, slug=slug,
                content=positive, negative_prompt=negative,
                md_file=str(filepath.relative_to(PROJECT_ROOT)),
                shirt_color=shirt_color,
            )
            if preset_type == 'print':
                create_kwargs.update(
                    text_mode=text_mode,
                    compatible_models=compatible_models,
                )
            model_class.objects.create(**create_kwargs)
            created += 1

        type_label = '印花' if preset_type == 'print' else '产品图'
        messages.success(request, f'已导入 {created} 个{type_label}提示词预设')
        return redirect(f'/presets/?type={preset_type}')

    return render(request, 'dashboard/preset_upload.html', {
        'pod_model_options': _enabled_pod_model_options(),
    })


def _resolve_preset_type(pid, ptype=None):
    """Try to find a preset in both models, return (instance, 'product'|'print') or 404"""
    if ptype == 'print':
        return get_object_or_404(PrintDesignPreset, id=pid), 'print'
    if ptype == 'product':
        return get_object_or_404(PromptPreset, id=pid), 'product'
    # Auto-detect
    try:
        return PromptPreset.objects.get(id=pid), 'product'
    except PromptPreset.DoesNotExist:
        return get_object_or_404(PrintDesignPreset, id=pid), 'print'


@staff_required
def preset_delete(request, pid):
    ptype = request.GET.get('type', '')
    preset, ptype = _resolve_preset_type(pid, ptype)
    related_count = preset.products.count() if hasattr(preset, 'products') else preset.designs.count()
    if related_count > 0:
        messages.error(request, f'「{preset.name}」下有 {related_count} 个关联记录，请先删除产品再删除预设')
        return redirect('preset_list')
    if preset.md_file:
        try:
            fp = Path(str(preset.md_file.path))
            if fp.exists():
                fp.unlink()
        except Exception:
            pass
    preset.delete()
    messages.success(request, f'已删除「{preset.name}」')
    return redirect(f'/presets/?type={ptype}')


@staff_required
def preset_batch_delete(request):
    ids = request.GET.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    ptype = request.GET.get('type', '')
    deleted, blocked = [], []
    for pid in ids:
        try:
            preset = _resolve_preset_type(pid, ptype)[0]
        except Exception:
            continue
        related_count = preset.products.count() if hasattr(preset, 'products') else preset.designs.count()
        if related_count > 0:
            blocked.append(preset.name)
        else:
            if preset.md_file:
                try:
                    fp = Path(str(preset.md_file.path))
                    if fp.exists():
                        fp.unlink()
                except Exception:
                    pass
            preset.delete()
            deleted.append(preset.name)
    if deleted:
        messages.success(request, f'已删除 {len(deleted)} 个预设')
    if blocked:
        messages.error(request, f'以下预设有关联产品无法删除：{", ".join(blocked)}')
    return redirect('preset_list')


@staff_required
def preset_edit(request, pid):
    ptype = request.GET.get('type', '')
    preset, ptype = _resolve_preset_type(pid, ptype)
    if request.method == 'POST':
        preset.name = request.POST.get('name', preset.name)
        content = request.POST.get('content', preset.content)
        if ptype == 'product':
            content = _normalize_preset_prompt(content)
            content, _warnings = _normalize_risky_keywords(content)
        preset.content = content
        preset.negative_prompt = request.POST.get('negative_prompt', preset.negative_prompt)
        if ptype == 'print':
            text_mode = request.POST.get('text_mode', preset.text_mode)
            if text_mode in {'no_text', 'text', 'mixed'}:
                preset.text_mode = text_mode
            preset.compatible_models = request.POST.getlist('compatible_models')
        preset.is_active = request.POST.get('is_active') == 'on'
        preset.save()
        messages.success(request, '已更新')
        return redirect(f'/presets/?type={ptype}')
    return render(request, 'dashboard/preset_edit.html', {
        'preset': preset,
        'preset_type': ptype,
        'pod_model_options': _enabled_pod_model_options(),
    })


def _analyze_image_collection(files) -> list:
    """豆包分析图集（接受 bytes 列表或 Django UploadedFile 列表），返回分类列表"""
    import base64, requests, json as json_mod
    # 最多采样 5 张图避免超时和 token 超限
    images_b64 = []
    for f in files[:5]:
        if isinstance(f, bytes):
            images_b64.append(base64.b64encode(f).decode())
        else:
            f.seek(0)
            images_b64.append(base64.b64encode(f.read()).decode())

    content = []
    for img in images_b64:
        content.append({'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{img}'}})
    content.append({'type': 'text', 'text': (
        '你是商品图背景分析器。\n'
        '只分析:\n'
        '  - background_type\n'
        '  - background_elements\n'
        '  - lighting_type\n'
        '  - color_palette\n\n'
        '禁止输出:\n'
        '  person, people, model, woman, man, fashion, editorial,\n'
        '  clothing, product, tshirt, hoodie, garment, fabric,\n'
        '  composition, shot type, camera, lens, photography style\n\n'
        'For each distinct print design style, output JSON:\n'
        '[{\n'
        '  "name": "Category Name (Chinese + English)",\n'
        '  "keywords": ["kw1","kw2",...],\n'
        '  "print_prompt": "describe ONLY the PRINT/GRAPHIC design — theme, art style, color palette, technique",\n'
        '  "style_json": {\n'
        '    "background_type": "indoor",\n'
        '    "background_elements": ["green_plant","wood_desk"],\n'
        '    "lighting_type": "soft",\n'
        '    "color_palette": ["beige","green"]\n'
        '  },\n'
        '  "extra_prompt": ""\n'
        '}]\n\n'
        'PRINT_PROMPT RULES:\n'
        '- Describe ONLY the print design: theme, art style, graphic elements, color palette, technique\n'
        '- Forbidden: garment, fabric, clothing color, background, scene, lighting, model, human, tshirt, hoodie\n'
        '- Example: "bold graffiti typography, street art style, black and white high-contrast ink, distressed texture, urban aesthetic"\n\n'
        'STYLE_JSON RULES (V5.2 WHITELIST — ONLY these 4 keys):\n'
        '- background_type: indoor, outdoor, studio, undefined\n'
        '- background_elements: array of objects in scene (max 5 items, use underscores for spaces)\n'
        '- lighting_type: soft, hard, natural, studio, warm, cool\n'
        '- color_palette: 2-5 environmental colors (NOT garment/clothing colors)\n'
        '- NEVER include any other keys in style_json\n'
        '- style_json describes ONLY the environment, NOT the product\n\n'
        'Keywords: mix of Chinese and English for searchability.'
    )})

    resp = requests.post(
        f'{settings.DEEPSEEK_BASE_URL}/chat/completions',
        headers={'Authorization': f'Bearer {settings.DEEPSEEK_API_KEY}', 'Content-Type': 'application/json'},
        json={'model': 'doubao-seed-2.0-lite', 'messages': [{'role': 'user', 'content': content}], 'max_tokens': 3000},
        timeout=180)  # 3 分钟超时
    resp.raise_for_status()
    text = resp.json()['choices'][0]['message']['content'].strip()
    if text.startswith('```'): text = text.split('\n', 1)[1].rsplit('```', 1)[0]
    return json_mod.loads(text)

def _create_category_md(category):
    """创建分类 .md 文件 — V5.2 白名单 JSON + 优先级体系"""
    md = f"""# {category.name}

## 匹配关键词
{category.keywords}

---
## V5.2 Prompt 架构（白名单 JSON Sanitizer）

### Priority 1: PRODUCT_IDENTITY（模板提供，LOCKED）
{{{{template_prompt}}}}
lock_color: true, lock_fit: true, lock_product_category: true, lock_print_placement: true

### Priority 2: PRINT_ARTWORK（印花设计）
{category.print_prompt}

### Priority 3: STYLE_CONTEXT（白名单净化：仅 background_type + background_elements + lighting_type + color_palette）
{category.style_context or '{{{{background}}}}, soft lighting, clean product presentation'}

### TEMPLATE BINDING
- PRODUCT_IDENTITY always wins over STYLE_CONTEXT
- Garment color, fit, neckline, sleeve are LOCKED
- STYLE_CONTEXT describes ONLY environment (no composition, no shot type, no camera)

### V5.2 PRODUCT ONLY MODE
single apparel product photo,
t-shirt mockup,
flat lay or ghost mannequin,
clean ecommerce product presentation,
no humans, no models, no faces, no hands, no bodies

---
## 负面 Prompt
low quality, blurry, anime, cartoon, childish, cute style, plastic fabric,
polyester texture, oversaturated, bad anatomy, deformed clothing,
cropped garment, watermark, logo distortion, low resolution,
human, person, people, man, woman, model, fashion model,
portrait, face, head, arms, hands, legs, body,
editorial, street photography, lifestyle photography,
floating artwork, floating print, standalone artwork, poster, canvas,
framed picture, art print, print on wall, isolated graphic, detached print,
text overlay, border, decorative frame, mockup background,
blank t-shirt, plain t-shirt
"""
    CATEGORY_MD_DIR.mkdir(parents=True, exist_ok=True)
    filepath = CATEGORY_MD_DIR / f'{category.slug}.md'
    filepath.write_text(md, encoding='utf-8')
    category.prompt_file = str(filepath.relative_to(PROJECT_ROOT))
    category.negative_prompt = (
        'low quality, blurry, anime, cartoon, childish, cute style, '
        'plastic fabric, polyester texture, oversaturated, '
        'bad anatomy, deformed clothing, cropped garment, '
        'watermark, logo distortion, low resolution, '
        'human, person, people, man, woman, model, fashion model, '
        'portrait, face, head, arms, hands, legs, body, '
        'editorial, street photography, lifestyle photography, '
        'floating artwork, floating print, standalone artwork, '
        'poster, canvas, framed picture, art print, '
        'print on wall, print on paper, isolated graphic, '
        'detached print, text overlay, border, decorative frame, '
        'mockup background, blank t-shirt, plain t-shirt'
    )
    category.save()

def _update_category_md(category):
    """更新分类 .md 文件"""
    if category.prompt_file:
        _create_category_md(category)

# ============================================================
# Background Task Center
# ============================================================
BACKGROUND_TASK_RECENT_LIMIT = 50


def _background_task_queryset():
    return BackgroundTask.objects.select_related('created_by').order_by('-created_at', '-id')


def _background_task_stats(tasks_qs):
    rows = tasks_qs.order_by().values('status').annotate(count=Count('id'))
    counts = {row['status']: row['count'] for row in rows}
    return {
        'total': sum(counts.values()),
        'active': counts.get(BackgroundTask.STATUS_PENDING, 0) + counts.get(BackgroundTask.STATUS_RUNNING, 0),
        'done': counts.get(BackgroundTask.STATUS_DONE, 0),
        'failed': counts.get(BackgroundTask.STATUS_FAILED, 0),
        'stopped': counts.get(BackgroundTask.STATUS_STOPPED, 0),
    }


@staff_required
@require_GET
def background_task_list(request):
    tasks_qs = _background_task_queryset()
    recent_tasks = sync_celery_failures(tasks_qs[:BACKGROUND_TASK_RECENT_LIMIT])
    tasks = [serialize_background_task(task) for task in recent_tasks]
    return render(request, 'dashboard/background_task_list.html', {
        'tasks': tasks,
        'stats': _background_task_stats(tasks_qs),
    })


@staff_required
@require_GET
def background_task_detail(request, task_id):
    task = get_object_or_404(_background_task_queryset(), id=task_id)
    sync_celery_failures([task])
    return render(request, 'dashboard/background_task_detail.html', {
        'task': serialize_background_task(task),
    })


@staff_required
@require_GET
def background_task_status(request):
    tasks_qs = _background_task_queryset()
    recent_tasks = sync_celery_failures(tasks_qs[:BACKGROUND_TASK_RECENT_LIMIT])
    tasks = [serialize_background_task(task) for task in recent_tasks]
    return JsonResponse({
        'stats': _background_task_stats(tasks_qs),
        'tasks': tasks,
    })


@staff_required
@require_GET
def background_task_detail_status(request, task_id):
    task = get_object_or_404(_background_task_queryset(), id=task_id)
    sync_celery_failures([task])
    return JsonResponse({
        'task': serialize_background_task(task),
    })


@staff_required
def spreadsheet_image_replace(request):
    if request.method == 'POST':
        uploaded_file = request.FILES.get('file')
        if not uploaded_file or Path(uploaded_file.name or '').suffix.lower() != '.xlsx':
            messages.error(request, '请上传 .xlsx 文件')
            return redirect('spreadsheet_image_replace')

        input_path = _save_spreadsheet_replace_upload(uploaded_file)
        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            title=f'表格图片替换：{uploaded_file.name}',
            total=0,
            created_by=request.user,
            metadata={
                'input_path': str(input_path),
                'original_filename': Path(uploaded_file.name).name,
            },
        )

        from apps.dashboard.background_tasks import set_celery_task_id
        from apps.dashboard.tasks import run_spreadsheet_image_replace_task

        result = run_spreadsheet_image_replace_task.delay(task.id)
        set_celery_task_id(task.id, result.id)
        messages.success(request, '表格图片替换任务已创建')
        return redirect('background_task_detail', task_id=task.id)

    tasks = [serialize_background_task(task) for task in _recent_spreadsheet_replace_tasks(request.user)]
    return render(request, 'dashboard/spreadsheet_image_replace.html', {
        'tasks': tasks,
    })


@staff_required
@require_GET
def spreadsheet_image_replace_download(request, task_id):
    task = get_object_or_404(
        BackgroundTask,
        id=task_id,
        task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
    )
    can_filter_accounts = bool(
        getattr(request.user, 'is_superuser', False)
        or getattr(getattr(request.user, 'profile', None), 'role', '') == 'admin'
    )
    if not can_filter_accounts and task.created_by_id != request.user.id:
        raise Http404
    if task.status != BackgroundTask.STATUS_DONE:
        raise Http404

    metadata = task.metadata or {}
    output_path_value = metadata.get('output_path')
    if not output_path_value:
        raise Http404
    output_path = Path(output_path_value)
    if not output_path.is_file():
        raise Http404

    filename = metadata.get('output_filename') or output_path.name
    return FileResponse(
        output_path.open('rb'),
        as_attachment=True,
        filename=filename,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


# ============================================================
# Product Management (V2 - category-driven)
# ============================================================
@staff_required
def product_list(request):
    country_code = request.GET.get('country', '')
    status = request.GET.get('status', '')
    account = request.GET.get('account', 'me')
    export_status = request.GET.get('export_status', 'unexported')

    # User-isolated visibility
    products = _get_product_visible_queryset(request.user, account)
    products = _apply_product_filters(products, country_code, status, export_status)
    products = products.prefetch_related('skus__template').select_related(
        'country', 'category', 'prompt_preset', 'created_by',
        'print_design', 'print_design__preset',
    )
    products = _order_products_for_tiktok_export(products, export_status)
    # Auto-refresh when there are active products (only user's own)
    has_active = products.filter(status__in=['pending', 'processing', 'text_processing']).exists()
    page_size = _get_product_page_size(request.GET.get('page_size'))
    paginator = Paginator(products, page_size)
    page_obj = paginator.get_page(request.GET.get('page'))
    page_products = page_obj.object_list
    blocked_text_pod_model_keys = set(PODModelBlock.objects.filter(
        applies_to='text',
    ).values_list('model_key', flat=True))
    local_generation_progress = _get_latest_local_generation_progress()
    has_active = has_active or bool(local_generation_progress and local_generation_progress.get('active'))

    # Account filter options (staff only)
    can_filter_accounts = request.user.is_staff
    account_users = []
    if can_filter_accounts:
        from django.contrib.auth.models import User
        account_users = list(User.objects.filter(is_active=True).values('id', 'username'))

    return render(request, 'dashboard/product_list.html', {
        'products': page_products, 'countries': Country.objects.all(),
        'statuses': Product.STATUS_CHOICES,
        'selected_country': country_code, 'selected_status': status,
        'selected_account': account,
        'selected_export_status': export_status,
        'selected_page_size': page_size,
        'page_size_options': PRODUCT_PAGE_SIZE_OPTIONS,
        'page_obj': page_obj,
        'paginator': paginator,
        'can_filter_accounts': can_filter_accounts,
        'account_users': account_users,
        'blocked_text_pod_model_keys': blocked_text_pod_model_keys,
        'local_generation_progress': local_generation_progress,
        'has_active_products': has_active,
    })


@staff_required
def product_clear_local_progress(request):
    if request.method != 'POST':
        return redirect('product_list')

    job_file = _find_latest_local_generation_job_file()
    if not job_file:
        messages.info(request, '没有可关闭的本地生成任务进度')
        return redirect('product_list')

    if _local_generation_job_is_active(job_file):
        messages.warning(request, '本地生成任务仍在运行或排队，暂时不能关闭进度')
        return redirect('product_list')

    dismissed_dir = job_file.parent / 'dismissed'
    dismissed_dir.mkdir(parents=True, exist_ok=True)
    target = dismissed_dir / job_file.name
    if target.exists():
        target = dismissed_dir / f'{job_file.stem}_{int(time.time())}{job_file.suffix}'
    job_file.rename(target)
    messages.success(request, '已关闭本地生成任务进度')
    return redirect('product_list')


@staff_required
def product_stop_local_progress(request):
    if request.method != 'POST':
        return redirect('product_list')

    job_file = _find_latest_local_generation_job_file()
    if not job_file:
        messages.info(request, '没有可停止的本地生成任务')
        return redirect('product_list')

    _set_local_generation_stop_requested(job_file, True)
    messages.success(request, '已请求停止本地生成任务，当前正在生成的图片完成后会停止后续任务')
    return redirect('product_list')


@staff_required
def product_resume_local_progress(request):
    if request.method != 'POST':
        return redirect('product_list')

    job_file = _find_latest_local_generation_job_file()
    if not job_file:
        messages.info(request, '没有可继续的本地生成任务')
        return redirect('product_list')

    data = _read_generation_job_file(job_file)
    jobs = _unfinished_generation_jobs(data)
    if not jobs:
        messages.info(request, '没有未完成的本地生成任务')
        return redirect('product_list')

    data['stop_requested'] = False
    for job in jobs:
        if (job.get('status') or 'pending') in {'stopped', 'running', 'processing', 'failed'}:
            job['status'] = 'pending'
    _write_generation_job_file(job_file, data)

    job_type = data.get('job_type') or _infer_job_type_from_path(job_file)
    background_task = _reopen_background_task_for_local_resume(job_file, data, jobs, request.user)
    if job_type == 'pod':
        enqueue_deferred_pod_generation_batch(jobs, str(job_file), background_task.id)
    else:
        enqueue_deferred_generation_batch(jobs, str(job_file), background_task.id)
    messages.success(request, f'已继续 {len(jobs)} 个本地生成任务')
    return redirect('product_list')

@staff_required
def product_create(request):
    categories = PrintCategory.objects.filter(is_active=True)
    presets = PromptPreset.objects.filter(is_active=True)
    print_presets = PrintDesignPreset.objects.filter(is_active=True)
    pod_templates = TShirtTemplate.objects.filter(
        is_active=True, is_pod_template=True, template_view='front',
        print_area_x__isnull=False, print_area_y__isnull=False,
        print_area_width__isnull=False, print_area_height__isnull=False,
    )
    countries = Country.objects.all()
    mode = request.GET.get('mode', 'direct')

    if request.method == 'POST':
        mode = request.POST.get('mode', 'direct')
        country_code = request.POST.get('country')
        count = int(request.POST.get('count', 1))

        if not country_code:
            messages.error(request, '请选择国家')
            return redirect('product_create')

        country = get_object_or_404(Country, code=country_code)

        if mode == 'pod':
            # POD 模式 — 支持大批量（max 3000），分批执行
            template_id = request.POST.get('template')
            preset_mode = request.POST.get('print_preset_mode', 'manual')
            active_print_presets = list(PrintDesignPreset.objects.filter(is_active=True))
            if count > 3000:
                count = 3000

            if not template_id:
                messages.error(request, '请选择 POD 模板')
                return redirect(f'{request.path}?mode=pod')

            try:
                pod_template = TShirtTemplate.objects.get(id=int(template_id), is_active=True, is_pod_template=True)
            except (ValueError, TShirtTemplate.DoesNotExist):
                messages.error(request, '无效的 POD 模板')
                return redirect(f'{request.path}?mode=pod')

            # Step 1: 先创建本地生成任务，完成一条后再写入产品库
            selected_print_preset_ids = []
            if preset_mode == 'random':
                if not active_print_presets:
                    messages.error(request, '没有可用印花提示词，请先同步或上传')
                    return redirect(f'{request.path}?mode=pod')
                rng = random.Random()
                for i in range(count):
                    pp = rng.choice(active_print_presets)
                    selected_print_preset_ids.append(pp.id)
                count_per_preset = 1
            else:
                print_preset_ids = request.POST.getlist('print_preset')
                if not print_preset_ids:
                    messages.error(request, '请选择至少一个印花分类')
                    return redirect(f'{request.path}?mode=pod')
                for ppid in print_preset_ids:
                    try:
                        pp = PrintDesignPreset.objects.get(id=int(ppid), is_active=True)
                    except (ValueError, PrintDesignPreset.DoesNotExist):
                        continue
                    selected_print_preset_ids.append(pp.id)
                count_per_preset = count

            provider = ComfyUIProvider()
            available_models = provider.get_available_pod_models()
            if not available_models:
                messages.error(request, '没有可用的 POD 生图模型，请检查 ComfyUI 模型和 LoRA 配置')
                return redirect(f'{request.path}?mode=pod')
            if not selected_print_preset_ids:
                messages.error(request, '没有可用的 POD 印花提示词')
                return redirect(f'{request.path}?mode=pod')
            jobs = _build_deferred_pod_jobs(
                print_preset_ids=selected_print_preset_ids,
                count=count_per_preset,
                country_id=country.id,
                template_id=pod_template.id,
                user_id=request.user.id if request.user.is_authenticated else None,
                available_models=available_models,
            )
            total = len(jobs)
            # Step 2: enqueue one batch worker task
            job_file = _save_pod_job_batch(jobs)
            from apps.dashboard.background_tasks import create_background_task
            from apps.dashboard.models import BackgroundTask

            background_task = create_background_task(
                task_type=BackgroundTask.TYPE_POD_GENERATION,
                title=f'POD 生成 {total} 个产品',
                total=total,
                created_by=request.user,
                metadata={'job_file': job_file, 'mode': 'pod'},
            )
            enqueue_deferred_pod_generation_batch(jobs, job_file, background_task.id)
            messages.success(request, f'已创建 {total} 个 POD 本地生成任务，完成一条后写入产品库。')
            return redirect('product_list')
        else:
            # Direct 模式（原 V7 逻辑）
            preset_ids = request.POST.getlist('preset')
            if not preset_ids:
                messages.error(request, '请选择至少一个分类')
                return redirect('product_create')

            selected_preset_ids = []
            for pid in preset_ids:
                try:
                    preset = PromptPreset.objects.get(id=int(pid), is_active=True)
                except (ValueError, PromptPreset.DoesNotExist):
                    continue
                selected_preset_ids.append(preset.id)
            if not selected_preset_ids:
                messages.error(request, '没有可用的产品图提示词')
                return redirect('product_create')
            jobs = _build_deferred_direct_jobs(
                preset_ids=selected_preset_ids,
                count=count,
                country_id=country.id,
                user_id=request.user.id if request.user.is_authenticated else None,
            )
            total = len(jobs)
            job_file = _save_generation_job_batch(jobs, prefix='direct')
            from apps.dashboard.background_tasks import create_background_task
            from apps.dashboard.models import BackgroundTask

            background_task = create_background_task(
                task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
                title=f'Direct 生成 {total} 个产品',
                total=total,
                created_by=request.user,
                metadata={'job_file': job_file, 'mode': 'direct'},
            )
            enqueue_deferred_generation_batch(jobs, job_file, background_task.id)
            messages.success(request, f'已创建 {total} 个 Direct 本地生成任务，处理到单条时写入产品库。')
            return redirect('product_list')

    # V7: 按颜色分组
    white_presets = [p for p in presets if p.shirt_color == 'white']
    black_presets = [p for p in presets if p.shirt_color == 'black']
    other_presets = [p for p in presets if p.shirt_color not in ('white', 'black')]
    return render(request, 'dashboard/product_create.html', {
        'presets': presets, 'countries': countries, 'mode': mode,
        'white_presets': white_presets, 'black_presets': black_presets, 'other_presets': other_presets,
        'print_presets': print_presets, 'pod_templates': pod_templates,
    })


@staff_required
def preset_classify(request):
    """V7: 上传印花参考图 → Doubao AI 自动匹配分类"""
    from django.http import JsonResponse
    if request.method != 'POST' or not request.FILES.get('image'):
        return JsonResponse({'error': 'No image'}, status=400)

    try:
        image_data = request.FILES['image'].read()
        presets = list(PromptPreset.objects.filter(is_active=True))
        preset_names = [p.name for p in presets]

        if not preset_names:
            return JsonResponse({'error': 'No presets available'}, status=400)

        import base64
        img_b64 = base64.b64encode(image_data).decode()
        names_list = '\n'.join(preset_names)
        resp = requests.post(
            f'{settings.DEEPSEEK_BASE_URL}/chat/completions',
            headers={'Authorization': f'Bearer {settings.DEEPSEEK_API_KEY}', 'Content-Type': 'application/json'},
            json={'model': 'doubao-seed-2.0-lite', 'messages': [{'role': 'user', 'content': [
                {'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{img_b64}'}},
                {'type': 'text', 'text': (
                    f'This is a print design on a garment. Which category does it best match?\n'
                    f'Available categories:\n{names_list}\n\n'
                    f'Output ONLY the EXACT category name, no other text.'
                )}
            ]}], 'max_tokens': 50}, timeout=30)
        resp.raise_for_status()
        matched_name = resp.json()['choices'][0]['message']['content'].strip()

        # Find matching preset
        matched = None
        for p in presets:
            if p.name.lower() == matched_name.lower():
                matched = p
                break
        # Fuzzy match
        if not matched:
            for p in presets:
                if matched_name.lower() in p.name.lower() or p.name.lower() in matched_name.lower():
                    matched = p
                    break

        return JsonResponse({
            'matched_name': matched_name,
            'preset_id': matched.id if matched else None,
            'preset_name': matched.name if matched else None,
        })
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@staff_required
def product_edit(request, pid):
    p = get_object_or_404(Product.objects.prefetch_related('skus__template').select_related('category', 'country', 'prompt_preset'), id=pid)
    if request.method == 'POST':
        p.title = request.POST.get('title', p.title)
        p.description = request.POST.get('description', p.description)
        p.size_info = request.POST.get('size_info', p.size_info)
        p.status = request.POST.get('status', p.status)
        p.save()
        messages.success(request, '已更新')
        return redirect('product_list')
    return render(request, 'dashboard/product_edit.html', {'product': p})


@staff_required
def product_block_pod_text_model(request, pid):
    if request.method != 'POST':
        return redirect('product_list')
    product = get_object_or_404(
        Product.objects.select_related('print_design', 'print_design__preset'),
        id=pid,
    )
    if product.generation_mode != 'pod' or not product.print_design:
        messages.error(request, '只能标记 POD 产品使用的生图模型')
        return redirect('product_list')

    metadata = product.print_design.variation_metadata or {}
    model_key = metadata.get('pod_model_key') or ''
    model_name = metadata.get('pod_model_name') or model_key
    if not model_key:
        messages.error(request, '这个产品没有记录 POD 模型信息，无法标记')
        return redirect('product_list')

    block, created = PODModelBlock.objects.update_or_create(
        model_key=model_key,
        applies_to='text',
        defaults={
            'model_name': model_name,
            'reason': f'文字错误：来自产品 #{product.id}',
            'sample_product': product,
        },
    )
    if created:
        messages.success(request, f'已禁用模型「{model_name}」生成所有带文字 POD 提示词')
    else:
        messages.info(request, f'模型「{model_name}」已经在文字生成黑名单中，已更新样本产品')
    return redirect('product_list')


def _delete_product_easyimage_images(product):
    """Delete EasyImage images associated with a product (SKU + print_design)."""
    from apps.storage.easyimage import delete_image

    # Delete SKU mockup images
    for sku in product.skus.all():
        if sku.mockup_image_delete_url:
            delete_image(sku.mockup_image_delete_url)

    # Delete transparent print image (only if not referenced by other products)
    if product.print_design and product.print_design.transparent_image_delete_url:
        other_refs = product.print_design.products.exclude(id=product.id).exists()
        if not other_refs:
            delete_image(product.print_design.transparent_image_delete_url)


@staff_required
def product_delete(request, pid):
    product = get_object_or_404(Product, id=pid)
    _delete_product_easyimage_images(product)
    product.delete()
    return redirect('product_list')

@staff_required
def product_batch_delete(request):
    ids = request.GET.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    if ids:
        visible_ids = set(_get_visible_products(request.user).filter(id__in=ids).values_list('id', flat=True))
        products = list(Product.objects.filter(id__in=visible_ids))
        for product in products:
            _delete_product_easyimage_images(product)
        deleted_count = len(products)
        Product.objects.filter(id__in=[p.id for p in products]).delete()
        messages.success(request, f'已删除 {deleted_count} 个产品')
    return redirect('product_list')

@staff_required
def product_batch_regenerate(request):
    ids = request.GET.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    if ids:
        visible_ids = set(_get_visible_products(request.user).filter(id__in=ids).values_list('id', flat=True))
        products = list(Product.objects.filter(id__in=visible_ids).order_by('id'))
        background_task = None
        if products:
            from apps.dashboard.background_tasks import create_background_task
            from apps.dashboard.models import BackgroundTask

            background_task = create_background_task(
                task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
                title=f'重新生成 {len(products)} 个产品',
                total=len(products),
                created_by=request.user,
                metadata={'product_ids': [product.id for product in products]},
            )
        for p in products:
            p.status = 'processing'; p.save()
            enqueue_product_generation(p.id, background_task.id if background_task else None)
        messages.success(request, f'已启动 {len(products)} 个产品的重新生成')
    return redirect('product_list')

@staff_required
def product_backfill_text(request):
    """补全待生成文本产品的标题和描述（不调用 ComfyUI）"""
    if request.method != 'POST':
        return redirect('product_list')

    ids_raw = request.POST.get('ids', '')
    visible = _get_visible_products(request.user)
    if ids_raw:
        ids = [int(x) for x in ids_raw.split(',') if x.isdigit()]
        product_ids = list(visible.filter(
            id__in=ids, title='',
        ).values_list('id', flat=True))
    else:
        product_ids = list(visible.filter(
            status__in=['text_pending', 'text_processing', 'completed'],
            generation_mode__in=['pod', 'source_image', 'direct'],
            title='',
        ).values_list('id', flat=True))

    if not product_ids:
        messages.info(request, '没有需要补全文本的产品')
        return redirect('product_list')

    # 立即标记为"文本补全中"
    Product.objects.filter(id__in=product_ids).update(
        status='text_processing', error_message='文本补全已加入队列')
    from apps.dashboard.background_tasks import create_background_task
    from apps.dashboard.models import BackgroundTask

    background_task = create_background_task(
        task_type=BackgroundTask.TYPE_TEXT_BACKFILL,
        title=f'文本补全 {len(product_ids)} 个产品',
        total=len(product_ids),
        created_by=request.user,
        metadata={'product_ids': product_ids},
    )
    enqueue_text_backfill_batch(product_ids, background_task.id)
    messages.success(request,
        f'已启动 {len(product_ids)} 个产品文本补全，可在状态筛选中查看进度。')
    return redirect('product_list')


@staff_required
def product_generate_all(request):
    products = list(Product.objects.filter(status__in=['pending']))
    background_task = None
    if products:
        from apps.dashboard.background_tasks import create_background_task
        from apps.dashboard.models import BackgroundTask

        background_task = create_background_task(
            task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
            title=f'生成全部 {len(products)} 个产品',
            total=len(products),
            created_by=request.user,
            metadata={'product_ids': [product.id for product in products], 'mode': 'generate_all'},
        )
    for p in products:
        p.status = 'processing'; p.save()
        enqueue_product_generation(p.id, background_task.id if background_task else None)
    messages.success(request, f'已启动 {len(products)} 个产品的生成')
    return redirect('product_list')

@staff_required
def product_regenerate(request, pid):
    p = get_object_or_404(Product, id=pid)
    p.status = 'processing'; p.save()
    from apps.dashboard.background_tasks import create_background_task
    from apps.dashboard.models import BackgroundTask

    background_task = create_background_task(
        task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
        title=f'重新生成产品 #{p.id}',
        total=1,
        created_by=request.user,
        metadata={'product_ids': [p.id]},
    )
    enqueue_product_generation(p.id, background_task.id)
    messages.success(request, '正在后台生成...')
    return redirect('product_list')

@staff_required
def product_export(request):
    ids = request.GET.getlist('ids')
    fmt = request.GET.get('format', '')
    export_count = _parse_positive_int(request.GET.get('export_count'))
    if ids:
        ids = [int(i) for i in ids if i.isdigit()]
        visible_ids = set(_get_visible_products(request.user).filter(id__in=ids).values_list('id', flat=True))
        ids = [i for i in ids if i in visible_ids]
    elif export_count:
        country_code = request.GET.get('country', '')
        status = request.GET.get('status', '')
        account = request.GET.get('account', 'me')
        export_status = request.GET.get('export_status', 'unexported')
        products_for_export = _get_product_visible_queryset(request.user, account)
        products_for_export = _apply_product_filters(products_for_export, country_code, status, export_status)
        products_for_export = _order_products_for_tiktok_export(products_for_export, export_status)
        ids = list(products_for_export.values_list('id', flat=True)[:export_count])
    else:
        messages.error(request, '请先选择产品或输入导出数量')
        return redirect('product_list')
    if not ids:
        messages.error(request, '没有符合条件的可导出产品')
        return redirect('product_list')
    products = Product.objects.filter(id__in=ids).select_related('country')
    countries = set(p.country.code for p in products)
    fn_prefix = f'tiktok_export_{countries.pop()}' if len(countries) == 1 else 'tiktok_export_all'
    if fmt == 'legacy':
        from apps.export_app.services import build_export_response
        return build_export_response(ids, filename=fn_prefix.replace('tiktok_', 'tkerp_'))
    # Default: TikTok XLSX job
    from apps.export_app.tiktok_export_jobs import create_tiktok_export_job
    try:
        job = create_tiktok_export_job(ids, created_by=request.user, filename_prefix=fn_prefix)
    except ValueError as e:
        messages.error(request, str(e))
        return redirect('product_list')
    return redirect('tiktok_export_job_list')


@staff_required
def tiktok_export_job_list(request):
    from apps.export_app.models import TikTokExportJob
    jobs = (
        TikTokExportJob.objects
        .select_related('profile', 'created_by')
        .all()
        .order_by('-created_at', '-id')
    )
    paginator = Paginator(jobs, 50)
    page_obj = paginator.get_page(request.GET.get('page'))
    active_count = jobs.exclude(status__in=TikTokExportJob.TERMINAL_STATUSES).count()
    done_count = jobs.filter(status=TikTokExportJob.STATUS_DONE).count()
    failed_count = jobs.filter(status=TikTokExportJob.STATUS_FAILED).count()
    return render(request, 'dashboard/tiktok_export_job_list.html', {
        'jobs': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'active_count': active_count,
        'done_count': done_count,
        'failed_count': failed_count,
        'total_count': paginator.count,
        'has_active_jobs': active_count > 0,
    })


@staff_required
def tiktok_export_job_download(request, job_id):
    from apps.export_app.models import TikTokExportJob
    job = get_object_or_404(TikTokExportJob, id=job_id)
    if not job.can_download:
        messages.error(request, 'TikTok 导出文件还没准备好，暂时不能下载。')
        return redirect('tiktok_export_job_list')
    return HttpResponse(
        bytes(job.output),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{job.output_filename}"'},
    )

# ============================================================
# TikTok Listing Profile
# ============================================================

@staff_required
def tiktok_profile_list(request):
    profiles = (
        TikTokListingProfile.objects
        .select_related('country')
        .prefetch_related('image_variant_sets')
        .all()
        .order_by('name')
    )
    has_refreshing_variants = TikTokImageVariantSet.objects.filter(
        status=TikTokImageVariantSet.STATUS_REFRESHING,
    ).exists()
    return render(request, 'dashboard/tiktok_profile_list.html', {
        'profiles': profiles,
        'has_refreshing_variants': has_refreshing_variants,
    })


def _tiktok_profile_form_context(profile, is_create):
    from apps.core.models import Country
    from apps.export_app.services import get_tiktok_template_form_options
    category = profile.category if profile else "Men's Tops/T-shirts"
    return {
        'profile': profile,
        'is_create': is_create,
        'countries': Country.objects.all().order_by('code'),
        'tiktok_options': get_tiktok_template_form_options(category),
    }


@staff_required
def tiktok_profile_create(request):
    if request.method == 'POST':
        p = TikTokListingProfile.objects.create(name=request.POST.get('name', '新建配置'))
        _save_tiktok_profile_from_post(p, request.POST)
        messages.success(request, f'TikTok 上架配置 "{p.name}" 已创建')
        return redirect('tiktok_profile_list')
    return render(request, 'dashboard/tiktok_profile_form.html', _tiktok_profile_form_context(None, True))

@staff_required
def tiktok_profile_edit(request, pid):
    p = get_object_or_404(TikTokListingProfile, id=pid)
    if request.method == 'POST':
        p.name = request.POST.get('name', p.name)
        _save_tiktok_profile_from_post(p, request.POST)
        messages.success(request, f'TikTok 上架配置 "{p.name}" 已更新')
        return redirect('tiktok_profile_list')
    return render(request, 'dashboard/tiktok_profile_form.html', _tiktok_profile_form_context(p, False))


@staff_required
def tiktok_profile_refresh_variants(request, pid):
    p = get_object_or_404(TikTokListingProfile, id=pid)
    if request.method == 'POST':
        from apps.export_app.tiktok_image_variants import enqueue_tiktok_image_variant_refresh
        enqueue_tiktok_image_variant_refresh(p.id)
        messages.success(request, f'已提交图片变体刷新任务: "{p.name}"')
    return redirect('tiktok_profile_list')


@staff_required
def tiktok_profile_allow_variant_cleanup(request, pid):
    p = get_object_or_404(TikTokListingProfile, id=pid)
    if request.method == 'POST':
        from apps.export_app.tiktok_image_variants import allow_profile_variant_cleanup
        count = allow_profile_variant_cleanup(p.id)
        messages.success(request, f'已标记 {count} 组 TikTok 图片变体等待清理。')
    return redirect('tiktok_profile_list')

@staff_required
def tiktok_profile_delete(request, pid):
    p = get_object_or_404(TikTokListingProfile, id=pid)
    if request.method == 'POST':
        binding_count = p.template_bindings.count()
        p.template_bindings.all().delete()
        profile_name = p.name
        p.delete()
        if binding_count:
            messages.success(request, f'已删除 "{profile_name}"，并解除 {binding_count} 个模板绑定')
        else:
            messages.success(request, f'已删除 "{profile_name}"')
        return redirect('tiktok_profile_list')
    return render(request, 'dashboard/tiktok_profile_confirm_delete.html', {'profile': p})


@staff_required
def tiktok_profile_copy(request, pid):
    """复制一个 TikTok 上架配置，生成唯一名称并跳转到编辑页"""
    source = get_object_or_404(TikTokListingProfile, id=pid)

    # 生成唯一名称
    base_name = source.name + ' - Copy'
    new_name = base_name
    counter = 2
    while TikTokListingProfile.objects.filter(name=new_name).exists():
        new_name = f'{base_name} {counter}'
        counter += 1

    # 复制所有字段（排除 id、name、created_at、updated_at）
    copy_fields = [
        f.name for f in TikTokListingProfile._meta.get_fields()
        if f.concrete and not f.auto_created
        and f.name not in ('id', 'name', 'created_at', 'updated_at')
    ]
    new_profile = TikTokListingProfile(name=new_name)
    for fld in copy_fields:
        setattr(new_profile, fld, getattr(source, fld))
    new_profile.save()

    messages.success(request, f'已复制 "{new_name}"')
    return redirect('tiktok_profile_edit', pid=new_profile.id)


TIKTOK_STR_FIELDS = [
    'category', 'brand', 'product_description',
    'image_2', 'image_3', 'image_4', 'image_5', 'image_6', 'image_7', 'image_8', 'image_9',
    'primary_variation_name', 'primary_variation_value', 'primary_variation_image',
    'secondary_variation_name', 'size_values',
    'delivery', 'seller_sku_prefix', 'size_chart', 'cod', 'shipping_insurance',
    'materials', 'pattern', 'neckline', 'sleeve_length', 'season', 'style', 'fit',
    'stretch', 'washing_instructions', 'waist_height',
]

TIKTOK_INT_FIELDS = {'quantity', 'minimum_order_quantity'}

TIKTOK_DECIMAL_FIELDS = {
    'retail_price', 'package_weight_g', 'package_length_cm',
    'package_width_cm', 'package_height_cm',
}


def _clean_optional_int(value):
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _clean_int(value, default=0):
    if value in (None, ''):
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _clean_decimal(value):
    from decimal import Decimal, InvalidOperation
    if value in (None, ''):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _save_tiktok_profile_from_post(profile, post):
    # Country FK field
    if 'country' in post:
        cid = post['country']
        if cid:
            try:
                from apps.core.models import Country
                profile.country = Country.objects.get(id=int(cid))
            except (ValueError, Country.DoesNotExist):
                profile.country = None
        else:
            profile.country = None
    # String fields
    for fld in TIKTOK_STR_FIELDS:
        if fld in post:
            setattr(profile, fld, post[fld])
    # Integer fields
    for fld in TIKTOK_INT_FIELDS:
        if fld in post:
            val = post[fld]
            if fld == 'minimum_order_quantity':
                setattr(profile, fld, _clean_optional_int(val))
            else:
                setattr(profile, fld, _clean_int(val))
    # Decimal fields (skip if blank to preserve existing value)
    for fld in TIKTOK_DECIMAL_FIELDS:
        if fld in post:
            val = post[fld]
            cleaned = _clean_decimal(val)
            if cleaned is not None:
                setattr(profile, fld, cleaned)
            # If blank, leave existing value unchanged
    # Checkbox: unchecked means absent from POST
    profile.is_active = post.get('is_active') == 'on'
    profile.save()

# ============================================================
# V2 Generation Pipeline
# ============================================================
# ============================================================
# V6 Prompt Composer
# ============================================================
def _load_template_json(template_key: str) -> dict:
    """加载产品模板 JSON"""
    fp = TEMPLATE_DIR / f'{template_key}.json'
    if not fp.exists():
        raise FileNotFoundError(f'Template not found: {fp}')
    return json.loads(fp.read_text(encoding='utf-8'))


def _template_to_text(tmpl: dict) -> str:
    """V6: JSON 模板 → 自然语言"""
    ptype = tmpl.get('product_type', 'tshirt')
    color = tmpl.get('color', 'white')
    fit = tmpl.get('fit', 'regular')
    neck = tmpl.get('neck', 'crew neck')
    sleeve = tmpl.get('sleeve', 'short sleeve')
    ptype_display = ptype.replace('tshirt', 't-shirt').replace('tanktop', 'tank top')
    return (
        f'{color} cotton {ptype_display},\n'
        f'{neck},\n'
        f'{sleeve},\n'
        f'{fit} fit,\n'
        f'real fabric texture,\n'
        f'natural folds,\n'
        f'large printable area,\n'
        f'apparel product photography,\n'
        f'taobao clothing listing photo,\n'
        f'wooden hanger,\n'
        f'closet background,\n'
        f'warm indoor lighting'
    )


def _wrap_artwork(artwork_description: str) -> str:
    """V6: 将印花描述包装在服装印花指令中"""
    return (
        f'A graphic print is applied on the center chest area.\n'
        f'The graphic shows:\n'
        f'{artwork_description}\n'
        f'The graphic is printed on fabric.\n'
        f'The graphic follows fabric folds.\n'
        f'The graphic is not floating.\n'
        f'The graphic is not detached.'
    )


def _compose_v6_prompt(template_key: str, artwork_description: str) -> str:
    """V6: SYSTEM_PROMPT + TEMPLATE + ARTWORK"""
    tmpl = _load_template_json(template_key)
    return (
        SYSTEM_PROMPT + '\n\n'
        + _template_to_text(tmpl) + '\n\n'
        + _wrap_artwork(artwork_description)
    )


def _run_preset_generation(product_id):
    """V7: .md → ComfyUI 4图 → CLIP评分 → Validator → 综合排序 → 输出Top1"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    product = Product.objects.select_related('prompt_preset', 'country').get(id=product_id)
    preset = product.prompt_preset
    if not preset:
        Product.objects.filter(id=product_id).update(status='failed', error_message='No preset')
        return

    rng = random.Random(product_id * 1000)
    base_seed = rng.randint(1, 999999999)
    product.seed = base_seed
    product.save()

    # V7: 解析 .md → positive/negative，去标题 + 替换占位符兜底
    positive, negative = _parse_md_prompt(preset.content)
    if not positive:
        positive = preset.content
    positive = _normalize_preset_prompt(positive)  # 兜底：防止数据库已有旧占位符
    positive, _warnings = _normalize_risky_keywords(positive)  # V7.1: 标准化高风险词
    positive = _apply_shirt_color_lock(positive, preset.shirt_color)  # V7: 颜色锁定兜底
    positive = _apply_print_placement_lock(positive, preset.shirt_color)  # V7.1: 纯色+胸口限制
    positive = _apply_flat_print_lock(positive)  # V7.1: 禁止口袋/刺绣/3D
    neg = negative or V6_NEGATIVE_PROMPT

    print(f'\n{"="*60}')
    print(f'V7 Product#{product_id} | Category: {preset.name} | Base Seed: {base_seed}')
    print(f'{"="*60}')
    print(positive)
    print(f'{"-"*60}')
    print(f'NEGATIVE: {neg}')
    print(f'{"="*60}\n')

    provider = ComfyUIProvider()

    # Step 1: 生成 4 张候选图（间隔 2s 防 ComfyUI 过载）
    images = []
    errors = []
    for idx in range(4):
        seed = base_seed + idx
        if idx > 0:
            time.sleep(2)  # 避免同时压 4 个请求到 ComfyUI
        try:
            result = provider.generate_image(prompt=positive, params={
                'seed': seed, 'steps': 28, 'cfg_scale': 5.5,
                'width': 1024, 'height': 1024,
                'negative_prompt': neg,
            })
            if result.images:
                images.append({'img': result.images[0], 'seed': seed, 'idx': idx})
                print(f'  -> Image {idx+1}/4 OK (seed={seed})')
            else:
                errors.append(f'Image{idx+1}: no image returned')
                print(f'  -> Image {idx+1}/4 EMPTY (seed={seed})')
        except Exception as e:
            err_msg = str(e)[:100]
            errors.append(f'Image{idx+1}: {err_msg}')
            print(f'  -> Image {idx+1}/4 FAILED: {e}')

    if not images:
        err_detail = '; '.join(errors) if errors else 'All 4 returned no images'
        Product.objects.filter(id=product_id).update(status='failed', error_message=err_detail[:500])
        return

    # Step 2: CLIP 评分 + Validator
    print(f'\n{"="*60}')
    print(f'CLIP Scoring + Validation...')
    print(f'{"="*60}')
    try:
        from apps.generation.clip_scorer import ClipScorer
        scorer = ClipScorer()
        for item in images:
            result = scorer.evaluate(item['img'], positive)
            item['score'] = result
            v = result['details']
            print(f'  Image#{item["idx"]+1} seed={item["seed"]}: '
                  f'CLIP={result["clip_score"]} combined={result["combined_score"]} '
                  f'validators={result["validator_pass"]}/4 '
                  f'[G:{v["garment"][0]} P:{v["print"][0]} H:{v["no_human"][0]} PP:{v["product_photo"][0]}]')
    except Exception as e:
        print(f'  CLIP scoring failed: {e}, using order-based selection')
        # Fallback: use first image
        for item in images:
            item['score'] = {'combined_score': 100 - item['idx'] * 10, 'clip_score': 0, 'validator_pass': 0}

    # Step 3: 综合排序 → Top 1
    images.sort(key=lambda x: x['score']['combined_score'], reverse=True)
    best = images[0]
    print(f'  >>> Best: Image#{best["idx"]+1} seed={best["seed"]} score={best["score"]["combined_score"]}')

    # Step 4: 清理旧 SKU，保存所有 4 张为新 SKU
    ProductSKU.objects.filter(product_id=product_id).delete()
    for item in images:
        img = item['img']
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=92)
        buf.seek(0)
        sku = ProductSKU.objects.create(product=product)
        sku.mockup_image.save(f'p{product_id}_v{item["idx"]}.jpg', ContentFile(buf.getvalue()), save=True)
        if easyimage_configured():
            try:
                result = upload_image_bytes(buf.getvalue(), f'p{product_id}_v{item["idx"]}.jpg', 'image/jpeg')
                sku.mockup_image_url = result.url
                sku.mockup_image_delete_url = result.delete_url
                sku.save(update_fields=['mockup_image_url', 'mockup_image_delete_url'])
            except Exception as e:
                print(f'  EasyImage upload SKU failed: {e}')

    # 将最佳图片的 URL 也存到产品（用第一张 SKU）
    print(f'  Best image score: {best["score"]["combined_score"]}, validators: {best["score"]["validator_pass"]}/4')

    # Text generation
    try:
        _generate_text_v2(product_id)
        Product.objects.filter(id=product_id).update(status='completed')
    except Exception as e:
        import traceback
        Product.objects.filter(id=product_id).update(status='text_pending', error_message=str(e)[:500])
        print(f'Text gen failed for {product_id}: {e}\n{traceback.format_exc()}')


def _run_generation_v2(product_id, variant_index):
    """V2: prompt组装 → txt2img → 多SKU"""
    # 确保后台线程能找到项目根目录
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    from apps.products.models import ProductSKU

    product = Product.objects.select_related('category', 'template').get(id=product_id)
    skus = list(ProductSKU.objects.filter(product_id=product_id).select_related('template'))
    if not skus: return

    category = product.category
    rng = random.Random(product_id * 1000 + variant_index)
    bg = rng.choice(BACKGROUNDS)
    product.background = bg
    product.seed = rng.randint(1, 999999999)
    product.save()

    seed = product.seed

    provider = ComfyUIProvider()
    for sku in skus:
        try:
            prompt = _build_product_prompt(sku.template, category, bg)
            neg = getattr(category, 'negative_prompt', '') or (
                'low quality, blurry, anime, cartoon, childish, cute style, '
                'plastic fabric, polyester texture, oversaturated, '
                'bad anatomy, deformed clothing, cropped garment, '
                'watermark, logo distortion, low resolution, '
                'human, person, people, man, woman, model, fashion model, '
                'portrait, face, head, arms, hands, legs, body, '
                'editorial, street photography, lifestyle photography, '
                'floating artwork, floating print, standalone artwork, '
                'poster, canvas, framed picture, art print, '
                'print on wall, print on paper, isolated graphic, '
                'detached print, text overlay, border, decorative frame, '
                'mockup background, blank t-shirt, plain t-shirt'
            )
            print(f'\n{"="*60}')
            print(f'Product#{product_id} SKU#{sku.id} | Template: {sku.template.name} ({sku.template.color})')
            print(f'{"="*60}')
            print(prompt)
            print(f'{"-"*60}')
            print(f'NEGATIVE: {neg}')
            print(f'{"="*60}\n')

            result = provider.generate_image(prompt=prompt, params={
                'seed': seed, 'steps': 30, 'cfg_scale': 7.5, 'width': 1024, 'height': 1024,
                'negative_prompt': neg,
            })
            if result.images:
                img = result.images[0]
                buf = io.BytesIO()
                img.save(buf, format='JPEG', quality=92)
                buf.seek(0)
                sku.mockup_image.save(f'p{product_id}_sku{sku.id}.jpg', ContentFile(buf.getvalue()), save=True)
                if easyimage_configured():
                    try:
                        result = upload_image_bytes(buf.getvalue(), f'p{product_id}_sku{sku.id}.jpg', 'image/jpeg')
                        sku.mockup_image_url = result.url
                        sku.mockup_image_delete_url = result.delete_url
                        sku.save(update_fields=['mockup_image_url', 'mockup_image_delete_url'])
                    except Exception as e:
                        print(f'  EasyImage upload SKU failed: {e}')
        except Exception as e:
            print(f'SKU {sku.id} gen failed: {e}')

    # Text generation
    try:
        _generate_text_v2(product_id)
        Product.objects.filter(id=product_id).update(status='completed')
    except Exception as e:
        import traceback
        Product.objects.filter(id=product_id).update(status='text_pending', error_message=str(e)[:500])
        print(f'Text gen failed for {product_id}: {e}\n{traceback.format_exc()}')

def _build_product_prompt(template, category, background):
    """V5.1 优先级体系: PRODUCT_IDENTITY > PRINT_ARTWORK > STYLE_CONTEXT"""
    # Priority 1 (HIGHEST): PRODUCT_IDENTITY — LOCKED, 不可覆盖
    raw_identity = template.prompt_body or ''
    if raw_identity:
        # V5.2: 运行时 sanitize 旧数据（兼容各种格式）
        product_identity = _sanitize_product_identity(raw_identity)
        # 清理旧数据残留的双逗号
        product_identity = product_identity.replace(',,', ',').replace(',\n,', ',')
    else:
        product_identity = (
            f'solid {template.color} t-shirt,\n'
            'oversized fit,\ncrew neck,\nshort sleeve,\nheavyweight cotton,\n'
            '230gsm fabric,\ncenter chest graphic print,\n'
            'realistic cotton texture,\nnatural fabric folds,\n'
            'lock_color: true,\nlock_fit: true,\n'
            'lock_product_category: true,\nlock_print_placement: true'
        )
    # 小修正
    product_identity = product_identity.replace('tshirt', 't-shirt')
    # 确保模板颜色在 prompt 中
    if template.color.lower() not in product_identity.lower():
        product_identity = f'solid {template.color} t-shirt,\n' + product_identity

    # Priority 2: PRINT_ARTWORK — 仅印花，不影响服装
    print_artwork = category.print_prompt or 'stylish graphic print design'

    # Priority 3 (LOWEST): STYLE_CONTEXT — 仅环境，运行时 sanitize 保底
    raw_style = getattr(category, 'style_context', '') or (
        f'{background},\nsoft daylight,\ncommercial product photography,\n'
        '85mm lens,\nclean product presentation'
    )
    style_context = _sanitize_style_context(raw_style)

    # V5.1 TEMPLATE BINDING — 强制模板绑定 + 禁止人物
    template_binding = (
        'TEMPLATE BINDING — STRICT:\n'
        f'- Garment color is LOCKED: {template.color}\n'
        '- Garment category, fit, neckline, sleeve are LOCKED\n'
        '- Print placement is LOCKED to center chest area\n'
        '- STYLE_CONTEXT describes ONLY the environment (background + lighting + composition)\n'
        '- STYLE_CONTEXT must NOT override PRODUCT_IDENTITY\n'
        '- PRODUCT_IDENTITY always wins over STYLE_CONTEXT'
    )

    # V5.2 PRODUCT ONLY MODE
    product_only = (
        'PRODUCT ONLY MODE:\n'
        'single apparel product photo,\n'
        't-shirt mockup,\n'
        'flat lay or ghost mannequin,\n'
        'clean ecommerce product presentation,\n'
        'no humans, no models, no faces, no hands, no bodies\n'
        '- The t-shirt is the ONLY subject in the image\n'
        '- No street photography, no lifestyle, no editorial\n'
        '- Generate a clean ecommerce product image'
    )

    return (
        f'[PRODUCT_IDENTITY — PRIORITY 1]\n{product_identity}\n\n'
        f'[PRINT_ARTWORK — PRIORITY 2]\n{print_artwork}\n\n'
        f'[STYLE_CONTEXT — PRIORITY 3 (environment only)]\n{style_context}\n\n'
        f'{template_binding}\n\n'
        f'{product_only}'
    )

def _run_pod_text_completion(product_id, base_seed=0):
    """异步补全 POD 产品标题和描述"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    _refresh_db_connection()
    ok, err = _generate_text_with_retry(product_id)
    _refresh_db_connection()
    if ok:
        Product.objects.filter(id=product_id).update(status='completed', seed=base_seed, error_message='')
        print(f'POD text completion done for #{product_id}')
    else:
        Product.objects.filter(id=product_id).update(status='text_pending', seed=base_seed, error_message=err)
        print(f'POD text completion failed for #{product_id}: {err}')


def _schedule_pod_text_completion(product_id, base_seed=0):
    return enqueue_pod_text_completion(product_id, base_seed)


def _ensure_project_root_on_path():
    root = str(PROJECT_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _refresh_db_connection():
    """Drop stale thread-local DB connections before ORM work in long tasks."""
    close_old_connections()


def enqueue_product_generation(product_id, background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import generate_product_task

    result = generate_product_task.delay(product_id, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def enqueue_deferred_generation_batch(jobs, job_file='', background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import run_deferred_generation_batch_task

    result = run_deferred_generation_batch_task.delay(jobs, job_file, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def enqueue_deferred_pod_generation_batch(jobs, job_file='', background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import run_deferred_pod_generation_batch_task

    result = run_deferred_pod_generation_batch_task.delay(jobs, job_file, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def enqueue_text_backfill_batch(product_ids, background_task_id=None):
    from apps.dashboard.background_tasks import set_celery_task_id
    from apps.dashboard.tasks import run_text_backfill_batch_task

    result = run_text_backfill_batch_task.delay(product_ids, background_task_id)
    if background_task_id:
        set_celery_task_id(background_task_id, result.id)
    return result


def enqueue_pod_text_completion(product_id, base_seed=0):
    from apps.dashboard.tasks import complete_pod_text_task

    return complete_pod_text_task.delay(product_id, base_seed)


def _generate_text_with_retry(product_id, retries=3, sleep_seconds=3):
    """带重试的文案生成，返回 (ok, error_message)"""
    _ensure_project_root_on_path()
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            _refresh_db_connection()
            _generate_text_v2(product_id)
            _refresh_db_connection()
            product = Product.objects.only('title').get(id=product_id)
            if not product.title.strip():
                raise ValueError('Text generation returned empty title')
            return True, ''
        except Exception as e:
            _refresh_db_connection()
            last_error = e
            print(f'Text gen retry {attempt}/{retries} failed for product {product_id}: {e}')
            if attempt < retries:
                time.sleep(sleep_seconds * attempt)
    return False, str(last_error)[:500]


def _build_deferred_direct_jobs(preset_ids, count, country_id, user_id):
    jobs = []
    job_index = 1
    for preset_id in preset_ids:
        for copy_index in range(count):
            jobs.append({
                'job_index': job_index,
                'job_type': 'direct',
                'country_id': country_id,
                'preset_id': preset_id,
                'user_id': user_id,
                'copy_index': copy_index,
                'status': 'pending',
            })
            job_index += 1
    return jobs


def _save_generation_job_batch(jobs, prefix='generation'):
    batch_dir = PROJECT_ROOT / 'src' / 'reports' / 'generation_jobs'
    batch_dir.mkdir(parents=True, exist_ok=True)
    batch_path = batch_dir / f'{prefix}_batch_{int(time.time())}_{random.randint(1000, 9999)}.json'
    batch_path.write_text(json.dumps({'job_type': 'generation', 'jobs': jobs}, ensure_ascii=False, indent=2), encoding='utf-8')
    return str(batch_path)


def _update_generation_job_file(job_file, job_index, status, product_id=None, error=''):
    if not job_file:
        return
    try:
        path = Path(job_file)
        data = _read_generation_job_file(path)
        for job in data.get('jobs', []):
            if job.get('job_index') == job_index:
                if status == 'stopped' and (job.get('status') or 'pending') in {'completed', 'failed'}:
                    break
                job['status'] = status
                if product_id:
                    job['product_id'] = product_id
                if error:
                    job['error'] = error[:500]
                break
        _write_generation_job_file(path, data)
    except Exception as exc:
        print(f'Generation job file update failed: {exc}')


def _run_deferred_generation_batch(jobs, job_file='', background_task_id=None):
    from apps.dashboard.background_tasks import (
        increment_task_progress,
        mark_task_done,
        mark_task_running,
        mark_task_stopped,
    )

    if not job_file:
        job_file = _save_generation_job_batch(jobs)
    job_file_key = str(Path(job_file).resolve())
    _ACTIVE_LOCAL_JOB_FILES.add(job_file_key)
    if background_task_id:
        mark_task_running(background_task_id, current_step='任务已开始')
    stopped = False
    success_count = 0
    failed_count = 0
    try:
        total = len(jobs)
        for idx, job in enumerate(jobs, start=1):
            if _local_generation_stop_requested(job_file):
                _update_generation_job_file(job_file, job.get('job_index'), 'stopped')
                stopped = True
                if background_task_id:
                    mark_task_stopped(background_task_id)
                continue
            product_id = None
            try:
                if job.get('job_type') == 'direct':
                    product_id = _run_deferred_direct_generation(job)
                elif job.get('job_type') == 'source_image':
                    product_id = _run_deferred_source_image_generation(job)
                else:
                    raise ValueError(f'Unknown generation job type: {job.get("job_type")}')
                _update_generation_job_file(job_file, job.get('job_index'), 'completed', product_id=product_id)
                success_count += 1
                if background_task_id:
                    increment_task_progress(
                        background_task_id,
                        succeeded=True,
                        current_step=f'已完成 {success_count}/{total}',
                    )
                print(f'Generation deferred batch progress: {idx}/{total} product_id={product_id} done')
            except Exception as e:
                _refresh_db_connection()
                _update_generation_job_file(
                    job_file, job.get('job_index'), 'failed',
                    product_id=product_id, error=str(e),
                )
                failed_count += 1
                if background_task_id:
                    increment_task_progress(
                        background_task_id,
                        succeeded=False,
                        current_step=f'完成 {success_count}，失败 {failed_count}/{total}: {str(e)[:120]}',
                    )
                print(f'Generation deferred batch progress: {idx}/{total} failed: {e}')
        if background_task_id and not stopped:
            mark_task_done(background_task_id, result_url='/products/')
    finally:
        _ACTIVE_LOCAL_JOB_FILES.discard(job_file_key)


def _run_deferred_direct_generation(job):
    _ensure_project_root_on_path()
    _refresh_db_connection()
    country = Country.objects.get(id=job['country_id'])
    preset = PromptPreset.objects.get(id=job['preset_id'], is_active=True)
    product = Product.objects.create(
        country=country,
        prompt_preset=preset,
        generation_mode='direct',
        created_by_id=job.get('user_id'),
        size_info='XS,S,M,L,XL,XXL,3XL,4XL',
        status='processing',
    )
    _run_preset_generation(product.id)
    return product.id


def _run_single_text_backfill(product_id):
    _refresh_db_connection()
    Product.objects.filter(id=product_id).update(status='text_processing', error_message='正在补全文本...')
    ok, err = _generate_text_with_retry(product_id)
    _refresh_db_connection()
    if ok:
        Product.objects.filter(id=product_id).update(status='completed', error_message='')
        return True
    product = Product.objects.only('title').get(id=product_id)
    if product.title.strip():
        Product.objects.filter(id=product_id).update(status='completed', error_message='')
        return True
    Product.objects.filter(id=product_id).update(status='text_pending', error_message=err)
    return False


def _run_text_backfill_batch(product_ids, max_workers=None, background_task_id=None):
    """后台补全文本（不调用 ComfyUI）"""
    from apps.dashboard.background_tasks import (
        increment_task_progress,
        mark_task_done,
        mark_task_running,
    )

    _ensure_project_root_on_path()
    _refresh_db_connection()
    success = 0
    failed = 0
    total = len(product_ids)
    if background_task_id:
        mark_task_running(background_task_id, current_step='任务已开始')
    if max_workers is None:
        max_workers = max(1, min(int(getattr(settings, 'TEXT_BACKFILL_CONCURRENCY', 4)), 8))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(_run_single_text_backfill, product_id): product_id
            for product_id in product_ids
        }
        for future in as_completed(future_map):
            product_id = future_map[future]
            try:
                ok = future.result()
            except Exception as exc:
                _refresh_db_connection()
                Product.objects.filter(id=product_id).update(
                    status='text_pending',
                    error_message=str(exc)[:500],
                )
                ok = False
            if ok:
                success += 1
                if background_task_id:
                    increment_task_progress(
                        background_task_id,
                        succeeded=True,
                        current_step=f'已完成 {success}/{total}',
                    )
            else:
                failed += 1
                if background_task_id:
                    increment_task_progress(
                        background_task_id,
                        succeeded=False,
                        current_step=f'完成 {success}，失败 {failed}/{total}',
                    )
            if (success + failed) % 5 == 0:
                print(f'  Text backfill progress: {success+failed}/{len(product_ids)}')
    if background_task_id:
        mark_task_done(background_task_id, result_url='/products/')
    print(f'Text backfill completed: success={success} failed={failed}')


def _build_pod_jobs(product_preset_pairs, available_models):
    presets = {
        preset.id: preset
        for preset in PrintDesignPreset.objects.filter(
            id__in=[print_preset_id for _, print_preset_id in product_preset_pairs]
        )
    }
    jobs = []
    for product_id, print_preset_id in product_preset_pairs:
        seed = product_id * 1000 + print_preset_id
        preset = presets.get(print_preset_id)
        candidate_models = _filter_models_for_print_preset(preset, available_models)
        if not candidate_models:
            candidate_models = available_models
            print(
                f'POD preset #{print_preset_id} has no available compatible model; '
                'falling back to all available POD models.'
            )
        model = select_pod_model(candidate_models, seed=seed)
        jobs.append((product_id, print_preset_id, model['key']))
    return jobs


def _blocked_model_keys_for_preset(preset):
    text_mode = getattr(preset, 'text_mode', 'no_text') or 'no_text'
    if text_mode not in {'text', 'mixed'}:
        return set()
    return set(PODModelBlock.objects.filter(
        applies_to='text',
    ).values_list('model_key', flat=True))


def _filter_models_for_print_preset(preset, available_models):
    compatible_keys = set(getattr(preset, 'compatible_models', []) or [])
    blocked_keys = _blocked_model_keys_for_preset(preset)
    return [
        model for model in available_models
        if (not compatible_keys or model['key'] in compatible_keys)
        and model['key'] not in blocked_keys
    ]


def _select_model_for_print_preset(print_preset_id, available_models, seed):
    preset = PrintDesignPreset.objects.filter(id=print_preset_id).first()
    candidate_models = _filter_models_for_print_preset(preset, available_models)
    if not candidate_models:
        candidate_models = available_models
        print(
            f'POD preset #{print_preset_id} has no available compatible model; '
            'falling back to all available POD models.'
        )
    return select_pod_model(candidate_models, seed=seed)


def _build_deferred_pod_jobs(
    print_preset_ids,
    count,
    country_id,
    template_id,
    user_id,
    available_models,
):
    jobs = []
    job_index = 1
    for print_preset_id in print_preset_ids:
        for copy_index in range(count):
            seed = country_id * 1000000 + template_id * 10000 + print_preset_id * 100 + copy_index
            model = _select_model_for_print_preset(print_preset_id, available_models, seed=seed)
            jobs.append({
                'job_index': job_index,
                'country_id': country_id,
                'template_id': template_id,
                'print_preset_id': print_preset_id,
                'user_id': user_id,
                'pod_model_key': model['key'],
                'seed': seed,
                'status': 'pending',
            })
            job_index += 1
    return jobs


def _prepare_pod_jobs_for_execution(jobs):
    model_order = [model['key'] for model in sorted(POD_MODEL_POOL, key=lambda m: (m.get('sort_order', 999), m['key']))]
    if jobs and isinstance(jobs[0], dict):
        order = {key: idx for idx, key in enumerate(model_order)}
        return sorted(jobs, key=lambda job: (order.get(job.get('pod_model_key', ''), 999), job.get('job_index', 0)))
    return group_jobs_by_pod_model(jobs, model_order=model_order)


def _save_pod_job_batch(jobs):
    batch_dir = PROJECT_ROOT / 'src' / 'reports' / 'pod_jobs'
    batch_dir.mkdir(parents=True, exist_ok=True)
    batch_path = batch_dir / f'pod_batch_{int(time.time())}_{random.randint(1000, 9999)}.json'
    batch_path.write_text(json.dumps({'job_type': 'pod', 'jobs': jobs}, ensure_ascii=False, indent=2), encoding='utf-8')
    return str(batch_path)


def _update_pod_job_file(job_file, job_index, status, product_id=None, error=''):
    if not job_file:
        return
    try:
        path = Path(job_file)
        data = _read_generation_job_file(path)
        for job in data.get('jobs', []):
            if job.get('job_index') == job_index:
                if status == 'stopped' and (job.get('status') or 'pending') in {'completed', 'failed'}:
                    break
                job['status'] = status
                if product_id:
                    job['product_id'] = product_id
                if error:
                    job['error'] = error[:500]
                break
        _write_generation_job_file(path, data)
    except Exception as exc:
        print(f'POD job file update failed: {exc}')


def _run_deferred_pod_generation_batch(jobs, job_file='', background_task_id=None):
    from apps.dashboard.background_tasks import (
        increment_task_progress,
        mark_task_done,
        mark_task_running,
        mark_task_stopped,
    )

    jobs = _prepare_pod_jobs_for_execution(jobs)
    if not job_file:
        job_file = _save_pod_job_batch(jobs)
    job_file_key = str(Path(job_file).resolve())
    _ACTIVE_LOCAL_JOB_FILES.add(job_file_key)
    if background_task_id:
        mark_task_running(background_task_id, current_step='任务已开始')
    stopped = False
    success_count = 0
    failed_count = 0
    try:
        total = len(jobs)
        for idx, job in enumerate(jobs, start=1):
            if _local_generation_stop_requested(job_file):
                _update_pod_job_file(job_file, job.get('job_index'), 'stopped')
                stopped = True
                if background_task_id:
                    mark_task_stopped(background_task_id)
                continue
            try:
                _update_pod_job_file(job_file, job.get('job_index'), 'running')
                product_id = _run_deferred_pod_generation(job)
                _update_pod_job_file(job_file, job.get('job_index'), 'completed', product_id=product_id)
                success_count += 1
                if background_task_id:
                    increment_task_progress(
                        background_task_id,
                        succeeded=True,
                        current_step=f'已完成 {success_count}/{total}',
                    )
                print(f'POD deferred batch progress: {idx}/{total} product_id={product_id} done')
            except Exception as e:
                _refresh_db_connection()
                _update_pod_job_file(job_file, job.get('job_index'), 'failed', error=str(e))
                failed_count += 1
                if background_task_id:
                    increment_task_progress(
                        background_task_id,
                        succeeded=False,
                        current_step=f'完成 {success_count}，失败 {failed_count}/{total}: {str(e)[:120]}',
                    )
                print(f'POD deferred batch progress: {idx}/{total} failed: {e}')
        if background_task_id and not stopped:
            mark_task_done(background_task_id, result_url='/products/')
    finally:
        _ACTIVE_LOCAL_JOB_FILES.discard(job_file_key)


def _run_deferred_pod_generation(job):
    _ensure_project_root_on_path()
    _refresh_db_connection()
    country = Country.objects.get(id=job['country_id'])
    template = TShirtTemplate.objects.get(id=job['template_id'])
    pp = PrintDesignPreset.objects.get(id=job['print_preset_id'])

    if not template or not template.is_pod_template:
        raise ValueError('No POD template')
    if not all([template.print_area_x is not None, template.print_area_y is not None,
                template.print_area_width, template.print_area_height]):
        raise ValueError('Template missing print area')

    base_seed = int(job.get('seed') or random.randint(1, 999999999))
    provider = ComfyUIProvider()
    pod_model = get_pod_model_by_key(job.get('pod_model_key'))
    if not pod_model:
        available_models = provider.get_available_pod_models()
        pod_model = select_pod_model(available_models, seed=base_seed)

    from apps.generation.print_variants import build_random_print_prompt
    from apps.generation.pod_text import prepare_print_images_for_pod
    positive, negative, meta = build_random_print_prompt(pp, seed=base_seed)

    t0 = time.time()
    result = provider.generate_print_design(positive, params={
        'seed': base_seed, 'negative_prompt': negative, 'pod_model': pod_model,
    })
    _refresh_db_connection()
    if not result.images:
        raise RuntimeError('Print design generation returned no image')
    print_image = result.images[0]
    t1 = time.time()

    transparent = None
    transparent = None
    display_print_image = print_image
    try:
        display_print_image, transparent = prepare_print_images_for_pod(provider, print_image, meta.get('text_phrase') or '')
        _refresh_db_connection()
    except Exception as e:
        display_print_image = print_image
        print(f'  RMBG separate pass failed (will use in-composite RMBG): {e}')
    t2 = time.time()

    template_img = load_pil_image(template, 'image')
    if transparent:
        composite_result = provider.composite_pod_image_from_transparent(
            template_img, transparent,
            x=template.print_area_x, y=template.print_area_y,
            width=template.print_area_width, height=template.print_area_height,
            scale=float(getattr(settings, 'POD_PRINT_SCALE', 1.15)),
        )
    else:
        composite_result = provider.composite_pod_image(
            template_img, display_print_image,
            x=template.print_area_x, y=template.print_area_y,
            width=template.print_area_width, height=template.print_area_height,
            scale=float(getattr(settings, 'POD_PRINT_SCALE', 1.15)),
        )
    _refresh_db_connection()
    if not composite_result or not composite_result.images:
        raise RuntimeError('Composite returned no image')
    final_image = composite_result.images[0]
    t3 = time.time()

    product = Product.objects.create(
        country=country,
        generation_mode='pod',
        template=template,
        created_by_id=job.get('user_id'),
        size_info='XS,S,M,L,XL,XXL,3XL,4XL',
        status='processing',
        seed=base_seed,
    )
    print_design = PrintDesign.objects.create(
        preset=pp, shirt_color=pp.shirt_color,
        prompt=positive, negative_prompt=negative,
        variation_metadata={**meta, 'pod_model_key': pod_model.get('key'), 'pod_model_name': pod_model.get('name')},
        seed=base_seed,
    )

    buf = io.BytesIO()
    print_image.save(buf, format='PNG')
    buf.seek(0)
    print_design.raw_image.save(f'p{product.id}_print.png', ContentFile(buf.getvalue()), save=True)

    if transparent:
        buf2 = io.BytesIO()
        transparent.save(buf2, format='PNG')
        buf2.seek(0)
        print_design.transparent_image.save(f'p{product.id}_print_trans.png', ContentFile(buf2.getvalue()), save=True)
        if easyimage_configured():
            try:
                result = upload_image_bytes(buf2.getvalue(), f'p{product.id}_print_trans.png', 'image/png')
                _refresh_db_connection()
                print_design.transparent_image_url = result.url
                print_design.transparent_image_delete_url = result.delete_url
                print_design.save(update_fields=['transparent_image_url', 'transparent_image_delete_url'])
            except Exception as e:
                print(f'  EasyImage upload transparent failed: {e}')

    product.print_design = print_design
    product.save(update_fields=['print_design'])

    buf3 = io.BytesIO()
    final_image.save(buf3, format='JPEG', quality=92)
    buf3.seek(0)
    sku = ProductSKU.objects.create(product=product)
    sku.mockup_image.save(f'p{product.id}_pod.jpg', ContentFile(buf3.getvalue()), save=True)
    if easyimage_configured():
        try:
            result = upload_image_bytes(buf3.getvalue(), f'p{product.id}_pod.jpg', 'image/jpeg')
            _refresh_db_connection()
            sku.mockup_image_url = result.url
            sku.mockup_image_delete_url = result.delete_url
            sku.save(update_fields=['mockup_image_url', 'mockup_image_delete_url'])
        except Exception as e:
            print(f'  EasyImage upload POD SKU failed: {e}')

    t4 = time.time()
    Product.objects.filter(id=product.id).update(status='text_processing', seed=base_seed, error_message='等待生成标题和描述...')
    print(f'POD#{product.id} print_gen={t1-t0:.1f}s rmbg={t2-t1:.1f}s composite={t3-t2:.1f}s db_save={t4-t3:.1f}s text_started')
    _run_pod_text_completion(product.id, base_seed)
    return product.id


def _run_pod_generation_batch(jobs, max_workers=None, batch_sleep=None):
    """POD 批量生成 — 小并发执行，并发数控制 ComfyUI 压力"""
    if max_workers is None:
        max_workers = max(1, min(int(getattr(settings, 'POD_BATCH_CONCURRENCY', 2)), 8))
    if batch_sleep is None:
        batch_sleep = getattr(settings, 'POD_BATCH_SLEEP', 0)

    jobs = _prepare_pod_jobs_for_execution(jobs)
    _refresh_db_connection()
    # Heavy GGUF/text-encoder models should run serially to avoid repeated model
    # swaps and VRAM spikes.
    max_workers = 1
    total = len(jobs)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(_run_pod_generation, product_id, print_preset_id, pod_model_key): (idx, product_id)
            for idx, (product_id, print_preset_id, pod_model_key) in enumerate(
                [(job[0], job[1], job[2] if len(job) >= 3 else '') for job in jobs],
                start=1,
            )
        }
        for future in as_completed(future_map):
            idx, product_id = future_map[future]
            try:
                future.result()
                _refresh_db_connection()
                print(f'POD batch progress: {idx}/{total} product_id={product_id} done')
            except Exception as e:
                _refresh_db_connection()
                Product.objects.filter(id=product_id).update(
                    status='failed', error_message=str(e)[:500])
                print(f'POD batch progress: {idx}/{total} product_id={product_id} failed: {e}')
            if batch_sleep and batch_sleep > 0:
                time.sleep(batch_sleep)


def _run_pod_generation(product_id, print_preset_id, pod_model_key=''):
    """POD 模式: 生成印花 → 去背景 → 合成到模板 → 保存 SKU"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    _refresh_db_connection()
    product = Product.objects.select_related('template', 'country').get(id=product_id)
    pp = PrintDesignPreset.objects.get(id=print_preset_id)
    Product.objects.filter(id=product_id).update(status='processing', error_message='')
    template = product.template

    if not template or not template.is_pod_template:
        Product.objects.filter(id=product_id).update(status='failed', error_message='No POD template')
        return
    if not all([template.print_area_x is not None, template.print_area_y is not None,
                template.print_area_width, template.print_area_height]):
        Product.objects.filter(id=product_id).update(status='failed', error_message='Template missing print area')
        return

    rng = random.Random(product_id * 1000 + print_preset_id)
    base_seed = rng.randint(1, 999999999)
    provider = ComfyUIProvider()
    pod_model = get_pod_model_by_key(pod_model_key)
    if not pod_model:
        available_models = provider.get_available_pod_models()
        pod_model = select_pod_model(available_models, seed=product_id * 1000 + print_preset_id)

    # Step 1: 生成随机印花 prompt
    from apps.generation.print_variants import build_random_print_prompt
    from apps.generation.pod_text import prepare_print_images_for_pod
    positive, negative, meta = build_random_print_prompt(pp, seed=base_seed)

    print(f'\n{"="*60}')
    print(f'POD Product#{product_id} | PrintPreset: {pp.name} | Seed: {base_seed}')
    print(f'POD Model: {pod_model.get("key")} | {pod_model.get("name")}')
    print(f'Variation: {meta["palette"]} | {meta["composition"]} | {meta["elements"]}')
    print(f'{"="*60}')

    # Step 2: ComfyUI 生成印花
    t0 = time.time()
    try:
        result = provider.generate_print_design(positive, params={
            'seed': base_seed, 'negative_prompt': negative, 'pod_model': pod_model,
        })
        _refresh_db_connection()
        if not result.images:
            Product.objects.filter(id=product_id).update(status='failed', error_message='Print design generation returned no image')
            return
        print_image = result.images[0]
    except Exception as e:
        _refresh_db_connection()
        Product.objects.filter(id=product_id).update(status='failed', error_message=f'Print gen failed: {str(e)[:200]}')
        return
    t1 = time.time()

    # Step 3: 保存原始印花
    buf = io.BytesIO()
    print_image.save(buf, format='PNG')
    buf.seek(0)
    print_design = PrintDesign.objects.create(
        preset=pp, shirt_color=pp.shirt_color,
        prompt=positive, negative_prompt=negative,
        variation_metadata={**meta, 'pod_model_key': pod_model.get('key'), 'pod_model_name': pod_model.get('name')},
        seed=base_seed,
    )
    print_design.raw_image.save(f'p{product_id}_print.png', ContentFile(buf.getvalue()), save=True)
    product.print_design = print_design
    product.save()

    # Step 4: 保存透明印花（尝试单独去背景，失败不阻塞）
    transparent = None
    try:
        display_print_image, transparent = prepare_print_images_for_pod(provider, print_image, meta.get('text_phrase') or '')
        _refresh_db_connection()
        if transparent:
            buf2 = io.BytesIO()
            transparent.save(buf2, format='PNG')
            buf2.seek(0)
            print_design.transparent_image.save(f'p{product_id}_print_trans.png', ContentFile(buf2.getvalue()), save=True)
            if easyimage_configured():
                try:
                    result = upload_image_bytes(buf2.getvalue(), f'p{product_id}_print_trans.png', 'image/png')
                    _refresh_db_connection()
                    print_design.transparent_image_url = result.url
                    print_design.transparent_image_delete_url = result.delete_url
                    print_design.save(update_fields=['transparent_image_url', 'transparent_image_delete_url'])
                except Exception as e:
                    print(f'  EasyImage upload transparent failed: {e}')
    except Exception as e:
        print(f'  RMBG separate pass failed (will use in-composite RMBG): {e}')
    t2 = time.time()

    # Step 5: 合成到模板
    # 如果透明图可用，直接用透明图合成（避免重复 RMBG）；否则走旧流程
    try:
        template_img = load_pil_image(template, 'image')
        if transparent:
            composite_result = provider.composite_pod_image_from_transparent(
                template_img, transparent,
                x=template.print_area_x, y=template.print_area_y,
                width=template.print_area_width, height=template.print_area_height,
                scale=float(getattr(settings, 'POD_PRINT_SCALE', 1.15)),
            )
        else:
            composite_result = provider.composite_pod_image(
                template_img, display_print_image,
                x=template.print_area_x, y=template.print_area_y,
                width=template.print_area_width, height=template.print_area_height,
                scale=float(getattr(settings, 'POD_PRINT_SCALE', 1.15)),
            )
        _refresh_db_connection()
        if not composite_result or not composite_result.images:
            Product.objects.filter(id=product_id).update(status='failed', error_message='Composite returned no image')
            return
        final_image = composite_result.images[0]
    except Exception as e:
        _refresh_db_connection()
        Product.objects.filter(id=product_id).update(status='failed', error_message=f'Composite failed: {str(e)[:300]}')
        return
    t3 = time.time()

    # Step 6: 保存最终 SKU
    ProductSKU.objects.filter(product_id=product_id).delete()
    buf3 = io.BytesIO()
    final_image.save(buf3, format='JPEG', quality=92)
    buf3.seek(0)
    sku = ProductSKU.objects.create(product=product)
    sku.mockup_image.save(f'p{product_id}_pod.jpg', ContentFile(buf3.getvalue()), save=True)
    if easyimage_configured():
        try:
            result = upload_image_bytes(buf3.getvalue(), f'p{product_id}_pod.jpg', 'image/jpeg')
            _refresh_db_connection()
            sku.mockup_image_url = result.url
            sku.mockup_image_delete_url = result.delete_url
            sku.save(update_fields=['mockup_image_url', 'mockup_image_delete_url'])
        except Exception as e:
            print(f'  EasyImage upload POD SKU failed: {e}')

    t4 = time.time()
    print(f'POD#{product_id} print_gen={t1-t0:.1f}s rmbg={t2-t1:.1f}s composite={t3-t2:.1f}s save={t4-t3:.1f}s text_started')

    # Step 7: Generate title/description serially to avoid hundreds of DB-using
    # text threads piling up during large POD batches.
    _run_pod_text_completion(product_id, base_seed)


def _run_source_image_text_generation(product_id):
    """source_image 产品文案生成 + 状态更新"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        _generate_text_v2(product_id)
        Product.objects.filter(id=product_id).update(status='completed', error_message='')
    except Exception as e:
        import traceback
        Product.objects.filter(id=product_id).update(status='text_pending', error_message=str(e)[:500])
        print(f'Source image text gen failed for {product_id}: {e}\n{traceback.format_exc()}')


def _build_deferred_source_image_jobs(asset_ids, country_id, user_id):
    jobs = []
    for job_index, asset_id in enumerate(asset_ids, start=1):
        jobs.append({
            'job_index': job_index,
            'job_type': 'source_image',
            'country_id': country_id,
            'asset_id': asset_id,
            'user_id': user_id,
            'status': 'pending',
        })
    return jobs


def _run_deferred_source_image_generation(job):
    _ensure_project_root_on_path()
    _refresh_db_connection()
    country = Country.objects.get(id=job['country_id'])
    asset = ImageAsset.objects.get(id=job['asset_id'], is_active=True)
    if asset.created_product:
        return asset.created_product_id

    product = Product.objects.create(
        country=country,
        generation_mode='source_image',
        created_by_id=job.get('user_id'),
        size_info='XS,S,M,L,XL,XXL,3XL,4XL',
        status='processing',
    )
    sku_name = 'Black' if asset.color == 'black' else 'White'
    sku = ProductSKU.objects.create(product=product, sku_name=sku_name)

    with asset.image.open('rb') as image_file:
        data = image_file.read()
    sku.mockup_image.save(f'asset_{asset.id}_{asset.original_filename}', ContentFile(data), save=True)
    result = upload_file_bytes_to_easyimage(data, f'asset_{asset.id}_{asset.original_filename}', 'image/jpeg')
    _refresh_db_connection()
    if result:
        sku.mockup_image_url = result.url
        sku.mockup_image_delete_url = result.delete_url
        sku.save(update_fields=['mockup_image_url', 'mockup_image_delete_url'])

    asset.created_product = product
    asset.save(update_fields=['created_product'])
    _run_source_image_text_generation(product.id)
    return product.id


def _summarize_pod_print_for_text(print_design) -> str:
    """从 PrintDesign 提取干净的描述用于文案生成"""
    if not print_design:
        return 'stylish print design'
    parts = []
    meta = print_design.variation_metadata or {}
    if meta.get('theme'):
        parts.append(meta['theme'])
    if meta.get('style'):
        parts.append(meta['style'])
    if meta.get('elements'):
        parts.append(meta['elements'])
    if meta.get('palette'):
        parts.append(meta['palette'])
    if not parts:
        # Fallback: first 150 chars of prompt (excluding system constraints)
        prompt = print_design.prompt or ''
        parts.append(prompt[:200])
    return ', '.join(parts)


def _clean_generated_title(text: str) -> str:
    """清洗 AI 生成的标题 — 去掉 Markdown 标记和前导标签"""
    if not text:
        return ''
    text = text.replace('**', '').replace('__', '')
    text = re.sub(r'^\s*(Title|标题|Judul)\s*[:：]\s*', '', text, flags=re.IGNORECASE)
    text = text.strip().strip('"''"')
    text = re.sub(r'\s+', ' ', text)
    return text.strip() or 'Trendy Graphic T-Shirt'


def _clean_generated_description(text: str) -> str:
    """清洗 AI 生成的描述"""
    if not text:
        return ''
    text = text.replace('**', '').replace('__', '')
    return text.strip()


def _generate_text_v2(product_id):
    """用 DeepSeek 生成商品标题和描述"""
    _ensure_project_root_on_path()
    from apps.generation.deepseek import DeepSeekProvider
    from ai.prompts.loader import build_text_prompt
    product = Product.objects.select_related(
        'country', 'category', 'prompt_preset',
        'print_design', 'print_design__preset',
    ).get(id=product_id)
    language_map = {'ID': 'id', 'TH': 'th'}
    language = language_map.get(product.country.code, 'id')
    # POD mode uses print_design summary, direct mode uses prompt_preset/category
    if product.generation_mode == 'source_image':
        asset = product.source_assets.first()
        color_name = 'black' if (asset and asset.color == 'black') else 'white'
        desc = f'{color_name} t-shirt with trendy graphic print'
    elif product.generation_mode == 'pod' and product.print_design:
        desc = _summarize_pod_print_for_text(product.print_design)
    elif product.prompt_preset:
        desc = product.prompt_preset.content[:100]
    elif product.category and product.category.print_prompt:
        desc = product.category.print_prompt[:100]
    else:
        desc = 'stylish print design'
    prompt = build_text_prompt(language=language, print_description=desc)
    provider = DeepSeekProvider()
    result = provider.generate_text(prompt, language=language)
    product.title = _clean_generated_title(result.title)
    product.description = _clean_generated_description(result.description)
    product.save()

# ============================================================
# Image Asset Library — 图片素材库
# ============================================================
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp'}

@staff_required
def image_asset_list(request):
    color = request.GET.get('color', '')
    assets = ImageAsset.objects.filter(is_active=True).order_by('-created_at')
    if color in ('black', 'white'):
        assets = assets.filter(color=color)
    return render(request, 'dashboard/image_asset_list.html', {
        'assets': assets, 'selected_color': color, 'countries': Country.objects.all(),
    })

@staff_required
def image_asset_upload(request):
    if request.method == 'POST':
        images = request.FILES.getlist('images')
        color = request.POST.get('color', 'white')
        if not images:
            messages.error(request, '请选择图片文件或文件夹')
            return redirect('image_asset_upload')

        imported, skipped_non_image, skipped_dup = 0, 0, 0
        seen_hashes = set()

        for f in images:
            if not f.size:
                continue
            ext = Path(f.name).suffix.lower()
            if ext not in IMAGE_EXTENSIONS:
                skipped_non_image += 1
                continue

            # SHA256 content-based dedup
            import hashlib
            data = f.read()
            file_hash = hashlib.sha256(data).hexdigest()
            f.seek(0)

            # Same-batch dedup
            hash_key = (file_hash, color)
            if hash_key in seen_hashes:
                skipped_dup += 1
                continue
            seen_hashes.add(hash_key)

            # Cross-batch dedup
            if ImageAsset.objects.filter(file_hash=file_hash, color=color).exists():
                skipped_dup += 1
                continue

            orig_name = Path(f.name).name
            src_folder = str(Path(f.name).parent) if '/' in f.name or '\\' in f.name else ''

            ImageAsset.objects.create(
                image=f, color=color,
                original_filename=orig_name,
                source_folder=src_folder,
                file_hash=file_hash,
            )
            imported += 1
            # Upload to EasyImage
            if easyimage_configured():
                try:
                    result = upload_image_bytes(data, orig_name, f.content_type or 'image/jpeg')
                    asset = ImageAsset.objects.filter(file_hash=file_hash, color=color).first()
                    if asset:
                        asset.image_url = result.url
                        asset.image_delete_url = result.delete_url
                        asset.save(update_fields=['image_url', 'image_delete_url'])
                except Exception as e:
                    print(f'EasyImage upload asset failed: {e}')

        messages.success(request,
            f'已导入 {imported} 张，跳过 {skipped_dup} 个重复图片，跳过 {skipped_non_image} 个非图片文件')
        return redirect('image_asset_list')

    return render(request, 'dashboard/image_asset_upload.html', {})

@staff_required
def image_asset_create_products(request):
    if request.method != 'POST':
        return redirect('image_asset_list')

    ids = request.POST.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    country_code = request.POST.get('country', '')
    if not ids:
        messages.error(request, '请先选择素材')
        return redirect('image_asset_list')
    if not country_code:
        messages.error(request, '请选择国家')
        return redirect('image_asset_list')

    try:
        country = Country.objects.get(code=country_code)
    except Country.DoesNotExist:
        messages.error(request, '无效的国家代码')
        return redirect('image_asset_list')

    selected_asset_ids = []
    skipped = 0
    for aid in ids:
        try:
            asset = ImageAsset.objects.get(id=aid, is_active=True)
        except ImageAsset.DoesNotExist:
            continue
        if asset.created_product:
            skipped += 1
            continue
        selected_asset_ids.append(asset.id)

    if not selected_asset_ids:
        messages.info(request, f'没有可创建的素材，跳过 {skipped} 个已生成素材')
        return redirect('image_asset_list')

    jobs = _build_deferred_source_image_jobs(
        asset_ids=selected_asset_ids,
        country_id=country.id,
        user_id=request.user.id if request.user.is_authenticated else None,
    )
    job_file = _save_generation_job_batch(jobs, prefix='source_image')
    from apps.dashboard.background_tasks import create_background_task
    from apps.dashboard.models import BackgroundTask

    background_task = create_background_task(
        task_type=BackgroundTask.TYPE_PRODUCT_GENERATION,
        title=f'素材图生成 {len(jobs)} 个产品',
        total=len(jobs),
        created_by=request.user,
        metadata={'job_file': job_file, 'mode': 'source_image'},
    )
    enqueue_deferred_generation_batch(jobs, job_file, background_task.id)

    messages.success(request, f'已创建 {len(jobs)} 个素材图本地生成任务，跳过 {skipped} 个已生成素材。')
    return redirect('product_list')

@staff_required
def image_asset_delete(request, aid):
    asset = get_object_or_404(ImageAsset, id=aid)
    # Delete EasyImage image if not used by any product
    if asset.image_delete_url and not asset.created_product:
        from apps.storage.easyimage import delete_image
        delete_image(asset.image_delete_url)
    asset.is_active = False
    asset.save()
    messages.success(request, f'已停用「{asset.original_filename}」')
    return redirect('image_asset_list')

@staff_required
def image_asset_batch_delete(request):
    ids = request.GET.getlist('ids')
    ids = [int(i) for i in ids if i.isdigit()]
    if ids:
        from apps.storage.easyimage import delete_image
        for asset in ImageAsset.objects.filter(id__in=ids):
            if asset.image_delete_url and not asset.created_product:
                delete_image(asset.image_delete_url)
        ImageAsset.objects.filter(id__in=ids).update(is_active=False)
        messages.success(request, f'已停用 {len(ids)} 个素材')
    return redirect('image_asset_list')


# Import at bottom to avoid circular
from apps.generation.comfyui import ComfyUIProvider
from apps.storage.easyimage import is_configured as easyimage_configured, upload_image_bytes
from apps.storage.image_helpers import load_pil_image, save_image_to_easyimage, upload_file_bytes_to_easyimage
