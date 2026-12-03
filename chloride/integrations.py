import asyncio
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import json
from urllib.parse import urlparse

import httpx
from ddgs import DDGS

from .config import Config

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_RESPONSE_BYTES = (MAX_IMAGE_BYTES * 4 // 3) + 1024 * 1024
_SEARCH_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='chloride-search')


async def search_web(query: str, limit: int = 5) -> list[dict[str, str]]:
    query = query.strip()
    if not query:
        raise ValueError("Search query cannot be empty.")
    limit = max(1, min(limit, 10))

    def run_search():
        return list(DDGS(timeout=10).text(query, max_results=limit))

    loop = asyncio.get_running_loop()
    results = await asyncio.wait_for(loop.run_in_executor(_SEARCH_EXECUTOR, run_search), timeout=20)
    cleaned = []
    for item in results[:limit]:
        url = str(item.get('href') or item.get('url') or '')
        parsed = urlparse(url)
        if (
            parsed.scheme not in {'http', 'https'}
            or not parsed.hostname
            or len(url) > 1000
            or any(char.isspace() or char in '<>' for char in url)
        ):
            continue
        cleaned.append({
            'title': str(item.get('title') or 'Untitled')[:200],
            'url': url,
            'snippet': str(item.get('body') or item.get('description') or '')[:500],
        })
    return cleaned


def _image_extension(data: bytes) -> str:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'webp'
    raise ValueError("The image provider returned an unsupported image format.")


async def generate_image(config: Config, prompt: str, size: str = '1024x1024') -> tuple[bytes, str]:
    prompt = prompt.strip()
    if not prompt or len(prompt) > 4000:
        raise ValueError("Image prompt must contain between 1 and 4000 characters.")
    if size not in {'1024x1024', '1536x1024', '1024x1536'}:
        raise ValueError("Unsupported image size.")

    base_url = config.IMAGE_GENERATION_BASE_URL or config.AI_OPENAI_COMPATIBLE_BASE_URL
    api_key = config.IMAGE_GENERATION_API_KEY
    if api_key is None and config.IMAGE_GENERATION_BASE_URL is None:
        api_key = config.AI_API_KEY
    if not base_url:
        raise ValueError("Image generation is not configured.")
    parsed = urlparse(base_url)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        raise ValueError("IMAGE_GENERATION_BASE_URL must be an HTTP or HTTPS URL.")

    headers = {'Authorization': f'Bearer {api_key}'} if api_key else {}
    payload = {
        'model': config.IMAGE_GENERATION_MODEL,
        'prompt': prompt,
        'n': 1,
        'size': size,
        'response_format': 'b64_json',
    }
    async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
        async with client.stream(
            'POST', f"{base_url.rstrip('/')}/images/generations", headers=headers, json=payload,
        ) as response:
            response.raise_for_status()
            chunks = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > MAX_IMAGE_RESPONSE_BYTES:
                    raise ValueError("The image provider response exceeds the upload limit.")
                chunks.append(chunk)
    try:
        encoded = json.loads(b''.join(chunks))['data'][0]['b64_json']
        data = base64.b64decode(encoded, validate=True)
    except (KeyError, IndexError, TypeError, ValueError, binascii.Error) as exc:
        raise ValueError("The image provider did not return base64 image data.") from exc
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Generated image exceeds the {MAX_IMAGE_BYTES // (1024 * 1024)} MiB upload limit.")
    return data, _image_extension(data)


async def edit_image(
    config: Config,
    prompt: str,
    image: bytes,
    filename: str = 'image.png',
    size: str = '1024x1024',
) -> tuple[bytes, str]:
    prompt = prompt.strip()
    if not prompt or len(prompt) > 4000:
        raise ValueError("Image edit prompt must contain between 1 and 4000 characters.")
    if size not in {'1024x1024', '1536x1024', '1024x1536'}:
        raise ValueError("Unsupported image size.")
    if not image or len(image) > MAX_IMAGE_BYTES:
        raise ValueError(f"Input image exceeds the {MAX_IMAGE_BYTES // (1024 * 1024)} MiB limit.")
    extension = _image_extension(image)

    base_url = config.IMAGE_GENERATION_BASE_URL or config.AI_OPENAI_COMPATIBLE_BASE_URL
    api_key = config.IMAGE_GENERATION_API_KEY
    if api_key is None and config.IMAGE_GENERATION_BASE_URL is None:
        api_key = config.AI_API_KEY
    if not base_url:
        raise ValueError("Image generation is not configured.")
    parsed = urlparse(base_url)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        raise ValueError("IMAGE_GENERATION_BASE_URL must be an HTTP or HTTPS URL.")

    headers = {'Authorization': f'Bearer {api_key}'} if api_key else {}
    fields = {
        'model': config.IMAGE_GENERATION_MODEL,
        'prompt': prompt,
        'n': '1',
        'size': size,
        'response_format': 'b64_json',
    }
    media_type = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}[extension]
    async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
        async with client.stream(
            'POST',
            f"{base_url.rstrip('/')}/images/edits",
            headers=headers,
            data=fields,
            files={'image': (filename, image, media_type)},
        ) as response:
            response.raise_for_status()
            chunks = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > MAX_IMAGE_RESPONSE_BYTES:
                    raise ValueError("The image provider response exceeds the upload limit.")
                chunks.append(chunk)
    try:
        encoded = json.loads(b''.join(chunks))['data'][0]['b64_json']
        data = base64.b64decode(encoded, validate=True)
    except (KeyError, IndexError, TypeError, ValueError, binascii.Error) as exc:
        raise ValueError("The image provider did not return base64 image data.") from exc
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Edited image exceeds the {MAX_IMAGE_BYTES // (1024 * 1024)} MiB upload limit.")
    return data, _image_extension(data)
