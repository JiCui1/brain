"""Small retrying HTTP client shared by live service adapters."""

from __future__ import annotations

import time

import httpx


class HttpClient:
    """An ``httpx`` wrapper that retries transient API responses."""

    def __init__(
        self, client: httpx.Client | None = None, retries: int = 3,
        max_backoff: float = 30.0,
    ) -> None:
        self.client = client or httpx.Client(timeout=30.0)
        self.retries = retries
        self.max_backoff = max_backoff

    def request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
        for attempt in range(self.retries + 1):
            kwargs.setdefault("follow_redirects", True)
            try:
                response = self.client.request(method, url, **kwargs)
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt == self.retries:
                    raise
                time.sleep(min(2 ** attempt, self.max_backoff))
                continue
            if response.status_code not in {409, 429} and response.status_code < 500:
                return response
            if attempt == self.retries:
                return response
            retry_after = response.headers.get("Retry-After")
            try:
                delay = float(retry_after) if retry_after is not None else 2 ** attempt
            except ValueError:
                delay = 2 ** attempt
            time.sleep(min(delay, self.max_backoff))
        raise AssertionError("unreachable")

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: object) -> httpx.Response:
        return self.request("POST", url, **kwargs)
