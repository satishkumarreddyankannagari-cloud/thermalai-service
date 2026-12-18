"""Minimal OpenSearch REST client built on httpx (already a dependency)."""
import json
import logging
from functools import lru_cache
from typing import Any, Iterable

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class SearchUnavailable(Exception):
    """OpenSearch could not be reached or answered with an error."""


# Edge n-grams let "viz" match "Vizag" and "TKT-00" match "TKT-0042".
INDEX_BODY: dict[str, Any] = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
        "max_ngram_diff": 18,
        "analysis": {
            "filter": {
                "autocomplete_filter": {"type": "edge_ngram", "min_gram": 2, "max_gram": 20},
            },
            "analyzer": {
                "autocomplete": {
                    "type": "custom",
                    "tokenizer": "standard",
                    "filter": ["lowercase", "asciifolding", "autocomplete_filter"],
                },
                "folded": {
                    "type": "custom",
                    "tokenizer": "standard",
                    "filter": ["lowercase", "asciifolding"],
                },
            },
        },
    },
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "type": {"type": "keyword"},
            "entity_id": {"type": "keyword"},
            "title": {
                "type": "text", "analyzer": "folded",
                "fields": {
                    "auto": {"type": "text", "analyzer": "autocomplete", "search_analyzer": "folded"},
                    "sort": {"type": "keyword", "ignore_above": 256},
                },
            },
            "reference": {
                "type": "text", "analyzer": "folded",
                "fields": {
                    "auto": {"type": "text", "analyzer": "autocomplete", "search_analyzer": "folded"},
                    "raw": {"type": "keyword", "ignore_above": 256},
                },
            },
            "subtitle": {"type": "text", "analyzer": "folded"},
            "details": {"type": "text", "analyzer": "folded"},
            "status": {"type": "keyword"},
            "client_id": {"type": "keyword"},
            "client_name": {
                "type": "text", "analyzer": "folded",
                "fields": {"auto": {"type": "text", "analyzer": "autocomplete", "search_analyzer": "folded"}},
            },
            "client_facet": {"type": "keyword"},
            "site_id": {"type": "keyword"},
            "site_name": {
                "type": "text", "analyzer": "folded",
                "fields": {"auto": {"type": "text", "analyzer": "autocomplete", "search_analyzer": "folded"}},
            },
            "site_facet": {"type": "keyword"},
            "customer_user_id": {"type": "keyword"},
            "assigned_engineer_id": {"type": "keyword"},
            "ticket_status": {"type": "keyword"},
            "updated_at": {"type": "date"},
        },
    },
}


class SearchClient:
    def __init__(self, http: httpx.Client | None = None, index: str | None = None):
        self.index = index or settings.OPENSEARCH_INDEX
        auth = None
        if settings.OPENSEARCH_USERNAME:
            auth = (settings.OPENSEARCH_USERNAME, settings.OPENSEARCH_PASSWORD)
        self.http = http or httpx.Client(
            base_url=settings.OPENSEARCH_URL.rstrip("/"),
            auth=auth,
            verify=settings.OPENSEARCH_VERIFY_CERTS,
            timeout=settings.OPENSEARCH_TIMEOUT_SECONDS,
        )

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return self.http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise SearchUnavailable(f"OpenSearch request failed: {exc.__class__.__name__}") from exc

    @staticmethod
    def _check(response: httpx.Response, action: str) -> dict:
        if response.status_code >= 400:
            raise SearchUnavailable(
                f"OpenSearch {action} failed with HTTP {response.status_code}: {response.text[:300]}"
            )
        return response.json() if response.content else {}

    def ping(self) -> bool:
        try:
            return self._request("GET", "/").status_code < 400
        except SearchUnavailable:
            return False

    def ensure_index(self) -> bool:
        """Create the index if missing. Returns True when it was created."""
        if self._request("HEAD", f"/{self.index}").status_code == 200:
            return False
        response = self._request("PUT", f"/{self.index}", json=INDEX_BODY)
        if response.status_code == 400 and "resource_already_exists" in response.text:
            return False
        self._check(response, "index creation")
        logger.info("Created OpenSearch index %s", self.index)
        return True

    def delete_index(self) -> None:
        response = self._request("DELETE", f"/{self.index}")
        if response.status_code != 404:
            self._check(response, "index deletion")

    def refresh(self) -> None:
        self._check(self._request("POST", f"/{self.index}/_refresh"), "refresh")

    def bulk(self, actions: Iterable[tuple[str, str, dict | None]]) -> dict[str, str]:
        """Index or delete documents in one request.

        actions: (doc_id, "index" | "delete", document). Returns {doc_id: error}
        for documents OpenSearch rejected; deleting a missing doc is not an error.
        """
        lines: list[str] = []
        for doc_id, op, document in actions:
            lines.append(json.dumps({op: {"_index": self.index, "_id": doc_id}}))
            if op == "index":
                lines.append(json.dumps(document, default=str))
        if not lines:
            return {}
        response = self._request(
            "POST", "/_bulk",
            content="\n".join(lines) + "\n",
            headers={"Content-Type": "application/x-ndjson"},
        )
        body = self._check(response, "bulk")
        failures: dict[str, str] = {}
        if body.get("errors"):
            for item in body.get("items", []):
                op, result = next(iter(item.items()))
                if op == "delete" and result.get("status") == 404:
                    continue
                if result.get("status", 500) >= 300:
                    failures[result.get("_id", "")] = json.dumps(result.get("error"))[:500]
        return failures

    def search(self, body: dict) -> dict:
        return self._check(
            self._request("POST", f"/{self.index}/_search", json=body), "search",
        )

    def count(self) -> int:
        return int(self._check(self._request("GET", f"/{self.index}/_count"), "count").get("count", 0))


@lru_cache(maxsize=1)
def get_search_client() -> SearchClient:
    """One shared client (connection pool) per process."""
    return SearchClient()
