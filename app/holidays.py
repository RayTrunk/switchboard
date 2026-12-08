"""German public holidays fetcher (by Bundesland) and 3CX V20 Holiday sync."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import httpx

from app.auth import TokenManager

logger = logging.getLogger(__name__)

BUNDESLAENDER: dict[str, str] = {
    "BW": "Baden-Württemberg",
    "BY": "Bayern",
    "BE": "Berlin",
    "BB": "Brandenburg",
    "HB": "Bremen",
    "HH": "Hamburg",
    "HE": "Hessen",
    "MV": "Mecklenburg-Vorpommern",
    "NI": "Niedersachsen",
    "NW": "Nordrhein-Westfalen",
    "RP": "Rheinland-Pfalz",
    "SL": "Saarland",
    "SN": "Sachsen",
    "ST": "Sachsen-Anhalt",
    "SH": "Schleswig-Holstein",
    "TH": "Thüringen",
}


async def fetch_german_holidays(
    http_client: httpx.AsyncClient, year: int, state_code: str
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch public holidays for a German Bundesland via feiertage-api.de (fallback: nager.at)."""
    code = state_code.strip().upper()
    if code not in BUNDESLAENDER:
        raise ValueError(f"Unbekanntes Bundesland: {state_code}")

    # Primary: feiertage-api.de
    try:
        resp = await http_client.get(
            "https://feiertage-api.de/api/",
            params={"jahr": str(year), "nur_land": code},
            timeout=10.0,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and data:
            items: list[dict[str, Any]] = []
            for name, info in data.items():
                if not isinstance(info, dict) or not info.get("datum"):
                    continue
                d = date.fromisoformat(str(info["datum"]))
                items.append(
                    {
                        "name": str(name).strip(),
                        "date": d.isoformat(),
                        "day": d.day,
                        "month": d.month,
                        "year": d.year,
                        "note": str(info.get("hinweis") or "").strip(),
                    }
                )
            items.sort(key=lambda x: x["date"])
            return "feiertage-api.de", items
    except Exception as exc:
        logger.warning("feiertage-api.de failed (%s) — trying nager.at fallback", exc)

    # Fallback: date.nager.at
    resp = await http_client.get(
        f"https://date.nager.at/api/v3/PublicHolidays/{year}/DE",
        timeout=10.0,
    )
    resp.raise_for_status()
    rows = resp.json()
    items = []
    county_key = f"DE-{code}"
    for row in rows:
        is_global = bool(row.get("global", False))
        counties = row.get("counties") or []
        if not is_global and county_key not in counties:
            continue
        d = date.fromisoformat(str(row["date"]))
        items.append(
            {
                "name": str(row.get("localName") or row.get("name") or "").strip(),
                "date": d.isoformat(),
                "day": d.day,
                "month": d.month,
                "year": d.year,
                "note": "" if is_global else f"Regional ({BUNDESLAENDER[code]})",
            }
        )
    items.sort(key=lambda x: x["date"])
    return "date.nager.at", items


def _holiday_exists_in_group(
    existing_3cx: list[dict[str, Any]],
    group: str,
    day: int,
    month: int,
    year: int,
) -> bool:
    for h in existing_3cx:
        h_group = str(h.get("Group") or "").strip()
        if h_group != group:
            continue
        h_day = int(h.get("Day") or 0)
        h_month = int(h.get("Month") or 0)
        h_year = int(h.get("Year") or 0)
        h_rec = bool(h.get("IsRecurrent", False))
        if h_day == day and h_month == month and (h_rec or h_year == 0 or h_year == year):
            return True
    return False


def annotate_with_existing(
    holidays: list[dict[str, Any]],
    existing_3cx: list[dict[str, Any]],
    target_groups: list[str],
) -> list[dict[str, Any]]:
    """Mark each holiday with whether it already exists in the selected 3CX groups."""
    annotated = []
    for h in holidays:
        present_in = [
            g for g in target_groups
            if _holiday_exists_in_group(existing_3cx, g, h["day"], h["month"], h["year"])
        ]
        all_exist = bool(target_groups) and len(present_in) == len(target_groups)
        annotated.append(
            {
                **h,
                "already_exists": all_exist,
                "existing_count": len(present_in),
                "target_count": len(target_groups),
            }
        )
    return annotated


async def push_holidays_to_3cx(
    *,
    token_manager: TokenManager,
    holidays: list[dict[str, Any]],
    target_groups: list[str],
    existing_3cx: list[dict[str, Any]],
    holiday_prompt: str = "",
    mock_mode: bool = False,
) -> dict[str, Any]:
    """Create selected holidays per 3CX Group via POST /xapi/v1/Holidays (skipping duplicates)."""
    created = 0
    skipped = 0
    errors: list[str] = []

    for group in target_groups:
        for h in holidays:
            day = int(h["day"])
            month = int(h["month"])
            year = int(h["year"])
            name = str(h["name"]).strip()[:60]
            if _holiday_exists_in_group(existing_3cx, group, day, month, year):
                skipped += 1
                continue

            if mock_mode:
                created += 1
                continue

            payload = {
                "Name": name,
                "Group": group,
                "Day": day,
                "Month": month,
                "Year": year,
                "DayEnd": day,
                "MonthEnd": month,
                "YearEnd": year,
                "IsRecurrent": False,
                "TimeOfStartDate": "PT0S",
                "TimeOfEndDate": "PT23H59M59S",
                "HolidayPrompt": holiday_prompt.strip(),
            }
            try:
                await token_manager.request_json(
                    "POST",
                    "/xapi/v1/Holidays",
                    json_body=payload,
                    timeout=10.0,
                )
                created += 1
            except Exception as exc:
                errors.append(f"{group} / {name} ({day:02d}.{month:02d}.{year}): {exc}")

    return {"created": created, "skipped": skipped, "errors": errors}
