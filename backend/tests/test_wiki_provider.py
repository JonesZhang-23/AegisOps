import json

import httpx
import pytest

from app.schemas.wiki import WikiSearchHit
from app.services.wiki_provider import WikiProvider, WikiProviderError


def test_search_and_read_wiki_source():
    requests = []
    hit = {"id": "7", "title": "Redis", "description": "", "path": "ops/值班", "locale": "en"}
    page = {
        **hit, "id": 7, "content": "Use PING.", "contentType": "markdown",
        "updatedAt": "2026-12-09T01:00:00Z",
    }

    def respond(request):
        assert str(request.url) == "https://wiki.example/graphql"
        assert request.headers["Authorization"] == "Bearer dummy"
        body = json.loads(request.content)
        requests.append(body["variables"])
        data = {"search": {"results": [hit]}} if "SearchPages" in body["query"] else {"single": page}
        return httpx.Response(200, json={"data": {"pages": data}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        wiki = WikiProvider(client, "https://wiki.example/", "dummy")
        result = wiki.search(" Redis ", locale="en")[0]
        source = wiki.get_page(int(result.id))

    assert requests == [{"query": "Redis", "locale": "en"}, {"id": 7}]
    assert source.content == "Use PING."
    assert source.url == result.url == "https://wiki.example/en/ops/%E5%80%BC%E7%8F%AD"
    assert source.updated_at.year == 2026


@pytest.mark.parametrize("status,payload", [
    (403, {}),
    (200, {"errors": [{"message": "private upstream details"}], "data": {"pages": {}}}),
    (200, {"data": {"pages": {"single": {"path": None, "locale": "en"}}}}),
])
def test_failed_wiki_read_does_not_expose_upstream_details(status, payload):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=payload))) as client:
        with pytest.raises(WikiProviderError) as failure:
            WikiProvider(client, "https://wiki.example", "dummy").get_page(7)
    assert "private upstream details" not in str(failure.value)


def test_missing_page():
    payload = {"data": {"pages": {"single": None}}}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
        assert WikiProvider(client, "https://wiki.example", "dummy").get_page(7) is None


@pytest.mark.parametrize("headers, raises", [
    ({"content-disposition": "attachment; filename=home.md"}, False),
    ({"content-type": "text/html"}, True),
])
def test_read_only_source_requires_attachment(headers, raises):
    public_url = "http://127.0.0.1:3000"
    hit = WikiSearchHit(
        id="7", title="Redis", description="", path="ops/值班", locale="en",
        url=f"{public_url}/en/ops/%E5%80%BC%E7%8F%AD",
    )
    body = "---\ndate: 2026-12-09T01:00:00Z\n---\n\nUse PING."

    def respond(request):
        assert request.method == "GET"
        assert str(request.url) == "https://wiki.example/d/en/ops/%E5%80%BC%E7%8F%AD"
        assert request.headers["Authorization"] == "Bearer dummy"
        return httpx.Response(200, headers=headers, text=body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        wiki = WikiProvider(client, "https://wiki.example", "dummy", public_url=public_url)
        if raises:
            with pytest.raises(WikiProviderError, match="source attachment"):
                wiki.read_source(hit)
        else:
            page = wiki.read_source(hit)
            assert page.id == 7
            assert page.url == hit.url
            assert page.content == "Use PING."
            assert page.content_type == "markdown"
            assert page.updated_at.isoformat() == "2026-12-09T01:00:00+00:00"
