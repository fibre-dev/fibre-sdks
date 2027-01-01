"""A sandbox's custom domains (``sandbox.domains``): serve it, or one of its published ports, at your own domain. Add
the domain, point a CNAME record at its ``target``, and it turns active by itself once the record resolves; the
certificate is handled."""

from __future__ import annotations

from typing import Any, cast

from . import _core


class Domains:
    """A sandbox's custom domains: ``add``, ``list``, ``remove``."""

    def __init__(self, client: Any, sandbox_id: str):
        self._client = client
        self._base = _core.path("v1", "sandboxes", sandbox_id, "domains")

    def add(self, domain: str, *, port: int | None = None) -> dict[str, Any]:
        """Add a domain, for the sandbox's own address or a published ``port``. Returns it with ``status``
        (``pending`` until its DNS names this sandbox), ``target``, the ``records`` to add and, for a root domain, the
        ``verification`` TXT record."""
        return cast(dict[str, Any], self._client.json("POST", self._base, json=_core.compact({"domain": domain, "port": port})))

    def list(self) -> list[dict[str, Any]]:
        """The sandbox's domains, each with its status and, while pending, the ``error`` saying what is missing."""
        return cast(list[dict[str, Any]], self._client.json("GET", self._base)["domains"])

    def remove(self, domain: str) -> None:
        """Remove a domain: it stops serving the sandbox at once."""
        self._client.json("DELETE", f"{self._base}/{_core.path(domain).lstrip('/')}")


class AsyncDomains:
    """``Domains`` for ``AsyncSandbox``."""

    def __init__(self, client: Any, sandbox_id: str):
        self._client = client
        self._base = _core.path("v1", "sandboxes", sandbox_id, "domains")

    async def add(self, domain: str, *, port: int | None = None) -> dict[str, Any]:
        return cast(dict[str, Any], await self._client.json("POST", self._base, json=_core.compact({"domain": domain, "port": port})))

    async def list(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], (await self._client.json("GET", self._base))["domains"])

    async def remove(self, domain: str) -> None:
        await self._client.json("DELETE", f"{self._base}/{_core.path(domain).lstrip('/')}")
