"""Phone number spam reputation checker (IPQualityScore, PhoneBlock, Tellows)."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


def normalize_phone(raw: str) -> str:
    """Keep leading '+' and digits only."""
    cleaned = raw.strip()
    has_plus = cleaned.startswith("+")
    digits = re.sub(r"\D+", "", cleaned)
    return f"+{digits}" if has_plus and digits else digits


async def check_spam_reputation(
    *,
    http_client: httpx.AsyncClient,
    settings: Settings,
    raw_number: str,
) -> dict[str, Any]:
    """Query configured spam provider (default: IPQualityScore) and return normalized result."""
    number = normalize_phone(raw_number)
    if not number:
        raise ValueError("Bitte eine gültige Rufnummer eingeben.")

    provider = settings.spam_provider.strip().lower()
    api_key = settings.spam_api_key.strip()

    if settings.mock_mode and not api_key:
        # Realistic deterministic mock preview for testing without an API key
        is_spam_demo = number.endswith(("547", "999", "666", "000"))
        score = 88 if is_spam_demo else 12
        return {
            "provider": provider or "ipqs (mock)",
            "configured": True,
            "risk_level": "high" if is_spam_demo else "low",
            "score": score,
            "score_max": 100,
            "spammer": is_spam_demo,
            "summary": (
                "Hohes Spam-Risiko (Mock-Ergebnis: VOIP / bekannte Spam-Nummer)"
                if is_spam_demo
                else "Unauffällig (Mock-Ergebnis)"
            ),
            "details": {
                "line_type": "VOIP" if is_spam_demo else "Landline",
                "carrier": "Demo Carrier",
                "country": settings.spam_default_country.upper(),
                "city": "Berlin",
                "recent_abuse": is_spam_demo,
                "voip": is_spam_demo,
            },
        }

    if not provider or not api_key:
        return {
            "provider": "none",
            "configured": False,
            "risk_level": "unknown",
            "score": 0,
            "score_max": 100,
            "spammer": False,
            "summary": "Kein externer Spam-Provider in .env konfiguriert (SPAM_PROVIDER=ipqs & SPAM_API_KEY setzen).",
            "details": {},
        }

    if provider in {"ipqs", "ipqualityscore"}:
        return await _check_ipqs(http_client, api_key, number, settings.spam_default_country.upper())
    if provider == "phoneblock":
        return await _check_phoneblock(http_client, api_key, number)
    if provider == "tellows":
        return await _check_tellows(http_client, api_key, settings.spam_partner_id, number)

    raise ValueError(f"Unbekannter SPAM_PROVIDER: {provider} (erlaubt: ipqs, phoneblock, tellows)")


async def _check_ipqs(
    http_client: httpx.AsyncClient, api_key: str, number: str, default_country: str
) -> dict[str, Any]:
    url = f"https://www.ipqualityscore.com/api/json/phone/{api_key}/{number}"
    params = {"country[]": default_country} if not number.startswith("+") else None
    resp = await http_client.get(url, params=params, timeout=10.0)
    resp.raise_for_status()
    data = resp.json()
    if data.get("success") is False:
        raise RuntimeError(str(data.get("message") or "IPQualityScore Anfrage fehlgeschlagen."))

    score = int(data.get("fraud_score") or 0)
    spammer = bool(data.get("spammer", False))
    risky = bool(data.get("risky", False))
    recent_abuse = bool(data.get("recent_abuse", False))
    voip = bool(data.get("VOIP", False))

    if spammer or recent_abuse or score >= 75:
        risk_level = "high"
        label = "Hohes Spam-/Betrugsrisiko"
    elif risky or score >= 45:
        risk_level = "medium"
        label = "Verdächtig / Erhöhtes Risiko"
    else:
        risk_level = "low"
        label = "Unauffällig"

    flags = [f for f, active in [("Spammer", spammer), ("Recent Abuse", recent_abuse), ("VOIP", voip), ("Risky", risky)] if active]
    summary = f"{label} (Score {score}/100" + (f" · {', '.join(flags)}" if flags else "") + ")"

    return {
        "provider": "IPQualityScore",
        "configured": True,
        "risk_level": risk_level,
        "score": score,
        "score_max": 100,
        "spammer": spammer,
        "summary": summary,
        "details": {
            "line_type": str(data.get("line_type") or "—"),
            "carrier": str(data.get("carrier") or "—"),
            "country": str(data.get("country") or "—"),
            "city": str(data.get("city") or "—"),
            "recent_abuse": recent_abuse,
            "voip": voip,
            "active": data.get("active"),
        },
    }


async def _check_phoneblock(
    http_client: httpx.AsyncClient, api_key: str, number: str
) -> dict[str, Any]:
    resp = await http_client.get(
        f"https://phoneblock.net/phoneblock/api/num/{number}",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        timeout=10.0,
    )
    resp.raise_for_status()
    data = resp.json()
    votes = int(data.get("votes") or 0)
    risk_level = "high" if votes >= 4 else ("medium" if votes >= 1 else "low")
    return {
        "provider": "PhoneBlock",
        "configured": True,
        "risk_level": risk_level,
        "score": min(100, votes * 15),
        "score_max": 100,
        "spammer": votes >= 4,
        "summary": f"PhoneBlock: {votes} Spam-Meldungen" + (f" ({data.get('rating')})" if data.get("rating") else ""),
        "details": {"votes": votes, "rating": str(data.get("rating") or "—")},
    }


async def _check_tellows(
    http_client: httpx.AsyncClient, api_key: str, partner_id: str, number: str
) -> dict[str, Any]:
    resp = await http_client.get(
        f"https://www.tellows.de/basic/num/{number}",
        params={"json": "1", "partner": partner_id, "apikey": api_key},
        timeout=10.0,
    )
    resp.raise_for_status()
    t = (resp.json() or {}).get("tellows") or {}
    score = int(t.get("score") or 5)
    risk_level = "high" if score >= 7 else ("medium" if score == 6 else "low")
    return {
        "provider": "Tellows",
        "configured": True,
        "risk_level": risk_level,
        "score": score,
        "score_max": 9,
        "spammer": score >= 7,
        "summary": f"Tellows Score {score}/9 ({t.get('callerTypes', {}).get('caller', [{}])[0].get('name', 'Unbekannt') if isinstance(t.get('callerTypes'), dict) else 'Geprüft'})",
        "details": {"comments": int(t.get("comments") or 0), "location": str(t.get("location") or "—")},
    }
