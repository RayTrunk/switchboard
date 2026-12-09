"""Multi-country public holidays fetcher (feiertage-api.de + Nager.Date) & 3CX sync."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import httpx

from app.auth import TokenManager

logger = logging.getLogger(__name__)

COUNTRY_NAMES: dict[str, str] = {
    "DE": "Germany (Deutschland)",
    "AT": "Austria (Österreich)",
    "CH": "Switzerland (Schweiz)",
    "US": "United States",
    "GB": "United Kingdom",
    "NL": "Netherlands",
    "BE": "Belgium",
    "FR": "France",
    "IT": "Italy",
    "ES": "Spain",
    "PL": "Poland",
    "CZ": "Czechia",
    "DK": "Denmark",
    "SE": "Sweden",
    "NO": "Norway",
    "AU": "Australia",
    "CA": "Canada",
    "IE": "Ireland",
    "LU": "Luxembourg",
}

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


async def fetch_public_holidays(
    http_client: httpx.AsyncClient,
    year: int,
    country_code: str = "DE",
    region_code: str = "",
) -> tuple[str, list[dict[str, Any]], list[dict[str, str]]]:
    """
    Fetch public holidays for any supported country (204 countries via Nager.Date;
    Germany also uses feiertage-api.de as primary for detailed German notes).
    Returns: (source_name, holidays_list, available_regions_list).
    """
    cc = country_code.strip().upper()
    rc = region_code.strip().upper()
    if len(cc) != 2:
        raise ValueError(f"Ungültiger Ländercode: {country_code}")

    # Germany primary: feiertage-api.de when a German Bundesland is selected
    if cc == "DE":
        de_regions = [{"code": k, "name": f"{k} — {v}"} for k, v in BUNDESLAENDER.items()]
        short_rc = rc.replace("DE-", "") if rc.startswith("DE-") else rc
        if short_rc in BUNDESLAENDER:
            try:
                resp = await http_client.get(
                    "https://feiertage-api.de/api/",
                    params={"jahr": str(year), "nur_land": short_rc},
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
                    return "feiertage-api.de", items, de_regions
            except Exception as exc:
                logger.warning("feiertage-api.de failed (%s) — falling back to date.nager.at", exc)

    # Universal: date.nager.at (204 countries, free, no API key)
    resp = await http_client.get(
        f"https://date.nager.at/api/v3/PublicHolidays/{year}/{cc}",
        timeout=10.0,
    )
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        return "date.nager.at", [], []

    # Discover all regional county codes returned for this country
    county_codes = sorted(
        {str(cnt) for row in rows for cnt in (row.get("counties") or []) if cnt}
    )
    if cc == "DE":
        regions = [{"code": k, "name": f"{k} — {v}"} for k, v in BUNDESLAENDER.items()]
    else:
        regions = [{"code": c, "name": c} for c in county_codes]

    # Normalize target county key (e.g. BY -> DE-BY, or AT-9 -> AT-9)
    full_rc = f"{cc}-{rc}" if (rc and "-" not in rc) else rc

    items = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        is_global = bool(row.get("global", False))
        counties = [str(c).upper() for c in (row.get("counties") or [])]
        if full_rc:
            if not is_global and full_rc not in counties:
                continue
        else:
            # No region selected: include nationwide holidays only (or all if country has no global flag)
            if not is_global and any(bool(r.get("global", False)) for r in rows):
                continue

        d = date.fromisoformat(str(row["date"]))
        name = str(row.get("localName") or row.get("name") or "").strip()
        key = (d.isoformat(), name)
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "name": name,
                "date": d.isoformat(),
                "day": d.day,
                "month": d.month,
                "year": d.year,
                "note": "" if is_global else f"Regional ({full_rc or cc})",
            }
        )
    items.sort(key=lambda x: x["date"])
    return "date.nager.at", items, regions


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
