"""Security utilities: SSRF protection, CSV formula sanitization, auth rate limiting, path checks."""

from __future__ import annotations

import ipaddress
import re
import socket
import time
from collections import deque
from typing import Any
from urllib.parse import quote, urlparse

# Valid E.164 / formatted phone numbers or plain signed numbers (safe in CSV)
_SAFE_SIGNED_RE = re.compile(r"^[+-][0-9][0-9 ()/.-]*$")

# Strict caller-ID allowlist for BlackListNumbers OData key (no /, \, ?, #, ..)
_SAFE_CALLER_ID_RE = re.compile(r"^[A-Za-z0-9+*_. -]{1,64}$")


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection (CSV/DDE) while keeping valid phone numbers intact."""
    if value is None:
        return ""
    s = str(value)
    if not s:
        return ""
    first = s[0]
    if first in ("=", "@", "\t", "\r", "\n"):
        return "'" + s
    if first in ("+", "-") and not _SAFE_SIGNED_RE.match(s):
        return "'" + s
    return s


def sanitize_blacklist_number_id(number_id: str) -> str:
    """Validate and URL-encode a BlackListNumbers OData key to prevent path traversal."""
    cleaned = number_id.strip()
    if not cleaned or ".." in cleaned or not _SAFE_CALLER_ID_RE.match(cleaned):
        raise ValueError("Ungültige Rufnummern-ID (unzulässige Zeichen).")
    escaped = cleaned.replace("'", "''")
    return quote(escaped, safe="")


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_private_lan: bool) -> bool:
    if (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or ip_obj.is_reserved
    ):
        return True
    if not allow_private_lan and ip_obj.is_private:
        return True
    return False


def validate_outbound_url(
    url: str,
    *,
    allow_private_lan: bool = True,
    resolve_dns: bool = False,
) -> str:
    """Validate an outbound HTTP(S) URL against SSRF to loopback, metadata, and invalid schemes."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("URL darf nicht leer sein.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL muss mit http:// oder https:// beginnen.")
    if parsed.username or parsed.password:
        raise ValueError("URL darf keine eingebetteten Zugangsdaten enthalten.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL enthält keinen gültigen Hostnamen.")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
        raise ValueError("Lokale Loopback-Ziele (localhost) sind nicht erlaubt.")

    # Check literal IP addresses immediately
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_forbidden_ip(ip_obj, allow_private_lan=allow_private_lan):
            raise ValueError(f"Ziel-IP {host} ist aus Sicherheitsgründen blockiert (Loopback/Metadata/Reserviert).")
        return cleaned

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError(f"Host '{host}' konnte nicht aufgelöst werden: {exc}") from exc
        for info in infos:
            addr_str = info[4][0]
            try:
                resolved_ip = ipaddress.ip_address(addr_str)
            except ValueError:
                continue
            if _is_forbidden_ip(resolved_ip, allow_private_lan=allow_private_lan):
                raise ValueError(f"Host '{host}' löst auf eine blockierte Ziel-IP auf.")

    return cleaned


class AuthRateLimiter:
    """In-memory sliding-window rate limiter for failed admin authentication attempts."""

    def __init__(self, max_failures: int = 10, window_seconds: float = 60.0) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        dq = self._failures.get(key)
        if dq is None:
            return deque()
        cutoff = now - self.window_seconds
        while dq and dq[0] < cutoff:
            dq.popleft()
        if not dq:
            self._failures.pop(key, None)
        return dq

    def is_blocked(self, key: str) -> bool:
        now = time.monotonic()
        dq = self._prune(key, now)
        return len(dq) >= self.max_failures

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        dq = self._prune(key, now)
        dq.append(now)
        self._failures[key] = dq
        # Keep map bounded under distributed scans
        if len(self._failures) > 2048:
            oldest_key = next(iter(self._failures))
            self._failures.pop(oldest_key, None)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)
