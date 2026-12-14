import json
import re
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from app.schemas.wiki import WikiPage, WikiSearchHit


SEARCH_PAGES = """
query SearchPages($query: String!, $locale: String) {
  pages { search(query: $query, locale: $locale) {
    results { id title description path locale }
  } }
}
"""

GET_PAGE = """
query GetPage($id: Int!) {
  pages { single(id: $id) {
    id title description path locale content contentType updatedAt
  } }
}
"""


class WikiProviderError(RuntimeError):
    """The configured Wiki service could not complete the read."""


class _PageNotFound(WikiProviderError):
    """A confirmed missing page from the Wiki.js single-page resolver."""


class WikiProvider:
    def __init__(
        self, client: httpx.Client, base_url: str, api_token: str, *, public_url: str | None = None,
    ):
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._public_url = public_url.rstrip("/") if public_url else self._base_url
        self._api_token = api_token

    def search(self, query: str, locale: str | None = None) -> list[WikiSearchHit]:
        query = query.strip()
        if not query:
            raise ValueError("Wiki search query is required")

        pages = self._query(SEARCH_PAGES, {"query": query, "locale": locale})
        try:
            results = pages["search"]["results"]
            if not isinstance(results, list):
                raise TypeError
            return [
                WikiSearchHit.model_validate(self._with_url(result))
                for result in results
                if result is not None
            ]
        except (KeyError, TypeError, ValidationError):
            raise WikiProviderError("Invalid Wiki search result") from None

    def get_page(self, page_id: int) -> WikiPage | None:
        if page_id <= 0:
            raise ValueError("Wiki page ID must be positive")

        pages = self._query(GET_PAGE, {"id": page_id})
        try:
            page = pages["single"]
            return None if page is None else WikiPage.model_validate(self._with_url(page))
        except (KeyError, TypeError, ValidationError):
            raise WikiProviderError("Invalid Wiki page result") from None

    def publication_states(self) -> dict[int, bool]:
        pages = self._query("query PublicationStates { pages { list { id isPublished } } }", {})
        rows = pages.get("list")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or type(row.get("id")) is not int
            or type(row.get("isPublished")) is not bool for row in rows
        ):
            raise WikiProviderError("Invalid Wiki publication list")
        return {row["id"]: row["isPublished"] for row in rows}

    def missing_by_id(self, page_id: int) -> bool:
        # Wiki.js may return single=null for both forbidden and missing pages.
        try:
            pages = self._query("query CheckPage($id: Int!) { pages { single(id: $id) { id } } }",
                                {"id": page_id}, confirm_missing=True)
        except _PageNotFound:
            return True
        if pages.get("single") != {"id": page_id}:
            raise WikiProviderError("Wiki page state is ambiguous")
        return False

    def read_source(self, hit: WikiSearchHit) -> WikiPage | None:
        page_path = self._page_path(hit.locale, hit.path)
        try:
            response = self._client.get(
                f"{self._base_url}/d/{page_path}",
                headers={"Authorization": f"Bearer {self._api_token}"},
                timeout=10,
                follow_redirects=False,
            )
            if response.status_code == 404:
                return None
            response.raise_for_status()
        except httpx.HTTPError:
            raise WikiProviderError("Wiki source download failed") from None

        disposition = response.headers.get("content-disposition", "")
        if disposition.partition(";")[0].strip().lower() != "attachment":
            raise WikiProviderError("Wiki did not return a source attachment")

        try:
            content, content_type, updated_at = self._source_metadata(response)
            return WikiPage.model_validate({
                **hit.model_dump(),
                "content": content,
                "contentType": content_type,
                "updatedAt": updated_at,
                "url": f"{self._public_url}/{page_path}",
            })
        except (KeyError, TypeError, ValueError):
            raise WikiProviderError("Invalid Wiki source attachment metadata") from None

    @staticmethod
    def _source_metadata(response: httpx.Response) -> tuple[str, str, str]:
        media_type = response.headers.get("content-type", "").partition(";")[0].strip()
        if media_type == "application/json":
            document = response.json()
            if not isinstance(document, dict) or not isinstance(document.get("_meta"), dict):
                raise ValueError
            metadata = document.pop("_meta")
            return json.dumps(document, ensure_ascii=False), "json", metadata["date"]

        header = re.match(
            r"\A(?:(?P<markdown>---)\r?\n|<!--\r?\n)(?P<meta>.*?)\r?\n"
            r"(?(markdown)---|-->)\r?\n\r?\n",
            response.text,
            re.DOTALL,
        )
        if header is None:
            raise ValueError
        dates = re.findall(r"^date: (.+?)\r?$", header["meta"], re.MULTILINE)
        if len(dates) != 1:
            raise ValueError
        content_type = "markdown" if header["markdown"] else "html"
        return response.text[header.end():], content_type, dates[0]

    def _with_url(self, page: dict) -> dict:
        return {**page, "url": f"{self._public_url}/{self._page_path(page['locale'], page['path'])}"}

    @staticmethod
    def _page_path(locale: str, path: str) -> str:
        encoded_path = quote(path, safe="/").lstrip("/")
        return f"{quote(locale, safe='')}/{encoded_path}"

    def _query(self, query: str, variables: dict, *, confirm_missing: bool = False) -> dict:
        try:
            response = self._client.post(
                f"{self._base_url}/graphql",
                headers={"Authorization": f"Bearer {self._api_token}"},
                json={"query": query, "variables": variables},
                timeout=10,
                follow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            raise WikiProviderError("Wiki HTTP request failed") from None

        if confirm_missing and isinstance(payload, dict):
            errors = payload.get("errors")
            if (isinstance(errors, list) and len(errors) == 1 and isinstance(errors[0], dict)
                    and errors[0].get("path") == ["pages", "single"]
                    and errors[0].get("message") == "This page does not exist."
                    and payload.get("data") == {"pages": {"single": None}}):
                raise _PageNotFound("Wiki page no longer exists")
        if not isinstance(payload, dict) or payload.get("errors"):
            raise WikiProviderError("Wiki GraphQL request failed")
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("pages"), dict):
            raise WikiProviderError("Wiki GraphQL response has no pages data")
        return data["pages"]
