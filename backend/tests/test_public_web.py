import asyncio

import httpx
import pytest

from app.services.public_web_service import PublicSearchError, search_stack_overflow


@pytest.mark.parametrize(("status", "payload", "expected"), [
    (200, {"items": [{"accepted_answer_id": 42, "title": "Redis"}]}, "found"),
    (200, {"items": []}, "empty"),
    (429, {}, "unavailable"),
    (200, {"error_id": 502}, "unavailable"),
])
def test_public_search_results(status, payload, expected):
    def respond(request):
        assert request.url.host == "api.stackexchange.com"
        assert "authorization" not in request.headers
        if request.url.path.endswith("/answers/42"):
            assert request.url.params["filter"] == "withbody"
            return httpx.Response(200, json={"items": [{
                "answer_id": 42, "body": "<p>An in-memory datastore.</p>",
                "owner": {"display_name": "Example"}, "content_license": "CC BY-SA 4.0",
            }]})
        assert request.url.params["q"] == "Redis"
        return httpx.Response(status, json=payload)

    async def search():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await search_stack_overflow(client, "Redis")

    if expected == "unavailable":
        with pytest.raises(PublicSearchError):
            asyncio.run(search())
    elif expected == "empty":
        assert asyncio.run(search()) == []
    else:
        hit, = asyncio.run(search())
        assert hit["source_url"] == "https://stackoverflow.com/a/42"
        assert hit["source_type"] == "stack_overflow"
        assert hit["content"] == "An in-memory datastore."
