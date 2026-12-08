"""OAuth2 Client Credentials Token Manager for 3CX V20 XAPI."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

# Proactive refresh after 50 minutes (3000s), before typical 60-minute expiry.
PROACTIVE_REFRESH_AFTER_SEC = 50 * 60


class TokenManager:
    """Caches and refreshes the 3CX V20 Bearer token in RAM."""

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._client = http_client
        self._lock = asyncio.Lock()
        self._access_token: str | None = None
        self._obtained_at: float = 0.0
        self._refresh_at: float = 0.0

    @property
    def token_endpoint(self) -> str:
        return f"{self._settings.threecx_url}/connect/token"

    def _is_token_valid(self) -> bool:
        if not self._access_token:
            return False
        return time.monotonic() < self._refresh_at

    async def invalidate_token(self) -> None:
        """Clear cached token so the next request fetches a fresh one."""
        async with self._lock:
            self._access_token = None
            self._obtained_at = 0.0
            self._refresh_at = 0.0

    async def get_token(self, force_refresh: bool = False) -> str:
        """Return a valid Bearer token, refreshing proactively or on demand."""
        if not force_refresh and self._is_token_valid():
            assert self._access_token is not None
            return self._access_token

        async with self._lock:
            if not force_refresh and self._is_token_valid():
                assert self._access_token is not None
                return self._access_token

            token, expires_in = await self._fetch_token()
            now = time.monotonic()
            # Refresh proactively at 50 min or (expires_in - 600s), whichever is sooner
            ttl = max(60.0, min(float(PROACTIVE_REFRESH_AFTER_SEC), float(expires_in) - 600.0))
            self._access_token = token
            self._obtained_at = now
            self._refresh_at = now + ttl
            logger.info("3CX OAuth2 token acquired (next proactive refresh in %.0fs)", ttl)
            return token

    async def _fetch_token(self) -> tuple[str, int]:
        if not self._settings.threecx_client_id or not self._settings.threecx_api_key:
            raise RuntimeError(
                "THREECX_CLIENT_ID and THREECX_API_KEY must be configured when MOCK_MODE=false."
            )

        response = await self._client.post(
            self.token_endpoint,
            data={
                "grant_type": "client_credentials",
                "client_id": self._settings.threecx_client_id,
                "client_secret": self._settings.threecx_api_key,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10.0,
        )
        response.raise_for_status()
        payload = response.json()
        access_token = payload.get("access_token")
        if not access_token:
            raise RuntimeError("3CX /connect/token response did not contain access_token.")
        expires_in = int(payload.get("expires_in", 3600))
        return str(access_token), expires_in

    async def request_json(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        timeout: float = 10.0,
    ) -> Any:
        """Execute an authenticated XAPI request with reactive 401 retry."""
        url = f"{self._settings.threecx_url}{path}"
        token = await self.get_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        response = await self._client.request(
            method=method,
            url=url,
            params=params,
            json=json_body,
            headers=headers,
            timeout=timeout,
        )

        if response.status_code == 401:
            logger.warning("3CX XAPI returned 401 for %s — refreshing token and retrying", path)
            token = await self.get_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            response = await self._client.request(
                method=method,
                url=url,
                params=params,
                json=json_body,
                headers=headers,
                timeout=timeout,
            )

        response.raise_for_status()
        if not response.content:
            return {}
        return response.json()
