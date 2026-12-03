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

    monkeypatch.setattr(integrations.httpx, 'AsyncClient', lambda **kwargs: Client())
    config = Config(
        AI_MODEL_NAME='test:model',
        IMAGE_GENERATION_BASE_URL='https://images.example/v1',
        IMAGE_GENERATION_API_KEY='secret',
    )

    data, extension = asyncio.run(integrations.edit_image(config, 'make it blue', source, 'source.png'))

    assert data == edited
    assert extension == 'webp'
