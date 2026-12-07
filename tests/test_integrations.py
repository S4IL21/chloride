import asyncio
import base64

from chloride.config import Config
from chloride import integrations


def test_search_web_filters_non_http_results(monkeypatch):
    class FakeDDGS:
        def __init__(self, **kwargs):
            assert kwargs == {'timeout': 10}

        def text(self, query, max_results):
            return [
                {'title': 'Safe', 'href': 'https://example.com', 'body': 'Result'},
                {'title': 'Unsafe', 'href': 'javascript:alert(1)', 'body': 'Ignore'},
                {'title': 'Markup', 'href': 'https://example.com/>\n@everyone', 'body': 'Ignore'},
            ]

    monkeypatch.setattr(integrations, 'DDGS', FakeDDGS)

    results = asyncio.run(integrations.search_web('chloride'))

    assert results == [{'title': 'Safe', 'url': 'https://example.com', 'snippet': 'Result'}]


def test_generate_image_accepts_bounded_png(monkeypatch):
    png = b'\x89PNG\r\n\x1a\ncontent'

    class Response:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def raise_for_status(self):
            return None

        async def aiter_bytes(self):
            yield ('{"data":[{"b64_json":"' + base64.b64encode(png).decode() + '"}]}').encode()

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, headers, json):
            assert url == 'https://images.example/v1/images/generations'
            assert json['response_format'] == 'b64_json'
            return Response()

    monkeypatch.setattr(integrations.httpx, 'AsyncClient', lambda **kwargs: Client())
    config = Config(
        AI_MODEL_NAME='test:model',
        IMAGE_GENERATION_BASE_URL='https://images.example/v1',
        IMAGE_GENERATION_API_KEY='secret',
    )

    data, extension = asyncio.run(integrations.generate_image(config, 'a test'))

    assert data == png
    assert extension == 'png'


def test_separate_image_host_does_not_receive_main_api_key(monkeypatch):
    png = b'\x89PNG\r\n\x1a\ncontent'

    class Response:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def raise_for_status(self):
            return None

        async def aiter_bytes(self):
            yield ('{"data":[{"b64_json":"' + base64.b64encode(png).decode() + '"}]}').encode()

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, headers, json):
            assert headers == {}
            return Response()

    integrations._reset_image_client()  # Reset shared client before monkeypatching
    monkeypatch.setattr(integrations.httpx, 'AsyncClient', lambda **kwargs: Client())
    config = Config(
        AI_MODEL_NAME='test:model',
        AI_API_KEY='main-secret',
        IMAGE_GENERATION_BASE_URL='https://different.example/v1',
    )

    asyncio.run(integrations.generate_image(config, 'a test'))


def test_edit_image_uses_multipart_and_validates_output(monkeypatch):
    source = b'\x89PNG\r\n\x1a\nsource'
    edited = b'RIFF\x00\x00\x00\x00WEBPedited'

    class Response:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def raise_for_status(self):
            return None

        async def aiter_bytes(self):
            yield ('{"data":[{"b64_json":"' + base64.b64encode(edited).decode() + '"}]}').encode()

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, headers, data, files):
            assert method == 'POST'
            assert url == 'https://images.example/v1/images/edits'
            assert data['prompt'] == 'make it blue'
            assert files['image'] == ('source.png', source, 'image/png')
            return Response()

    integrations._reset_image_client()  # Reset shared client before monkeypatching
    monkeypatch.setattr(integrations.httpx, 'AsyncClient', lambda **kwargs: Client())
    config = Config(
        AI_MODEL_NAME='test:model',
        IMAGE_GENERATION_BASE_URL='https://images.example/v1',
        IMAGE_GENERATION_API_KEY='secret',
    )

    data, extension = asyncio.run(integrations.edit_image(config, 'make it blue', source, 'source.png'))

    assert data == edited
    assert extension == 'webp'


def test_validate_browser_url_rejects_local_addresses():
    import pytest
    
    # Should reject localhost
    with pytest.raises(ValueError, match="Local addresses"):
        integrations._validate_browser_url("http://localhost/test")
    
    # IP addresses get a different error message
    with pytest.raises(ValueError, match="Private or local"):
        integrations._validate_browser_url("http://127.0.0.1/test")
    
    # Should reject .local domains
    with pytest.raises(ValueError, match="Local addresses"):
        integrations._validate_browser_url("http://myserver.local/test")


def test_validate_browser_url_adds_https_scheme():
    result = integrations._validate_browser_url("example.com/page")
    assert result == "https://example.com/page"


def test_validate_browser_url_rejects_non_http_schemes():
    import pytest
    
    with pytest.raises(ValueError, match="Only HTTP and HTTPS"):
        integrations._validate_browser_url("ftp://example.com")
    
    with pytest.raises(ValueError, match="Only HTTP and HTTPS"):
        integrations._validate_browser_url("javascript:alert(1)")


def test_extract_text_content_removes_scripts_and_styles():
    html = """
    <html>
    <head><style>body { color: red; }</style></head>
    <body>
        <script>alert('xss');</script>
        <p>Hello World</p>
        <div>Some content</div>
    </body>
    </html>
    """
    result = integrations._extract_text_content(html)
    
    assert "Hello World" in result
    assert "Some content" in result
    assert "alert" not in result
    assert "color: red" not in result


def test_extract_text_content_decodes_html_entities():
    html = "<p>Hello &amp; World &lt;test&gt;</p>"
    result = integrations._extract_text_content(html)
    
    assert "Hello & World <test>" in result
