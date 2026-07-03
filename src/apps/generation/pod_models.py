"""POD print model pool and scheduling helpers."""
from __future__ import annotations

import random
from collections import defaultdict
from typing import Iterable


POD_MODEL_POOL = [
    {
        'key': 'sdxl_logo_redmond',
        'name': 'SDXL LogoRedmond',
        'workflow': 'sdxl',
        'checkpoint': 'juggernautXL_ragnarokBy.safetensors',
        'lora': 'LogoRedmondV2-Logo-LogoRedmAF.safetensors',
        'trigger': 'logo, logoredmaf',
        'strength_model': 0.75,
        'strength_clip': 0.75,
        'weight': 2,
        'sort_order': 10,
        'enabled': True,
    },
    {
        'key': 'sdxl_vector_sticker',
        'name': 'SDXL Vector Sticker POD',
        'workflow': 'sdxl',
        'checkpoint': 'juggernautXL_ragnarokBy.safetensors',
        'lora': 't-shirt-designs-vector-style-stckers-pod.safetensors',
        'trigger': 't-shirt design, sticker',
        'strength_model': 0.75,
        'strength_clip': 0.75,
        'weight': 2,
        'sort_order': 20,
        'enabled': True,
    },
    {
        'key': 'sdxl_tshirt_redmond',
        'name': 'SDXL TShirtDesignRedmond',
        'workflow': 'sdxl',
        'checkpoint': 'juggernautXL_ragnarokBy.safetensors',
        'lora': 'TshirtDesignRedmond-TshirtDesignAF.safetensors',
        'trigger': 'TshirtDesignAF',
        'strength_model': 0.7,
        'strength_clip': 0.7,
        'weight': 2,
        'sort_order': 30,
        'enabled': True,
    },
    {
        'key': 'zimage_logo_redmond',
        'name': 'Z-Image Turbo LogoRedmond',
        'workflow': 'zimage_gguf',
        'unet': 'z_image_turbo-Q4_K_S.gguf',
        'clip': 'Qwen3-4B-Q4_K_M.gguf',
        'clip_type': 'pixeldit',
        'vae': 'ae.safetensors',
        'lora': '[ZImage.Turbo]Logo_Redmond.safetensors',
        'trigger': 'Logo, logoredmaf',
        'strength_model': 0.75,
        'strength_clip': 0.75,
        'steps': 8,
        'cfg_scale': 1.0,
        'sampler_name': 'euler',
        'scheduler': 'simple',
        'weight': 1,
        'sort_order': 40,
        'enabled': True,
    },
    {
        'key': 'zimage_vintage_tshirt',
        'name': 'Z-Image Vintage T-shirt',
        'workflow': 'zimage_gguf',
        'unet': 'z_image_turbo-Q4_K_S.gguf',
        'clip': 'Qwen3-4B-Q4_K_M.gguf',
        'clip_type': 'pixeldit',
        'vae': 'ae.safetensors',
        'lora': '[ZImage.Turbo]Vintage_Tshirt_Design_TSH1RTD3S1GN-v2.0.safetensors',
        'trigger': 'TSH1RTD3S1GN',
        'strength_model': 0.7,
        'strength_clip': 0.7,
        'steps': 8,
        'cfg_scale': 1.0,
        'sampler_name': 'euler',
        'scheduler': 'simple',
        'weight': 1,
        'sort_order': 50,
        'enabled': True,
    },
    {
        'key': 'flux_pixel_art',
        'name': 'FLUX.2 Pixel Art',
        'workflow': 'flux_gguf',
        'unet': 'flux-2-klein-4b-Q4_K_M.gguf',
        'clip': 'Qwen3-4B-Q4_K_M.gguf',
        'clip_type': 'flux2',
        'vae': 'flux2-vae.safetensors',
        'lora': 'pixel-art-lora-FLUX2-klein-4B-pytorch_lora_weights.comfyui.safetensors',
        'trigger': 'pixel art sprite, game asset, transparent background',
        'strength_model': 0.6,
        'strength_clip': 0.6,
        'steps': 20,
        'cfg_scale': 1.0,
        'sampler_name': 'euler',
        'scheduler': 'simple',
        'weight': 1,
        'sort_order': 60,
        'enabled': True,
    },
    {
        'key': 'flux_tshirt_redmond',
        'name': 'FLUX.2 TShirtDesignRedmond',
        'workflow': 'flux_gguf',
        'unet': 'flux-2-klein-4b-Q4_K_M.gguf',
        'clip': 'Qwen3-4B-Q4_K_M.gguf',
        'clip_type': 'flux2',
        'vae': 'flux2-vae.safetensors',
        'lora': '[FLUX.2.Klein]Tshirtdesign_Redmond.safetensors',
        'trigger': 'T shirt design, TshirtDesignAF',
        'strength_model': 0.65,
        'strength_clip': 0.65,
        'steps': 20,
        'cfg_scale': 1.0,
        'sampler_name': 'euler',
        'scheduler': 'simple',
        'weight': 1,
        'sort_order': 70,
        'compatible_base': 'FLUX.2-Klein-9B',
        'disabled_reason': 'LoRA is trained for FLUX.2-Klein-9B and shape-mismatches the current 4B GGUF base.',
        'enabled': False,
    },
]


def get_pod_model_by_key(key: str | None) -> dict | None:
    if not key:
        return None
    for model in POD_MODEL_POOL:
        if model['key'] == key:
            return dict(model)
    return None


def _has_asset(asset_set: set[str], name: str | None) -> bool:
    return not name or name in asset_set


def filter_available_pod_models(
    models: Iterable[dict] | None = None,
    *,
    checkpoints: set[str],
    loras: set[str],
    unets: set[str],
    clips: set[str],
    vaes: set[str],
) -> list[dict]:
    available = []
    for model in models or POD_MODEL_POOL:
        if not model.get('enabled', True):
            continue
        workflow = model.get('workflow', 'sdxl')
        if workflow == 'sdxl':
            ok = _has_asset(checkpoints, model.get('checkpoint')) and _has_asset(loras, model.get('lora'))
        elif workflow in {'zimage_gguf', 'flux_gguf'}:
            ok = (
                _has_asset(unets, model.get('unet'))
                and _has_asset(clips, model.get('clip'))
                and _has_asset(vaes, model.get('vae'))
                and _has_asset(loras, model.get('lora'))
            )
        else:
            ok = False
        if ok:
            available.append(dict(model))
    return available


def select_pod_model(models: list[dict], seed: int) -> dict:
    if not models:
        raise ValueError('No available POD models')
    ordered = sorted(models, key=lambda m: (m.get('sort_order', 999), m['key']))
    weights = [max(1, int(model.get('weight', 1))) for model in ordered]
    return dict(random.Random(seed).choices(ordered, weights=weights, k=1)[0])


def group_jobs_by_pod_model(jobs: Iterable[tuple], model_order: list[str] | None = None) -> list[tuple]:
    order = {key: idx for idx, key in enumerate(model_order or [])}
    buckets = defaultdict(list)
    for job in jobs:
        model_key = job[2] if len(job) >= 3 else ''
        buckets[model_key].append(job)

    grouped = []
    for key in sorted(buckets, key=lambda k: (order.get(k, 999), k)):
        grouped.extend(buckets[key])
    return grouped
