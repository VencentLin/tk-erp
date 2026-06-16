"""
Image helper functions that bridge local and remote (EasyImage) storage.

During transition, images may exist in either local filesystem or EasyImage.
These helpers abstract away the source, checking URL first, falling back to local.
"""
import io
import httpx
from typing import Any
from PIL import Image
from django.db import models

from .easyimage import is_configured, upload_image_bytes, EasyImageUploadResult


# --------------- reading helpers ---------------

def get_image_bytes(obj: models.Model, image_field_name: str) -> bytes:
    """
    Read image bytes from either source:
      1. If the corresponding URL field is populated, download via HTTP.
      2. Otherwise, read from the local ImageField.

    The URL field name is inferred by appending '_url' to image_field_name.
    """
    url_field_name = image_field_name + '_url'
    url = getattr(obj, url_field_name, '')
    if url:
        resp = httpx.get(url, timeout=30.0)
        resp.raise_for_status()
        return resp.content

    image_field = getattr(obj, image_field_name, None)
    if image_field and hasattr(image_field, 'read'):
        try:
            return image_field.read()
        except Exception:
            pass

    raise FileNotFoundError(f'No image source found for {obj.__class__.__name__}.{image_field_name}')


def load_pil_image(obj: models.Model, image_field_name: str) -> Image.Image:
    """
    Return PIL Image from either EasyImage URL or local file.

    Use this as a drop-in replacement for Image.open(field.path)
    to support both local and remote images.
    """
    data = get_image_bytes(obj, image_field_name)
    return Image.open(io.BytesIO(data))


def get_image_url(obj: models.Model, image_field_name: str) -> str:
    """
    Return the best available image URL (EasyImage URL preferred, local fallback).
    """
    url_field_name = image_field_name + '_url'
    url = getattr(obj, url_field_name, '')
    if url:
        return url

    image_field = getattr(obj, image_field_name, None)
    if image_field and hasattr(image_field, 'url') and image_field:
        try:
            return image_field.url
        except Exception:
            pass

    return ''


# --------------- writing helpers ---------------

def save_image_to_easyimage(
    pil_image: Image.Image,
    model_instance: models.Model,
    url_field_name: str,
    filename: str,
    image_format: str = 'JPEG',
    quality: int = 92,
) -> EasyImageUploadResult | None:
    """
    Upload a PIL Image to EasyImage and set both url and delete_url fields.

    Caller is responsible for calling model_instance.save() afterward.

    Returns the EasyImageUploadResult on success, or None if not configured or fails.
    """
    if not is_configured():
        return None

    format_map = {
        'JPEG': 'image/jpeg',
        'PNG': 'image/png',
        'WEBP': 'image/webp',
    }
    content_type = format_map.get(image_format.upper(), 'image/jpeg')

    buf = io.BytesIO()
    save_kwargs = {'format': image_format}
    if image_format.upper() == 'JPEG':
        save_kwargs['quality'] = quality
    pil_image.save(buf, **save_kwargs)
    buf.seek(0)

    try:
        result = upload_image_bytes(buf.getvalue(), filename, content_type)
        setattr(model_instance, url_field_name, result.url)
        # Also set delete_url: replace '_url' with '_delete_url'
        delete_field = url_field_name.replace('_url', '_delete_url')
        if hasattr(model_instance, delete_field) and result.delete_url:
            setattr(model_instance, delete_field, result.delete_url)
        return result
    except Exception as e:
        print(f'EasyImage upload failed for {filename}: {e}')
        return None


def upload_file_bytes_to_easyimage(
    data: bytes,
    filename: str,
    content_type: str = 'image/jpeg',
) -> EasyImageUploadResult | None:
    """
    Upload raw file bytes to EasyImage. Returns EasyImageUploadResult or None.
    Used for direct file uploads (not PIL-processed).
    """
    if not is_configured():
        return None

    try:
        return upload_image_bytes(data, filename, content_type)
    except Exception as e:
        print(f'EasyImage upload failed for {filename}: {e}')
        return None
