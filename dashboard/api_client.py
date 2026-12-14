"""The dashboard's only way to the system: the REST API (docs/API.md). Sync httpx; a test can pass its own client."""
from typing import Any

import httpx


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


class ApiClient:
    def __init__(self, base_url: str, api_key: str, http: httpx.Client | None = None, timeout: float = 30):
        self.http = http or httpx.Client(base_url=base_url, timeout=timeout)
        self.headers = {"X-API-Key": api_key}

    def _call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            r = self.http.request(method, path, headers=self.headers, **kw)
        except httpx.HTTPError as e:
            raise ApiError(0, "UNREACHABLE", f"the API is not reachable ({type(e).__name__})") from e
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
                raise ApiError(r.status_code, err["code"], err["message"])
            except (ValueError, KeyError, TypeError):
                raise ApiError(r.status_code, "HTTP_ERROR", r.text[:200]) from None
        return r

    def _json(self, method: str, path: str, **kw: Any) -> Any:
        return self._call(method, path, **kw).json()

    # ---- runs
    def health(self) -> dict[str, Any]:
        try:
            return dict(self.http.get("/health").json())  # no key needed; a 503 still carries the checks
        except (httpx.HTTPError, ValueError):
            return {"status": "unreachable", "checks": {}}

    def submit(self, query: str, report_type: str, options: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", "/research", json={"query": query, "report_type": report_type, "options": options})

    def runs(self, **params: Any) -> dict[str, Any]:
        return self._json("GET", "/research", params={k: v for k, v in params.items() if v not in (None, "")})

    def run(self, rid: str) -> dict[str, Any]:
        return self._json("GET", f"/research/{rid}")

    def trace(self, rid: str, since_step: int = 0) -> dict[str, Any]:
        return self._json("GET", f"/research/{rid}/trace", params={"since_step": since_step})

    def sources(self, rid: str) -> dict[str, Any]:
        return self._json("GET", f"/research/{rid}/sources", params={"include_chunks": "true"})

    def claims(self, rid: str) -> dict[str, Any]:
        return self._json("GET", f"/research/{rid}/claims", params={"include_evidence": "true"})

    def revisions(self, rid: str) -> dict[str, Any]:
        return self._json("GET", f"/research/{rid}/revisions")

    def export(self, rid: str, fmt: str) -> bytes:
        return self._call("GET", f"/research/{rid}/report", params={"format": fmt}).content

    def cancel(self, rid: str) -> dict[str, Any]:
        return self._json("POST", f"/research/{rid}/cancel")

    def delete(self, rid: str) -> None:
        self._call("DELETE", f"/research/{rid}")

    def label(self, rid: str, claim_ref: str, grounded: bool, error_type: str | None = None,
              notes: str | None = None) -> dict[str, Any]:
        return self._json("POST", f"/research/{rid}/claims/{claim_ref}/label",
                          json={"grounded": grounded, "error_type": error_type, "notes": notes})

    # ---- knowledge base and metrics
    def documents(self, **params: Any) -> dict[str, Any]:
        return self._json("GET", "/documents", params={k: v for k, v in params.items() if v not in (None, "")})

    def upload(self, filename: str, data: bytes, doc_type: str = "other", title: str | None = None) -> dict[str, Any]:
        form = {"doc_type": doc_type, **({"title": title} if title else {})}
        return self._json("POST", "/documents", files={"file": (filename, data)}, data=form)

    def delete_document(self, doc_id: str) -> None:
        self._call("DELETE", f"/documents/{doc_id}")

    def metrics(self, **params: Any) -> dict[str, Any]:
        return self._json("GET", "/metrics/summary", params={k: v for k, v in params.items() if v not in (None, "")})
