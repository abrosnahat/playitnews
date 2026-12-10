"""
Shared Meta Graph API plumbing for the Instagram and Threads publishers.

Both platforms use the same three-step container flow:

    1. POST /{user_id}/{create_path}   → container id
    2. GET  /{container_id}?fields=…   → poll until FINISHED
    3. POST /{user_id}/{publish_path}  → published media id

and both host media on GitHub (``github_uploader``) because Meta needs a
public URL it can fetch. This module owns the endpoint description, the
aiohttp session (with optional SNI override for graph.instagram.com), the
jsDelivr → raw.githubusercontent.com rewrite and the "which URL does Meta
accept for this file size" rule.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

import aiohttp
import yarl

import github_uploader
from http_client import SSL_CONTEXT
from settings import settings

logger = logging.getLogger(__name__)

# Meta refuses to ingest application/octet-stream payloads larger than
# ~10 MB. raw.githubusercontent.com always serves with this Content-Type,
# so we fall back to jsDelivr (which sets video/mp4 / image/*) for bigger files.
RAW_GITHUB_OCTET_LIMIT = 10 * 1024 * 1024


@dataclass(frozen=True)
class GraphEndpoint:
    name: str                 # human label for log / error messages
    base: str                 # e.g. https://graph.instagram.com/v21.0
    create_path: str          # "media" | "threads"
    publish_path: str         # "media_publish" | "threads_publish"
    status_fields: str        # fields= for the status poll
    error_statuses: frozenset[str]
    poll_interval: float
    poll_timeout: float
    post_as_json: bool        # Instagram wants JSON bodies, Threads form data
    sni_host: str = ""        # if set, requests to this host get sni_override
    sni_override: str = ""


class _SNISession(aiohttp.ClientSession):
    """ClientSession that swaps the TLS SNI for one host (see INSTAGRAM_API_SNI)."""

    def __init__(self, *args, sni_host: str = "", sni_override: str = "", **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._sni_host = sni_host
        self._sni_override = sni_override

    async def _request(self, method, str_or_url, **kwargs):
        if self._sni_override and yarl.URL(str(str_or_url)).host == self._sni_host:
            kwargs.setdefault("server_hostname", self._sni_override)
        return await super()._request(method, str_or_url, **kwargs)


def make_session(endpoint: GraphEndpoint | None = None) -> aiohttp.ClientSession:
    connector = aiohttp.TCPConnector(ssl=SSL_CONTEXT)
    if endpoint and endpoint.sni_host and endpoint.sni_override:
        return _SNISession(connector=connector, sni_host=endpoint.sni_host,
                           sni_override=endpoint.sni_override)
    return aiohttp.ClientSession(connector=connector)


def jsdelivr_to_raw(url: str) -> str:
    """Rewrite a jsDelivr URL produced by github_uploader to raw.githubusercontent.com.

    jsDelivr: https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}
    raw:      https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}

    raw.github is GitHub's origin, so freshly committed files are available
    immediately — no CDN propagation lag.
    """
    prefix = "https://cdn.jsdelivr.net/gh/"
    if not url.startswith(prefix):
        return url
    rest = url[len(prefix):]
    if "@" not in rest or "/" not in rest:
        return url
    owner_repo, _, after = rest.partition("@")
    if "/" not in owner_repo or "/" not in after:
        return url
    branch, _, path = after.partition("/")
    return f"https://raw.githubusercontent.com/{owner_repo}/{branch}/{path}"


def public_url_for(jsd_url: str, size_bytes: int) -> str:
    """Pick the URL Meta will accept for a file of ``size_bytes``."""
    return jsdelivr_to_raw(jsd_url) if size_bytes <= RAW_GITHUB_OCTET_LIMIT else jsd_url


async def upload_public(local_path: str) -> tuple[str, str]:
    """Upload ``local_path`` to GitHub; return ``(public_url, repo_path)``."""
    jsd_url, repo_path = await asyncio.to_thread(github_uploader.upload, local_path)
    return public_url_for(jsd_url, os.path.getsize(local_path)), repo_path


async def cleanup_uploads(repo_paths: list[str]) -> None:
    """Delete GitHub assets after a successful publish (if enabled)."""
    if not settings.publishing.github_delete_after_publish:
        return
    for p in repo_paths:
        if p:
            await asyncio.to_thread(github_uploader.delete, p)


async def wait_for_url_ready(
    session: aiohttp.ClientSession,
    url: str,
    *,
    timeout: int = 90,
    interval: int = 5,
) -> None:
    """Poll ``url`` until it answers 200/206 (Range: bytes=0-0) or give up.

    A freshly committed file served via jsDelivr may 404 on some edge nodes;
    creating the container while the URL still 404s makes Meta's fetcher
    silently fail and the container hang until the full poll timeout.
    """
    elapsed = 0
    last_status: int | str = "n/a"
    while elapsed < timeout:
        try:
            async with session.get(url, headers={"Range": "bytes=0-0"}) as resp:
                last_status = resp.status
                if resp.status in (200, 206):
                    await resp.read()
                    logger.info("Media URL ready (HTTP %s): %s", resp.status, url)
                    return
        except Exception as exc:  # noqa: BLE001 — transient network/DNS hiccup
            last_status = repr(exc)
        await asyncio.sleep(interval)
        elapsed += interval
    logger.warning(
        "Media URL not confirmed ready after %ds (last=%s): %s — "
        "creating container anyway", timeout, last_status, url,
    )


class GraphClient:
    """create → wait → publish for one account on one endpoint."""

    def __init__(self, endpoint: GraphEndpoint, user_id: str, access_token: str,
                 session: aiohttp.ClientSession) -> None:
        self.ep = endpoint
        self.user_id = user_id
        self.token = access_token
        self.session = session

    async def _post(self, url: str, payload: dict) -> dict:
        payload = {**payload, "access_token": self.token}
        kwargs = {"json": payload} if self.ep.post_as_json else {"data": payload}
        async with self.session.post(url, **kwargs) as resp:
            return await resp.json()

    async def create_container(self, payload: dict) -> str:
        data = await self._post(f"{self.ep.base}/{self.user_id}/{self.ep.create_path}", payload)
        if "error" in data:
            raise RuntimeError(f"{self.ep.name} create container error: {data['error']}")
        return data["id"]

    async def wait_for_container(self, container_id: str) -> None:
        url = f"{self.ep.base}/{container_id}"
        params = {"fields": self.ep.status_fields, "access_token": self.token}
        elapsed = 0.0
        while elapsed < self.ep.poll_timeout:
            async with self.session.get(url, params=params) as resp:
                data = await resp.json()
            if "error" in data:
                raise RuntimeError(f"{self.ep.name} container status error: {data['error']}")
            status = data.get("status_code") or data.get("status", "")
            logger.debug("%s container %s status: %s", self.ep.name, container_id, status)
            if status == "FINISHED":
                return
            if status in self.ep.error_statuses:
                err_msg = data.get("error_message", "no details")
                raise RuntimeError(
                    f"{self.ep.name} container {container_id} {status}: {err_msg} | raw={data}"
                )
            await asyncio.sleep(self.ep.poll_interval)
            elapsed += self.ep.poll_interval
        raise TimeoutError(
            f"{self.ep.name} container {container_id} did not finish within "
            f"{int(self.ep.poll_timeout)}s"
        )

    async def publish_container(self, container_id: str) -> str:
        data = await self._post(f"{self.ep.base}/{self.user_id}/{self.ep.publish_path}",
                                {"creation_id": container_id})
        if "error" in data:
            raise RuntimeError(f"{self.ep.name} publish error: {data['error']}")
        return data["id"]

    async def publish(self, payload: dict) -> str:
        """Full flow. Returns the published media id."""
        container_id = await self.create_container(payload)
        logger.info("Container ID: %s — waiting for processing…", container_id)
        await self.wait_for_container(container_id)
        logger.info("Publishing container %s...", container_id)
        media_id = await self.publish_container(container_id)
        return media_id
