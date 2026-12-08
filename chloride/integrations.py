import asyncio
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import re
import socket
import time
from urllib.parse import urlparse
from typing import Optional
import logging

import httpx
from ddgs import DDGS

from .config import Config

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PAGE_CONTENT_CHARS = 100_000
BROWSER_TIMEOUT_MS = 30_000
MAX_IMAGE_RESPONSE_BYTES = (MAX_IMAGE_BYTES * 4 // 3) + 1024 * 1024
_SEARCH_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='chloride-search')
_image_client: Optional[httpx.AsyncClient] = None


async def _get_image_client() -> httpx.AsyncClient:
    """Get or create a shared httpx client for image generation."""
    global _image_client
    if _image_client is None or getattr(_image_client, 'is_closed', True):
        _image_client = httpx.AsyncClient(timeout=120, follow_redirects=False)
    return _image_client


def _reset_image_client():
    """Reset the shared image client (for testing)."""
    global _image_client
    _image_client = None


async def extract_video_frames(video_url: str, num_frames: int = 3, timeout: int = 30) -> list[bytes]:
    """
    Extract frames from a video URL using ffmpeg.
    Returns a list of PNG image bytes for each extracted frame.
    
    Args:
        video_url: URL of the video to extract frames from
        num_frames: Number of frames to extract (default 3: start, middle, end-ish)
        timeout: Timeout in seconds for the ffmpeg process
    
    Returns:
        List of PNG image bytes for each frame
    """
    import subprocess
    import tempfile
    import os
    from pathlib import Path
    
    frames = []
    temp_dir = None
    
    try:
        # Create temp directory for frames
        temp_dir = tempfile.mkdtemp(prefix='chloride_frames_')
        output_pattern = os.path.join(temp_dir, 'frame_%03d.png')
        
        # Use ffmpeg to extract frames
        # -ss 0 starts from beginning, -vf selects frames evenly distributed
        cmd = [
            'ffmpeg', '-y',
            '-i', video_url,
            '-vf', f'select=not(mod(n\\,{max(1, 30 // num_frames)})),scale=640:-1',  # Select every Nth frame, scale to 640px width
            '-frames:v', str(num_frames),
            '-f', 'image2',
            output_pattern,
        ]
        
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        
        try:
            await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise TimeoutError(f"Frame extraction timed out after {timeout}s")
        
        # Read extracted frames
        for i in range(1, num_frames + 1):
            frame_path = Path(temp_dir) / f'frame_{i:03d}.png'
            if frame_path.exists():
                frames.append(frame_path.read_bytes())
        
        if not frames:
            raise ValueError("No frames could be extracted from the video")
        
        return frames
        
    except FileNotFoundError:
        raise RuntimeError("ffmpeg is not installed or not in PATH")
    finally:
        # Cleanup temp directory
        if temp_dir:
            import shutil
            try:
                shutil.rmtree(temp_dir)
            except Exception:
                pass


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


def _provider_error(response: httpx.Response, body: bytes) -> None:
    detail = body.decode('utf-8', errors='replace').strip().replace('\n', ' ')
    message = f"Image provider returned {response.status_code}"
    if detail:
        message += f": {detail[:500]}"
    raise ValueError(message)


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
    }
    client = await _get_image_client()
    async with client.stream(
        'POST', f"{base_url.rstrip('/')}/images/generations", headers=headers, json=payload,
    ) as response:
        body = await response.aread()
        if len(body) > MAX_IMAGE_RESPONSE_BYTES:
            raise ValueError("The image provider response exceeds the upload limit.")
        if not response.is_success:
            _provider_error(response, body)
    try:
        encoded = json.loads(body)['data'][0]['b64_json']
        data = base64.b64decode(encoded, validate=True)
    except (KeyError, IndexError, TypeError, ValueError, binascii.Error, json.JSONDecodeError) as exc:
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
    }
    media_type = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}[extension]
    client = await _get_image_client()
    async with client.stream(
        'POST',
        f"{base_url.rstrip('/')}/images/edits",
        headers=headers,
        data=fields,
        files={'image': (filename, image, media_type)},
    ) as response:
        body = await response.aread()
        if len(body) > MAX_IMAGE_RESPONSE_BYTES:
            raise ValueError("The image provider response exceeds the upload limit.")
        if not response.is_success:
            _provider_error(response, body)
    try:
        encoded = json.loads(body)['data'][0]['b64_json']
        data = base64.b64decode(encoded, validate=True)
    except (KeyError, IndexError, TypeError, ValueError, binascii.Error, json.JSONDecodeError) as exc:
        raise ValueError("The image provider did not return base64 image data.") from exc
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Edited image exceeds the {MAX_IMAGE_BYTES // (1024 * 1024)} MiB upload limit.")
    return data, _image_extension(data)


# Browser integration using Playwright
_browser_lock = asyncio.Lock()
_playwright_instance = None  # Store the playwright object to prevent leaks
_browser_instance = None
_browser_context = None
_last_browser_use: float = 0.0  # Timestamp of last browser activity
_browser_idle_task: Optional[asyncio.Task] = None  # Background task for idle timeout
BROWSER_IDLE_TIMEOUT_SECONDS = 300  # Close browser after 5 minutes of inactivity

# Private IP ranges that should be blocked for SSRF protection
_BLOCKED_IP_NETWORKS = [
    ipaddress.ip_network('10.0.0.0/8'),       # Private Class A
    ipaddress.ip_network('172.16.0.0/12'),    # Private Class B
    ipaddress.ip_network('192.168.0.0/16'),   # Private Class C
    ipaddress.ip_network('169.254.0.0/16'),   # Link-local
    ipaddress.ip_network('127.0.0.0/8'),      # Loopback
    ipaddress.ip_network('0.0.0.0/8'),        # Current network
    ipaddress.ip_network('::1/128'),          # IPv6 loopback
    ipaddress.ip_network('fc00::/7'),         # IPv6 unique local
    ipaddress.ip_network('fe80::/10'),        # IPv6 link-local
    ipaddress.ip_network('::ffff:0:0/96'),    # IPv4-mapped IPv6
]


def _update_browser_activity():
    """Update the last browser use timestamp."""
    global _last_browser_use
    _last_browser_use = time.monotonic()


async def _browser_idle_monitor():
    """Background task that closes the browser after idle timeout."""
    global _browser_idle_task
    
    while True:
        await asyncio.sleep(60)  # Check every minute
        
        async with _browser_lock:
            if _browser_instance is None:
                # Browser already closed, stop monitoring
                _browser_idle_task = None
                return
            
            idle_time = time.monotonic() - _last_browser_use
            if idle_time >= BROWSER_IDLE_TIMEOUT_SECONDS:
                logger.info("Closing browser after %.0f seconds of inactivity", idle_time)
                await _close_browser_internal()
                _browser_idle_task = None
                return


async def _close_browser_internal():
    """Close browser resources without acquiring lock (caller must hold lock)."""
    global _playwright_instance, _browser_instance, _browser_context
    
    if _browser_context is not None:
        try:
            await _browser_context.close()
        except Exception as e:
            logger.debug("Error closing browser context: %s", e)
        _browser_context = None
    
    if _browser_instance is not None:
        try:
            await _browser_instance.close()
        except Exception as e:
            logger.debug("Error closing browser: %s", e)
        _browser_instance = None
    
    if _playwright_instance is not None:
        try:
            await _playwright_instance.stop()
        except Exception as e:
            logger.debug("Error stopping playwright: %s", e)
        _playwright_instance = None


async def _get_browser():
    """Get or create a shared browser instance."""
    global _playwright_instance, _browser_instance, _browser_context, _browser_idle_task
    
    if _browser_instance is not None:
        return _browser_instance, _browser_context
    
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise ValueError(
            "Browser functionality requires Playwright. "
            "Install with: pip install playwright && playwright install chromium"
        )
    
    # Store the playwright instance to prevent resource leak
    _playwright_instance = await async_playwright().start()
    _browser_instance = await _playwright_instance.chromium.launch(
        headless=True,
        args=['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage'],
    )
    _browser_context = await _browser_instance.new_context(
        viewport={'width': 1280, 'height': 720},
        user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    )
    
    # Start idle monitoring task if not already running
    if _browser_idle_task is None or _browser_idle_task.done():
        _browser_idle_task = asyncio.create_task(_browser_idle_monitor())
    
    _update_browser_activity()
    return _browser_instance, _browser_context


def _is_private_ip(ip_str: str) -> bool:
    """Check if an IP address falls within blocked private/local ranges."""
    try:
        ip = ipaddress.ip_address(ip_str)
        return any(ip in network for network in _BLOCKED_IP_NETWORKS)
    except ValueError:
        return False


def _validate_browser_url(url: str) -> str:
    """
    Validate and normalize a URL for browser access.
    
    Blocks private IP ranges to prevent SSRF attacks:
    - 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 (RFC 1918)
    - 169.254.0.0/16 (link-local)
    - 127.0.0.0/8 (loopback)
    - IPv6 equivalents (::1, fc00::/7, fe80::/10)
    """
    url = url.strip()
    if not url:
        raise ValueError("URL cannot be empty.")
    if len(url) > 2000:
        raise ValueError("URL is too long.")
    
    # Check scheme - only allow http/https
    parsed = urlparse(url)
    if parsed.scheme and parsed.scheme not in {'http', 'https'}:
        raise ValueError("Only HTTP and HTTPS URLs are allowed.")
    
    # Add scheme if missing
    if not parsed.scheme:
        url = 'https://' + url
        parsed = urlparse(url)
    if not parsed.netloc:
        raise ValueError("Invalid URL.")
    
    hostname = parsed.hostname.lower() if parsed.hostname else ''
    if not hostname:
        raise ValueError("Invalid URL: missing hostname.")
    
    # Block common local hostnames
    if hostname in {'localhost', 'localhost.localdomain'} or hostname.endswith('.local'):
        raise ValueError("Local addresses are not allowed.")
    
    # Check if hostname is a direct IP address
    if _is_private_ip(hostname):
        raise ValueError("Private or local IP addresses are not allowed.")
    
    # Resolve hostname and check all resolved IPs
    try:
        # Get all IP addresses for the hostname
        addr_info = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        for family, _, _, _, sockaddr in addr_info:
            ip_str = sockaddr[0]
            if _is_private_ip(ip_str):
                raise ValueError("URL resolves to a private or local IP address.")
    except socket.gaierror:
        # DNS resolution failed - let the browser handle it
        pass
    except ValueError:
        # Re-raise our validation errors
        raise
    except Exception as e:
        logger.debug("DNS resolution check failed for %s: %s", hostname, e)
    
    return url


def _extract_text_content(html: str) -> str:
    """Extract readable text from HTML, removing scripts, styles, and excess whitespace."""
    # Remove script and style elements
    html = re.sub(r'<script[^>]*>[\s\S]*?</script>', '', html, flags=re.IGNORECASE)
    html = re.sub(r'<style[^>]*>[\s\S]*?</style>', '', html, flags=re.IGNORECASE)
    html = re.sub(r'<noscript[^>]*>[\s\S]*?</noscript>', '', html, flags=re.IGNORECASE)
    
    # Remove HTML comments
    html = re.sub(r'<!--[\s\S]*?-->', '', html)
    
    # Replace common block elements with newlines
    html = re.sub(r'<(?:br|p|div|h[1-6]|li|tr)[^>]*>', '\n', html, flags=re.IGNORECASE)
    
    # Remove all remaining tags
    text = re.sub(r'<[^>]+>', ' ', html)
    
    # Decode HTML entities
    import html as html_module
    text = html_module.unescape(text)
    
    # Clean up whitespace
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n[ \t]+', '\n', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    
    return text.strip()


async def browser_get_page(
    url: str,
    extract_text: bool = True,
    wait_for: Optional[str] = None,
) -> dict:
    """
    Navigate to a URL and get the page content.
    
    Args:
        url: The URL to navigate to
        extract_text: If True, return extracted text content; if False, return raw HTML
        wait_for: Optional CSS selector to wait for before extracting content
    
    Returns:
        dict with 'url', 'title', 'content', and 'success' keys
    """
    url = _validate_browser_url(url)
    
    async with _browser_lock:
        _update_browser_activity()
        try:
            browser, context = await _get_browser()
            page = await context.new_page()
            
            try:
                await page.goto(url, timeout=BROWSER_TIMEOUT_MS, wait_until='domcontentloaded')
                
                if wait_for:
                    try:
                        await page.wait_for_selector(wait_for, timeout=10000)
                    except Exception:
                        pass  # Continue even if selector not found
                
                # Wait a bit for dynamic content
                await asyncio.sleep(1)
                
                title = await page.title()
                final_url = page.url
                
                if extract_text:
                    html = await page.content()
                    content = _extract_text_content(html)
                else:
                    content = await page.content()
                
                # Truncate if too long
                if len(content) > MAX_PAGE_CONTENT_CHARS:
                    content = content[:MAX_PAGE_CONTENT_CHARS] + '\n\n[Content truncated...]'
                
                return {
                    'success': True,
                    'url': final_url,
                    'title': title,
                    'content': content,
                }
            finally:
                await page.close()
                
        except Exception as e:
            logger.warning("Browser page fetch failed for %s: %s", url, e)
            return {
                'success': False,
                'url': url,
                'title': '',
                'content': f"Failed to load page: {str(e)}",
            }


async def browser_screenshot(
    url: str,
    full_page: bool = False,
) -> tuple[bytes, str]:
    """
    Take a screenshot of a webpage.
    
    Args:
        url: The URL to screenshot
        full_page: If True, capture the full scrollable page; if False, capture viewport only
    
    Returns:
        Tuple of (image_bytes, extension)
    """
    url = _validate_browser_url(url)
    
    async with _browser_lock:
        _update_browser_activity()
        try:
            browser, context = await _get_browser()
            page = await context.new_page()
            
            try:
                await page.goto(url, timeout=BROWSER_TIMEOUT_MS, wait_until='domcontentloaded')
                
                # Wait for page to settle
                await asyncio.sleep(2)
                
                screenshot = await page.screenshot(
                    type='png',
                    full_page=full_page,
                )
                
                if len(screenshot) > MAX_IMAGE_BYTES:
                    raise ValueError(f"Screenshot exceeds the {MAX_IMAGE_BYTES // (1024 * 1024)} MiB limit.")
                
                return screenshot, 'png'
            finally:
                await page.close()
                
        except Exception as e:
            logger.warning("Browser screenshot failed for %s: %s", url, e)
            raise ValueError(f"Failed to take screenshot: {str(e)}")


async def browser_click_and_get(
    url: str,
    selector: str,
    extract_text: bool = True,
) -> dict:
    """
    Navigate to a URL, click an element, and get the resulting page content.
    
    Args:
        url: The URL to navigate to
        selector: CSS selector of the element to click
        extract_text: If True, return extracted text content; if False, return raw HTML
    
    Returns:
        dict with 'url', 'title', 'content', and 'success' keys
    """
    url = _validate_browser_url(url)
    
    async with _browser_lock:
        _update_browser_activity()
        try:
            browser, context = await _get_browser()
            page = await context.new_page()
            
            try:
                await page.goto(url, timeout=BROWSER_TIMEOUT_MS, wait_until='domcontentloaded')
                await asyncio.sleep(1)
                
                # Click the element
                await page.click(selector, timeout=10000)
                
                # Wait for navigation or content change
                await asyncio.sleep(2)
                
                title = await page.title()
                final_url = page.url
                
                if extract_text:
                    html = await page.content()
                    content = _extract_text_content(html)
                else:
                    content = await page.content()
                
                if len(content) > MAX_PAGE_CONTENT_CHARS:
                    content = content[:MAX_PAGE_CONTENT_CHARS] + '\n\n[Content truncated...]'
                
                return {
                    'success': True,
                    'url': final_url,
                    'title': title,
                    'content': content,
                }
            finally:
                await page.close()
                
        except Exception as e:
            logger.warning("Browser click failed for %s selector %s: %s", url, selector, e)
            return {
                'success': False,
                'url': url,
                'title': '',
                'content': f"Failed to click element: {str(e)}",
            }


async def close_browser():
    """
    Close the shared browser instance and release all resources.
    
    This properly closes the browser context, browser instance, and the
    underlying Playwright object to prevent memory leaks.
    """
    global _browser_idle_task
    
    async with _browser_lock:
        # Cancel the idle monitoring task
        if _browser_idle_task is not None and not _browser_idle_task.done():
            _browser_idle_task.cancel()
            try:
                await _browser_idle_task
            except asyncio.CancelledError:
                pass
            _browser_idle_task = None
        
        await _close_browser_internal()
