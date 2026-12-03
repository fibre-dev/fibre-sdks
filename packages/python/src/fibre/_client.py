from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, AsyncIterator, Iterator, Literal

import httpx2

from . import _core
from .errors import FibreConnectionError, FibreError, FibreTimeoutError, error_from_answer

Retry = bool | Literal["transient"]


def _timeout(seconds: float) -> httpx2.Timeout:
    # 0 means no limit (for streams of output)
    return httpx2.Timeout(seconds if seconds > 0 else None)


class _Base:
    def __init__(self, api_key: str | None, base_url: str | None, timeout: float, max_retries: int):
        self._api_key, self.base_url = _core.settings(api_key, base_url)
        self.timeout = timeout
        self.max_retries = max_retries

    def _headers(self, headers: dict[str, str] | None) -> dict[str, str]:
        if not self._api_key:
            raise FibreError("No API key: pass api_key, or set FIBRE_API_KEY", code="missing_api_key")
        return {"authorization": f"Bearer {self._api_key}", "user-agent": _core.USER_AGENT, **(headers or {})}

    def _plan(self, method: str, retry: Retry | None, timeout: float | None) -> tuple[Retry, frozenset[int], float]:
        can = retry if retry is not None else method in _core.SAFE_METHODS
        statuses = _core.TRANSIENT_STATUSES if can == "transient" else _core.RETRY_STATUSES
        return can, statuses, self.timeout if timeout is None else timeout

    def _retry_wait(self, res: httpx2.Response, body: dict[str, Any], attempt: int, can: Retry, statuses: frozenset[int]) -> float | None:
        """How long to wait before trying again, or None to give up and raise."""
        if not can or attempt >= self.max_retries or res.status_code not in statuses:
            return None
        ms = body.get("retry_after_ms")
        wait = ms / 1000 if isinstance(ms, (int, float)) else _core.backoff(attempt)
        return wait if wait <= 60 else None


class Fibre(_Base):
    """
    A connection to Fibre. ``Sandbox.create()`` and friends make one from the environment on first use; make your
    own for another key or address, and pass it as ``client=``.

    :param api_key: an API key; ``FIBRE_API_KEY`` (or ``FIBRE_TOKEN``) unless given.
    :param base_url: the API's address; ``FIBRE_API_URL``, or https://api.fibre.dev, unless given.
    :param timeout: seconds before a request is given up (60). Streams of output are not limited by it.
    :param max_retries: how many times a request that failed to connect, or met a busy or unavailable API, is tried
        again (2).
    """

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None, timeout: float = 60, max_retries: int = 2, transport: httpx2.BaseTransport | None = None):
        super().__init__(api_key, base_url, timeout, max_retries)
        self._http = httpx2.Client(base_url=self.base_url, transport=transport, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Fibre:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextlib.contextmanager
    def stream(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None, content: bytes | str | None = None,
               headers: dict[str, str] | None = None, timeout: float | None = None, retry: Retry | None = None) -> Iterator[httpx2.Response]:
        """A request whose answer is read as it arrives. Errors become ``FibreError``s; failures to connect are tried
        again when safe."""
        h = self._headers(headers)
        can, statuses, seconds = self._plan(method, retry, timeout)
        handed_over = False  # once the caller reads the answer, a failure is reported, not retried
        for attempt in range(self.max_retries + 1):
            try:
                with self._http.stream(method, path, params=params, json=json, content=content, headers=h, timeout=_timeout(seconds)) as res:
                    if res.is_success:
                        handed_over = True
                        yield res
                        return
                    body = _core.error_body(res.status_code, res.read().decode(errors="replace"), res.reason_phrase)
                    wait = self._retry_wait(res, body, attempt, can, statuses)
                    if wait is None:
                        raise error_from_answer(res.status_code, body)
            except httpx2.TimeoutException as e:
                raise FibreTimeoutError(f"{method} {path}: no answer within {seconds} s", code="timeout") from e
            except httpx2.TransportError as e:
                if handed_over or not can or attempt >= self.max_retries:
                    raise FibreConnectionError(f"{method} {path}: {e}", code="connection_failed") from e
                wait = _core.backoff(attempt)
            time.sleep(wait)

    def request(self, method: str, path: str, **kw: Any) -> httpx2.Response:
        """A request, read in full."""
        with self.stream(method, path, **kw) as res:
            res.read()
            return res

    def json(self, method: str, path: str, **kw: Any) -> Any:
        """A request whose answer is JSON."""
        res = self.request(method, path, **kw)
        return res.json() if res.content else None


class AsyncFibre(_Base):
    """The same as ``Fibre``, for ``asyncio``: ``AsyncSandbox.create()`` and friends use one."""

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None, timeout: float = 60, max_retries: int = 2, transport: httpx2.AsyncBaseTransport | None = None):
        super().__init__(api_key, base_url, timeout, max_retries)
        self._http = httpx2.AsyncClient(base_url=self.base_url, transport=transport, follow_redirects=False)

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> AsyncFibre:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    @contextlib.asynccontextmanager
    async def stream(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None, content: bytes | str | None = None,
                     headers: dict[str, str] | None = None, timeout: float | None = None, retry: Retry | None = None) -> AsyncIterator[httpx2.Response]:
        h = self._headers(headers)
        can, statuses, seconds = self._plan(method, retry, timeout)
        handed_over = False  # once the caller reads the answer, a failure is reported, not retried
        for attempt in range(self.max_retries + 1):
            try:
                async with self._http.stream(method, path, params=params, json=json, content=content, headers=h, timeout=_timeout(seconds)) as res:
                    if res.is_success:
                        handed_over = True
                        yield res
                        return
                    body = _core.error_body(res.status_code, (await res.aread()).decode(errors="replace"), res.reason_phrase)
                    wait = self._retry_wait(res, body, attempt, can, statuses)
                    if wait is None:
                        raise error_from_answer(res.status_code, body)
            except httpx2.TimeoutException as e:
                raise FibreTimeoutError(f"{method} {path}: no answer within {seconds} s", code="timeout") from e
            except httpx2.TransportError as e:
                if handed_over or not can or attempt >= self.max_retries:
                    raise FibreConnectionError(f"{method} {path}: {e}", code="connection_failed") from e
                wait = _core.backoff(attempt)
            await asyncio.sleep(wait)

    async def request(self, method: str, path: str, **kw: Any) -> httpx2.Response:
        async with self.stream(method, path, **kw) as res:
            await res.aread()
            return res

    async def json(self, method: str, path: str, **kw: Any) -> Any:
        res = await self.request(method, path, **kw)
        return res.json() if res.content else None


_shared: Fibre | None = None
_shared_async: tuple[asyncio.AbstractEventLoop, AsyncFibre] | None = None


def default_client() -> Fibre:
    """The client ``Sandbox.create()`` and friends use: from the environment, made on first use."""
    global _shared
    if _shared is None:
        _shared = Fibre()
    return _shared


def default_async_client() -> AsyncFibre:
    """The async client ``AsyncSandbox.create()`` and friends use: one per event loop, because a client's connections
    belong to the loop that opened them (a second ``asyncio.run()`` gets a client of its own)."""
    global _shared_async
    loop = asyncio.get_running_loop()
    if _shared_async is None or _shared_async[0] is not loop:
        _shared_async = (loop, AsyncFibre())
    return _shared_async[1]
