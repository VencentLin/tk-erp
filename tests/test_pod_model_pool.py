from apps.generation.comfyui import ComfyUIProvider
from apps.generation.pod_models import (
    POD_MODEL_POOL,
    filter_available_pod_models,
    group_jobs_by_pod_model,
    select_pod_model,
)
from apps.dashboard.views import _build_pod_jobs, _prepare_pod_jobs_for_execution


class CapturingProvider(ComfyUIProvider):
    def __init__(self):
        super().__init__(base_url='http://testserver')
        self.workflow = None

    def _queue_prompt(self, workflow):
        self.workflow = workflow
        raise RuntimeError('stop after workflow build')

    def _wait_for_result(self, prompt_id, poll_interval=2.0, max_wait=300.0):
        raise AssertionError('should not wait in workflow tests')

    def get_available_unets(self, node_type='UnetLoaderGGUF'):
        return ['z_image_turbo-Q4_K_S.gguf', 'flux-2-klein-4b-Q4_K_M.gguf']

    def get_available_clips(self, node_type='CLIPLoaderGGUF'):
        return ['Qwen3-4B-Q4_K_M.gguf']

    def get_available_vaes(self):
        return ['ae.safetensors', 'flux2-vae.safetensors']

    def get_available_loras(self):
        return [
            'LogoRedmondV2-Logo-LogoRedmAF.safetensors',
            '[ZImage.Turbo]Logo_Redmond.safetensors',
            'pixel-art-lora-FLUX2-klein-4B-pytorch_lora_weights.comfyui.safetensors',
        ]


def _class_types(workflow):
    return {node['class_type'] for node in workflow.values()}


def _node_with_class(workflow, class_type):
    return next(node for node in workflow.values() if node['class_type'] == class_type)


def test_model_pool_contains_enabled_sdxl_zimage_and_flux_models():
    keys = {model['key'] for model in POD_MODEL_POOL if model.get('enabled')}

    assert {'sdxl_logo_redmond', 'sdxl_vector_sticker', 'zimage_logo_redmond', 'flux_pixel_art'} <= keys
    assert 'flux_tshirt_redmond' not in keys


def test_flux_klein_9b_lora_is_not_enabled_with_4b_base():
    model = next(model for model in POD_MODEL_POOL if model['key'] == 'flux_tshirt_redmond')

    assert model['enabled'] is False
    assert model['compatible_base'] == 'FLUX.2-Klein-9B'
    assert '4B' in model['disabled_reason']


def test_select_pod_model_is_stable_for_same_seed_and_uses_available_models():
    available = [
        {'key': 'sdxl_logo_redmond', 'weight': 1},
        {'key': 'zimage_logo_redmond', 'weight': 1},
        {'key': 'flux_pixel_art', 'weight': 1},
    ]

    first = select_pod_model(available, seed=12345)
    second = select_pod_model(available, seed=12345)

    assert first == second
    assert first['key'] in {'sdxl_logo_redmond', 'zimage_logo_redmond', 'flux_pixel_art'}


def test_filter_available_pod_models_checks_required_assets():
    available = filter_available_pod_models(
        [
            {'key': 'ok_sdxl', 'workflow': 'sdxl', 'checkpoint': 'base.safetensors', 'lora': 'a.safetensors', 'enabled': True},
            {'key': 'missing_lora', 'workflow': 'sdxl', 'checkpoint': 'base.safetensors', 'lora': 'missing.safetensors', 'enabled': True},
            {'key': 'ok_gguf', 'workflow': 'zimage_gguf', 'unet': 'z.gguf', 'clip': 'qwen.gguf', 'vae': 'ae.safetensors', 'lora': 'z.safetensors', 'enabled': True},
        ],
        checkpoints={'base.safetensors'},
        loras={'a.safetensors', 'z.safetensors'},
        unets={'z.gguf'},
        clips={'qwen.gguf'},
        vaes={'ae.safetensors'},
    )

    assert [model['key'] for model in available] == ['ok_sdxl', 'ok_gguf']


def test_group_jobs_by_pod_model_keeps_same_model_jobs_contiguous():
    jobs = [
        (1, 10, 'zimage_logo_redmond'),
        (2, 10, 'sdxl_logo_redmond'),
        (3, 10, 'zimage_logo_redmond'),
        (4, 10, 'flux_pixel_art'),
        (5, 10, 'sdxl_logo_redmond'),
    ]

    grouped = group_jobs_by_pod_model(jobs, model_order=['sdxl_logo_redmond', 'zimage_logo_redmond', 'flux_pixel_art'])

    assert grouped == [
        (2, 10, 'sdxl_logo_redmond'),
        (5, 10, 'sdxl_logo_redmond'),
        (1, 10, 'zimage_logo_redmond'),
        (3, 10, 'zimage_logo_redmond'),
        (4, 10, 'flux_pixel_art'),
    ]


def test_build_pod_jobs_assigns_stable_model_keys(db):
    jobs = _build_pod_jobs(
        product_preset_pairs=[(1, 10), (2, 10), (3, 11)],
        available_models=[
            {'key': 'sdxl_logo_redmond', 'weight': 1, 'sort_order': 10},
            {'key': 'zimage_logo_redmond', 'weight': 1, 'sort_order': 20},
        ],
    )

    assert len(jobs) == 3
    assert all(len(job) == 3 for job in jobs)
    assert {job[2] for job in jobs} <= {'sdxl_logo_redmond', 'zimage_logo_redmond'}
    assert jobs == _build_pod_jobs(
        product_preset_pairs=[(1, 10), (2, 10), (3, 11)],
        available_models=[
            {'key': 'sdxl_logo_redmond', 'weight': 1, 'sort_order': 10},
            {'key': 'zimage_logo_redmond', 'weight': 1, 'sort_order': 20},
        ],
    )


def test_prepare_pod_jobs_groups_same_model_keys_for_execution():
    jobs = [(1, 10, 'zimage_logo_redmond'), (2, 10, 'sdxl_logo_redmond'), (3, 10, 'zimage_logo_redmond')]

    prepared = _prepare_pod_jobs_for_execution(jobs)

    assert prepared == [(2, 10, 'sdxl_logo_redmond'), (1, 10, 'zimage_logo_redmond'), (3, 10, 'zimage_logo_redmond')]


def test_build_pod_jobs_filters_models_by_preset_compatibility(db):
    from apps.categories.models import PrintDesignPreset

    preset = PrintDesignPreset.objects.create(
        name='Text Prompt',
        slug='text-prompt',
        content='print-ready chest graphic with TEXT: "STAY WILD"',
        text_mode='text',
        compatible_models=['sdxl_logo_redmond'],
    )

    jobs = _build_pod_jobs(
        product_preset_pairs=[(1, preset.id), (2, preset.id)],
        available_models=[
            {'key': 'sdxl_logo_redmond', 'weight': 1, 'sort_order': 10},
            {'key': 'flux_pixel_art', 'weight': 1, 'sort_order': 20},
        ],
    )

    assert jobs == [(1, preset.id, 'sdxl_logo_redmond'), (2, preset.id, 'sdxl_logo_redmond')]


def test_text_model_blocklist_excludes_model_for_text_prompts(db):
    from apps.categories.models import PrintDesignPreset, PODModelBlock

    preset = PrintDesignPreset.objects.create(
        name='Blocked Text Prompt',
        slug='blocked-text-prompt',
        content='print-ready chest graphic with TEXT: "STAY WILD"',
        text_mode='text',
    )
    PODModelBlock.objects.create(
        model_key='flux_pixel_art',
        applies_to='text',
        reason='wrong generated text',
    )

    jobs = _build_pod_jobs(
        product_preset_pairs=[(1, preset.id), (2, preset.id), (3, preset.id)],
        available_models=[
            {'key': 'flux_pixel_art', 'weight': 999, 'sort_order': 10},
            {'key': 'sdxl_logo_redmond', 'weight': 1, 'sort_order': 20},
        ],
    )

    assert jobs == [
        (1, preset.id, 'sdxl_logo_redmond'),
        (2, preset.id, 'sdxl_logo_redmond'),
        (3, preset.id, 'sdxl_logo_redmond'),
    ]


def test_text_model_blocklist_does_not_exclude_model_for_no_text_prompts(db):
    from apps.categories.models import PrintDesignPreset, PODModelBlock

    preset = PrintDesignPreset.objects.create(
        name='No Text Prompt',
        slug='no-text-prompt',
        content='print-ready chest graphic, no lettering',
        text_mode='no_text',
    )
    PODModelBlock.objects.create(
        model_key='flux_pixel_art',
        applies_to='text',
        reason='wrong generated text',
    )

    jobs = _build_pod_jobs(
        product_preset_pairs=[(1, preset.id)],
        available_models=[
            {'key': 'flux_pixel_art', 'weight': 1, 'sort_order': 10},
        ],
    )

    assert jobs == [(1, preset.id, 'flux_pixel_art')]


def test_build_pod_jobs_falls_back_when_preset_has_no_compatible_available_model(db):
    from apps.categories.models import PrintDesignPreset

    preset = PrintDesignPreset.objects.create(
        name='Missing Model Prompt',
        slug='missing-model-prompt',
        content='print-ready chest graphic',
        compatible_models=['zimage_logo_redmond'],
    )

    jobs = _build_pod_jobs(
        product_preset_pairs=[(1, preset.id)],
        available_models=[
            {'key': 'sdxl_logo_redmond', 'weight': 1, 'sort_order': 10},
        ],
    )

    assert jobs == [(1, preset.id, 'sdxl_logo_redmond')]


def test_build_deferred_pod_jobs_does_not_require_product_rows(db):
    from apps.categories.models import PrintDesignPreset
    from apps.core.models import Country
    from apps.dashboard.views import _build_deferred_pod_jobs
    from apps.products.models import Product
    from apps.templates_app.models import TShirtTemplate

    country = Country.objects.create(code='DX', name='Deferred')
    template = TShirtTemplate.objects.create(
        name='Deferred Template',
        color='black',
        is_active=True,
        is_pod_template=True,
        print_area_x=10,
        print_area_y=20,
        print_area_width=200,
        print_area_height=220,
    )
    preset = PrintDesignPreset.objects.create(
        name='Deferred Print',
        slug='deferred-print',
        content='print-ready chest graphic',
    )

    jobs = _build_deferred_pod_jobs(
        print_preset_ids=[preset.id],
        count=3,
        country_id=country.id,
        template_id=template.id,
        user_id=None,
        available_models=[
            {'key': 'sdxl_logo_redmond', 'weight': 1, 'sort_order': 10},
        ],
    )

    assert Product.objects.count() == 0
    assert len(jobs) == 3
    assert all(job['print_preset_id'] == preset.id for job in jobs)
    assert all(job['pod_model_key'] == 'sdxl_logo_redmond' for job in jobs)
    assert {job['job_index'] for job in jobs} == {1, 2, 3}


def test_run_pod_generation_refreshes_db_connections_after_external_calls(monkeypatch):
    import apps.dashboard.views as views

    calls = []

    monkeypatch.setattr(views, '_refresh_db_connection', lambda: calls.append('refresh'))
    monkeypatch.setattr(views.Product.objects, 'select_related', lambda *args: (_ for _ in ()).throw(RuntimeError('stop')))

    try:
        views._run_pod_generation(1, 2, 'sdxl_logo_redmond')
    except RuntimeError as exc:
        assert str(exc) == 'stop'

    assert calls


def test_run_pod_generation_batch_runs_text_serially_without_spawning_text_threads():
    import apps.dashboard.views as views

    source = views._run_pod_generation.__code__.co_names

    assert '_run_pod_text_completion' in source
    assert 'Thread' not in source


def test_deferred_pod_generation_schedules_text_without_blocking():
    import apps.dashboard.views as views

    source = views._run_deferred_pod_generation.__code__.co_names

    assert '_schedule_pod_text_completion' in source
    assert '_run_pod_text_completion' not in source


def test_deferred_pod_generation_marks_text_processing_before_scheduling_text():
    import inspect
    import apps.dashboard.views as views

    source = inspect.getsource(views._run_deferred_pod_generation)

    assert "status='text_processing'" in source
    assert "status='completed', seed=base_seed" not in source


def test_deferred_pod_generation_batch_stops_when_stop_requested(tmp_path, monkeypatch):
    import json
    import apps.dashboard.views as views

    job_file = tmp_path / 'pod_batch.json'
    jobs = [
        {'job_index': 1, 'status': 'pending'},
        {'job_index': 2, 'status': 'pending'},
    ]
    job_file.write_text(json.dumps({'job_type': 'pod', 'jobs': jobs, 'stop_requested': True}), encoding='utf-8')
    calls = []
    monkeypatch.setattr(views, '_run_deferred_pod_generation', lambda job: calls.append(job['job_index']) or 123)

    views._run_deferred_pod_generation_batch(jobs, job_file=str(job_file))

    data = json.loads(job_file.read_text(encoding='utf-8'))
    assert calls == []
    assert [job['status'] for job in data['jobs']] == ['stopped', 'stopped']


def test_pod_text_completion_scheduler_uses_single_worker_queue():
    import apps.dashboard.views as views

    source = views._schedule_pod_text_completion.__code__.co_names

    assert '_pod_text_executor' in source
    assert 'submit' in source
    assert 'Thread' not in source


def test_sdxl_model_builds_checkpoint_workflow_with_lora_trigger():
    provider = CapturingProvider()
    model = {
        'key': 'sdxl_logo_redmond',
        'workflow': 'sdxl',
        'checkpoint': 'juggernautXL_ragnarokBy.safetensors',
        'lora': 'LogoRedmondV2-Logo-LogoRedmAF.safetensors',
        'trigger': 'logo, logoredmaf',
        'strength_model': 0.75,
        'strength_clip': 0.75,
    }

    try:
        provider.generate_print_design('flat tiger emblem', params={'seed': 1, 'pod_model': model})
    except RuntimeError as exc:
        assert str(exc) == 'stop after workflow build'

    assert 'CheckpointLoaderSimple' in _class_types(provider.workflow)
    lora_node = _node_with_class(provider.workflow, 'LoraLoader')
    assert lora_node['inputs']['lora_name'] == 'LogoRedmondV2-Logo-LogoRedmAF.safetensors'
    positive = _node_with_class(provider.workflow, 'CLIPTextEncode')
    assert positive['inputs']['text'].startswith('logo, logoredmaf, ')


def test_zimage_gguf_model_builds_gguf_workflow():
    provider = CapturingProvider()
    model = {
        'key': 'zimage_logo_redmond',
        'workflow': 'zimage_gguf',
        'unet': 'z_image_turbo-Q4_K_S.gguf',
        'clip': 'Qwen3-4B-Q4_K_M.gguf',
        'clip_type': 'pixeldit',
        'vae': 'ae.safetensors',
        'lora': '[ZImage.Turbo]Logo_Redmond.safetensors',
        'trigger': 'Logo, logoredmaf',
        'strength_model': 0.8,
        'strength_clip': 0.8,
    }

    try:
        provider.generate_print_design('minimal fish mark', params={'seed': 1, 'pod_model': model})
    except RuntimeError as exc:
        assert str(exc) == 'stop after workflow build'

    class_types = _class_types(provider.workflow)
    assert 'UnetLoaderGGUF' in class_types
    assert 'CLIPLoaderGGUF' in class_types
    assert 'VAELoader' in class_types
    assert 'LoraLoader' in class_types
    assert any(node['class_type'] == 'EmptySD3LatentImage' for node in provider.workflow.values())


def test_flux_gguf_model_builds_flux_workflow():
    provider = CapturingProvider()
    model = {
        'key': 'flux_pixel_art',
        'workflow': 'flux_gguf',
        'unet': 'flux-2-klein-4b-Q4_K_M.gguf',
        'clip': 'Qwen3-4B-Q4_K_M.gguf',
        'clip_type': 'flux2',
        'vae': 'flux2-vae.safetensors',
        'lora': 'pixel-art-lora-FLUX2-klein-4B-pytorch_lora_weights.comfyui.safetensors',
        'trigger': 'pixel art sprite, game asset, transparent background',
        'strength_model': 0.65,
        'strength_clip': 0.65,
    }

    try:
        provider.generate_print_design('cute flame mascot', params={'seed': 1, 'pod_model': model})
    except RuntimeError as exc:
        assert str(exc) == 'stop after workflow build'

    class_types = _class_types(provider.workflow)
    assert 'UnetLoaderGGUF' in class_types
    assert 'CLIPLoaderGGUF' in class_types
    assert 'ModelSamplingFlux' in class_types
    assert 'CLIPTextEncodeFlux' not in class_types
    assert 'CLIPTextEncode' in class_types
    assert 'EmptyFlux2LatentImage' in class_types
