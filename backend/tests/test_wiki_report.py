import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage

from app.services import wiki_report_service


def test_no_usable_evidence_matches_research_acceptance(monkeypatch):
    from evaluate_research import CASES, collect_metrics, evaluate_result
    model = Mock()
    monkeypatch.setattr(wiki_report_service, "get_langchain_chat_model", model)
    case = next(case for case in CASES if case.name == "insufficient-evidence")
    report = asyncio.run(wiki_report_service.generate_wiki_report(case.question, []))
    result = {"report": report, "evidence": []}
    assert report["citations"] == []
    assert not evaluate_result(case, result)
    assert collect_metrics(case, result)["answer_correct"]
    model.assert_not_called()


@pytest.mark.parametrize("quote", ["PONG", "invented"])
def test_report_citation_must_match_evidence(monkeypatch, quote):
    model = Mock()
    model.bind.return_value.ainvoke = AsyncMock(return_value=AIMessage(
        content='{"answer": "PONG", "citations": [{"evidence_id": 1, "quote": "%s"}]}' % quote,
    ))
    monkeypatch.setattr(wiki_report_service, "get_langchain_chat_model", lambda: model)
    evidence = [{"content": "Redis replies PONG.", "source_url": "http://wiki.test/en/home"}]
    if quote == "invented":
        with pytest.raises(RuntimeError, match="does not match"):
            asyncio.run(wiki_report_service.generate_wiki_report("Redis PING", evidence))
    else:
        report = asyncio.run(wiki_report_service.generate_wiki_report("Redis PING", evidence))
        assert report["citations"] == [{"quote": "PONG", "source_url": evidence[0]["source_url"]}]
