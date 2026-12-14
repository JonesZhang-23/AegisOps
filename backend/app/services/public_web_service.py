from html import unescape
from html.parser import HTMLParser
from time import monotonic

import httpx

STACK_EXCHANGE_API = "https://api.stackexchange.com/2.3"
_backoff_until: dict[str, float] = {}


class PublicSearchError(RuntimeError):
    """The public source could not complete the search."""


class _AnswerText(HTMLParser):
    def __init__(self, body: str):
        super().__init__()
        self.parts: list[str] = []
        self.feed(body)
        self.close()

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


async def _items(client: httpx.AsyncClient, path: str, params: dict) -> list[dict]:
    method = "search/advanced" if path == "search/advanced" else "answers"
    if monotonic() < _backoff_until.get(method, 0):
        raise ValueError
    response = await client.get(
        f"{STACK_EXCHANGE_API}/{path}",
        params={"site": "stackoverflow", **params},
        headers={"User-Agent": "AegisOps/2.0 (local research workbench)"},
        follow_redirects=False,
        timeout=8,
    )
    response.raise_for_status()
    payload = response.json()
    backoff = payload.get("backoff")
    if type(backoff) is int and backoff > 0:
        _backoff_until[method] = monotonic() + backoff
    if "error_id" in payload:
        raise ValueError
    return payload["items"]


async def search_stack_overflow(client: httpx.AsyncClient, query: str) -> list[dict]:
    try:
        questions = await _items(client, "search/advanced", {
            "q": query, "accepted": "true", "pagesize": 3, "sort": "relevance",
        })
        titles = {
            item["accepted_answer_id"]: unescape(item["title"])
            for item in questions[:3]
            if type(item.get("accepted_answer_id")) is int and item["accepted_answer_id"] > 0
        }
        if not titles:
            return []
        ids = ";".join(map(str, titles))
        answers = await _items(client, f"answers/{ids}", {"filter": "withbody"})
        by_id = {answer["answer_id"]: answer for answer in answers}
        hits = []
        for answer_id, title in titles.items():
            answer = by_id.get(answer_id, {})
            text = " ".join(" ".join(_AnswerText(answer.get("body", "")).parts).split())
            author = answer.get("owner", {}).get("display_name")
            license_name = answer.get("content_license")
            if text and author and license_name:
                hits.append({
                    "content": text[:1000],
                    "source_url": f"https://stackoverflow.com/a/{answer_id}",
                    "source_type": "stack_overflow",
                    "title": title,
                    "author": unescape(author),
                    "license": license_name,
                })
        return hits
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise PublicSearchError("Stack Overflow search unavailable") from error
