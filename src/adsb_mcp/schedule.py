"""Scheduled routes: what a callsign is PLANNED to fly, from Virtual Radar Server's standing data.

VRS users submit and correct routes on VRS's shared SDM database; the result is published as CSV and, via
adsb.lol, as one JSON file per callsign (`/routes/{first two letters}/{CALLSIGN}.json`, 404 = unknown),
with airport names, IATA codes and coordinates. **CC0** (public domain), updated hourly.

Why it's here, next to OpenSky:
  * OpenSky gives the route a flight ACTUALLY flew, the day after. This gives the PLANNED route, NOW —
    including flights OpenSky never builds (measured: LNE1397 = SEQM-SECO, UIO to Coca, no OpenSky
    coverage there). Both are shown, labelled; neither overwrites the other.
  * Schedules are weak on cargo and charters and can be stale, so each answer carries `plausible`: the
    route touches our airport, or one of its legs passes within `PLAUSIBLE_KM` of it.

Good citizen: off unless `ADSB_SCHEDULED_ROUTES` is on. A background job looks up only callsigns our own
receiver saw (live + the last day's passes), each at most once a day (unknown ones too — negative cache),
`MAX_PER_RUN` per run with a pause between requests, and backs off on 429 / 5xx. Tools read the cache, so
they stay openWorldHint=false. Credit "VRS standing data" wherever it's shown (the board footer).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import sqlite3
import time
from typing import Any

import httpx

from .config import Settings
from .enrich import airport
from .feeder import haversine_km
from .store import get_meta, set_meta

log = logging.getLogger("adsb_mcp.schedule")

DEFAULT_BASE = "https://vrs-standing-data.adsb.lol"
TTL_S = 86400               # a known route is re-checked daily (the data updates hourly upstream)
MISSING_TTL_S = 86400       # so is an unknown callsign
ERROR_RETRY_S = 3600
MAX_PER_RUN = 60
PAUSE_S = 0.5               # between requests
RUN_EVERY_S = 300
BACKOFF_S = 3600            # after 429 / 5xx
PLAUSIBLE_KM = 300          # a leg passing this close to the airport could be what we're seeing
CREDIT = "Routes: VRS standing data (CC0)"
CALLSIGN_RE = re.compile(r"[A-Z0-9]{3,8}")


def valid(callsign: str | None) -> bool:
    return bool(callsign) and bool(CALLSIGN_RE.fullmatch(callsign))


def due(conn: sqlite3.Connection, callsigns: set[str], now: float) -> list[str]:
    """Callsigns with no cached answer, or one old enough to re-check."""
    out = []
    for cs in sorted(c for c in callsigns if valid(c)):
        row = conn.execute("SELECT status, fetched_at FROM scheduled_routes WHERE callsign = ?", (cs,)).fetchone()
        ttl = {"ok": TTL_S, "missing": MISSING_TTL_S}.get(row["status"], ERROR_RETRY_S) if row else 0
        if row is None or now - row["fetched_at"] >= ttl:
            out.append(cs)
    return out


async def refresh(settings: Settings, conn: sqlite3.Connection, http: httpx.AsyncClient,
                  callsigns: set[str], now: float | None = None, pause_s: float = PAUSE_S) -> dict[str, Any]:
    """Fetch the due callsigns (at most MAX_PER_RUN). Never raises for upstream trouble."""
    now = time.time() if now is None else now
    summary: dict[str, Any] = {"fetched": 0, "found": 0, "stopped": None}
    paused = get_meta(conn, "schedule_paused_until")
    if paused and now < float(paused):
        summary["stopped"] = "backing off"
        return summary
    for cs in due(conn, callsigns, now)[:MAX_PER_RUN]:
        try:
            r = await http.get(f"{settings.schedule_url}/routes/{cs[:2]}/{cs}.json")
        except httpx.HTTPError as e:
            summary["stopped"] = f"error: {e}"[:200]
            break
        summary["fetched"] += 1
        if r.status_code == 429 or r.status_code >= 500:
            set_meta(conn, "schedule_paused_until", now + float(r.headers.get("Retry-After") or BACKOFF_S))
            summary["stopped"] = f"HTTP {r.status_code}: backing off"
            break
        status, codes, iata, airports = "error", None, None, None
        if r.status_code == 404:
            status = "missing"
        elif r.status_code == 200:
            try:
                d = r.json()
                codes = d.get("airport_codes") or None
                iata = d.get("_airport_codes_iata") or None
                airports = json.dumps({a["icao"]: {k: a.get(k) for k in ("name", "iata", "location", "lat", "lon")}
                                       for a in d.get("_airports") or [] if a.get("icao")})
                status = "ok" if codes else "missing"
            except (ValueError, KeyError, TypeError):
                status = "error"
        summary["found"] += status == "ok"
        conn.execute("INSERT INTO scheduled_routes (callsign, status, airport_codes, iata_codes, airports_json, "
                     "fetched_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(callsign) DO UPDATE SET status = "
                     "excluded.status, airport_codes = excluded.airport_codes, iata_codes = excluded.iata_codes, "
                     "airports_json = excluded.airports_json, fetched_at = excluded.fetched_at",
                     (cs, status, codes, iata, airports, now))
        conn.commit()
        if pause_s:
            await asyncio.sleep(pause_s)
    set_meta(conn, "schedule_last_run_utc", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)))
    set_meta(conn, "schedule_last_status", summary["stopped"] or "ok")
    conn.commit()
    return summary


def _near_km(a: dict | None, b: dict | None, lat0: float, lon0: float, steps: int = 64) -> float | None:
    """Closest approach of the great-circle leg a→b to (lat0, lon0), sampled. None without coordinates."""
    if not a or not b or a.get("lat") is None or b.get("lat") is None:
        return None
    p1, l1, p2, l2 = (math.radians(v) for v in (a["lat"], a["lon"], b["lat"], b["lon"]))
    d = 2 * math.asin(math.sqrt(math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin((l2 - l1) / 2) ** 2))
    if d == 0:
        return haversine_km(a["lat"], a["lon"], lat0, lon0)
    best = None
    for i in range(steps + 1):
        f = i / steps
        A, B = math.sin((1 - f) * d) / math.sin(d), math.sin(f * d) / math.sin(d)
        x = A * math.cos(p1) * math.cos(l1) + B * math.cos(p2) * math.cos(l2)
        y = A * math.cos(p1) * math.sin(l1) + B * math.cos(p2) * math.sin(l2)
        z = A * math.sin(p1) + B * math.sin(p2)
        lat, lon = math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))
        km = haversine_km(lat, lon, lat0, lon0)
        best = km if best is None else min(best, km)
    return best


def scheduled_route(conn: sqlite3.Connection, callsign: str | None, settings: Settings) -> dict[str, Any] | None:
    """The cached planned route of a callsign, with the leg(s) touching our airport. None if unknown."""
    if not valid(callsign):
        return None
    row = conn.execute("SELECT * FROM scheduled_routes WHERE callsign = ? AND status = 'ok'", (callsign,)).fetchone()
    if row is None:
        return None
    codes = [airport(c, settings) for c in row["airport_codes"].split("-")]
    info = json.loads(row["airports_json"] or "{}")

    def place(icao: str) -> dict[str, Any]:
        a = info.get(icao) or {}
        return {"icao": icao, "iata": a.get("iata"), "city": a.get("location")}

    out: dict[str, Any] = {"route": "-".join(codes), "route_iata": row["iata_codes"],
                           "basis": "scheduled (VRS standing data)"}
    here = settings.airport_icao
    if here and here in codes:
        i = codes.index(here)
        if i > 0:
            out["arriving_from"] = place(codes[i - 1])
        if i < len(codes) - 1:
            out["departing_to"] = place(codes[i + 1])
        out["touches_airport"], out["plausible"] = True, True
    else:
        out["touches_airport"] = False
        ref = settings.airport or settings.site
        near = None
        if ref:
            legs = [(_near_km(info.get(a), info.get(b), *ref)) for a, b in zip(codes, codes[1:])]
            known = [k for k in legs if k is not None]
            near = round(min(known)) if known else None
        out["nearest_km"] = near
        out["plausible"] = near is not None and near <= PLAUSIBLE_KM
        out["legs"] = [{"from": place(a), "to": place(b)} for a, b in zip(codes, codes[1:])]
    return out


def schedule_status(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM scheduled_routes GROUP BY status").fetchall())
    return {"enabled": settings.schedule_enabled, "source": "VRS standing data (CC0)",
            "cached": {k: counts.get(k, 0) for k in ("ok", "missing", "error")},
            "last_run_utc": get_meta(conn, "schedule_last_run_utc"),
            "last_status": get_meta(conn, "schedule_last_status")}
