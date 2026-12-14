from unittest.mock import Mock

import chromadb
import pytest

from app.schemas.wiki import WikiPage, WikiSearchHit
from app.services import wiki_sync_service
from app.services.wiki_provider import WikiProviderError


def test_wiki_sync_reuses_vectors_and_replaces_only_after_embedding(monkeypatch):
    collection = chromadb.EphemeralClient().get_or_create_collection("wiki_sync_test")
    hit = WikiSearchHit(
        id="1", title="Redis", description="", path="home", locale="en",
        url="http://wiki.example/en/home",
    )
    original = WikiPage.model_validate({
        **hit.model_dump(),
        "content": "A" * 550,
        "contentType": "markdown",
        "updatedAt": "2026-12-09T01:00:00Z",
    })
    updated = original.model_copy(update={"content": "Redis responds with PONG."})
    wiki = Mock()
    wiki.search.return_value = [hit]
    wiki.publication_states.return_value = {1: True}
    wiki.read_source.return_value = original
    embed = Mock(side_effect=lambda texts: [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr(wiki_sync_service, "encode_texts", embed)

    def sync():
        return wiki_sync_service.sync_wiki_page(collection, wiki, "http://wiki.example", "Redis")

    assert sync()[1:] == (2, True)
    assert sync()[1:] == (2, False)
    assert embed.call_count == 1

    wiki.read_source.side_effect = WikiProviderError("permission denied")
    with pytest.raises(WikiProviderError, match="permission denied"):
        sync()
    assert collection.count() == 2

    wiki.read_source.side_effect = None
    wiki.read_source.return_value = updated
    encode = embed.side_effect
    embed.side_effect = RuntimeError("embedding failed")
    with pytest.raises(RuntimeError, match="embedding failed"):
        sync()
    assert collection.count() == 2

    embed.side_effect = encode
    assert sync()[1:] == (1, True)
    assert collection.get()["documents"] == [updated.content]
