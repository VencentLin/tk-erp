"""
EasyImage self-hosted image hosting service integration.

EasyImages2.0 API:
  POST {base_url}/api/index.php
  Fields: image (file), token (string)
  Success: {"result": "success", "code": 200, "url": "https://...", "del": "https://..."}

Delete: GET the 'del' URL from the upload response.

Never log the token.
"""
import io
import logging
from dataclasses import dataclass
import httpx
from django.conf import settings

logger = logging.getLogger(__name__)


@dataclass
class EasyImageUploadResult:
    url: str
    delete_url: str = ''
    thumb_url: str = ''


def is_configured() -> bool:
    """Return True if EasyImage API URL and token are both configured."""
    return bool(settings.EASYIMAGE_API_URL and settings.EASYIMAGE_TOKEN)


def upload_image_bytes(data: bytes, filename: str, content_type: str = 'image/jpeg') -> EasyImageUploadResult:
    """
    Upload image bytes to EasyImage and return a structured result with url and delete_url.

    Raises RuntimeError if EasyImage is not configured or upload fails.
    The token is NEVER included in error messages.
    """
    api_url = settings.EASYIMAGE_API_URL
    token = settings.EASYIMAGE_TOKEN

    if not api_url or not token:
        raise RuntimeError('EasyImage is not configured (missing EASYIMAGE_API_URL or EASYIMAGE_TOKEN)')

    files = {
        'image': (filename, io.BytesIO(data), content_type),
    }
    form_data = {
        'token': token,
    }

    try:
        client = httpx.Client(timeout=120.0)
        resp = client.post(api_url, data=form_data, files=files)
        resp.raise_for_status()
        payload = resp.json()
    except httpx.HTTPError as e:
        raise RuntimeError(
            f'EasyImage upload HTTP error: {e}'
        ) from e
    except ValueError as e:
        raise RuntimeError(
            f'EasyImage upload returned invalid JSON'
        ) from e

    result = payload.get('result')
    code = payload.get('code')
    url = payload.get('url', '')

    if result != 'success' or code != 200 or not url:
        raise RuntimeError(
            f'EasyImage upload failed: code={code} result={result}'
        )

    return EasyImageUploadResult(
        url=url,
        delete_url=payload.get('del', ''),
        thumb_url=payload.get('thumb', ''),
    )


def delete_image(delete_url: str) -> bool:
    """
    Delete an image from EasyImage by calling its delete URL.

    Returns True if deletion succeeded, False otherwise.
    Does NOT raise — failures are logged and caller continues.
    """
    if not delete_url:
        logger.warning('EasyImage delete skipped: delete_url is empty')
        return False

    try:
        client = httpx.Client(timeout=30.0)
        resp = client.get(delete_url)
        resp.raise_for_status()
        logger.info(f'EasyImage deleted: {delete_url}')
        return True
    except Exception as e:
        logger.warning(f'EasyImage delete failed for {delete_url}: {e}')
        return False
