"""Airport weather: METAR reports recorded next to the passes, so a go-around can be read against the weather.

Source: NOAA's Aviation Weather Center (`/api/data/metar`), official and keyless. NWS data is in the public
domain, so the reports can be stored and shown. NOAA keeps 30 days; older passes are covered ONCE, with one
request to the Iowa Environmental Mesonet archive (Iowa State University, also public domain).

  * A background job asks for one airport every `RUN_EVERY_S`, requesting only the hours since the last
    stored report. Tools read the store, so they stay openWorldHint=false.
  * The RAW report is stored verbatim and decoded when read: a better decoder re-reads history.
  * Off unless `ADSB_METAR` is on. Not for flight planning.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import re
import sqlite3
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from .config import Settings
from .store import get_meta, set_meta

log = logging.getLogger("adsb_mcp.weather")

NOAA_URL = "https://aviationweather.gov/api/data/metar"
ARCHIVE_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
RUN_EVERY_S = 1800           # reports are hourly, plus specials when the weather changes
BACKOFF_S = 3600             # after 429; a server error just waits for the next run
ARCHIVE_RETRY_S = 6 * 3600
MAX_HOURS = 240              # NOAA caps an answer at 400 reports; a longer gap goes to the archive
NEAR_S = 90 * 60             # a report further than this from a pass doesn't describe it
LEAD_S = 15 * 60             # a report this long before a pass still counts as during it
CREDIT = "Weather: NOAA/NWS"
STATION_RE = re.compile(r"[A-Z0-9]{4}")

_TREND = re.compile(r"\s(?:NOSIG|TEMPO|BECMG|RMK)\b.*", re.S)      # forecasts and remarks, not observations
_WIND = re.compile(r"\b(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?(KT|MPS)\b")
_VIS = re.compile(r"\s(\d{4})(?=\s|$)")
_CLOUD = re.compile(r"\b(FEW|FW|SCT|BKN|OVC|VV)(\d{3})(CB|TCU)?\b")
_TEMP = re.compile(r"\s(M?\d{2})/(M?\d{2})\b")
_QNH = re.compile(r"\bQ(\d{4})\b")
_SHEAR = re.compile(r"\bWS (ALL RWY|(?:(?:TKOF |LDG )?(?:RWY|R) ?\d{2}[LCR]?\b ?)+)")
_INHG = re.compile(r"\bA(\d{4})\b")
_WX = re.compile(r"(\+|-|VC)?(MI|PR|BC|DR|BL|SH|TS|FZ)?((?:DZ|RA|SN|SG|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC|SS|DS)*)")

WORDS = {
    "en": {"RA": "rain", "DZ": "drizzle", "SN": "snow", "SG": "snow grains", "PL": "ice pellets", "GR": "hail",
           "GS": "small hail", "UP": "precipitation", "BR": "mist", "FG": "fog", "FU": "smoke",
           "VA": "volcanic ash", "DU": "dust", "SA": "sand", "HZ": "haze", "PO": "dust whirls", "SQ": "squalls",
           "FC": "funnel cloud", "SS": "sandstorm", "DS": "dust storm", "TS": "thunderstorm", "SH": "showers",
           "+": "heavy {}", "-": "light {}", "VC": "{} nearby", "with": "with", "wind": "wind", "gust": "gusting",
           "var": "variable", "calm": "calm wind", "vis": "visibility", "ceil": "ceiling", "dry": "no rain or storms",
           "shear": "wind shear on runway {}", "shear_all": "wind shear on all runways"},
    "es": {"RA": "lluvia", "DZ": "llovizna", "SN": "nieve", "SG": "cinarra", "PL": "hielo granulado",
           "GR": "granizo", "GS": "granizo pequeño", "UP": "precipitación", "BR": "neblina", "FG": "niebla",
           "FU": "humo", "VA": "ceniza volcánica", "DU": "polvo", "SA": "arena", "HZ": "calima",
           "PO": "remolinos de polvo", "SQ": "turbonada", "FC": "tromba", "SS": "tormenta de arena",
           "DS": "tormenta de polvo", "TS": "tormenta", "SH": "chubascos", "+": "{} fuerte", "-": "{} leve",
           "VC": "{} cerca", "with": "con", "wind": "viento", "gust": "ráfagas", "var": "variable",
           "calm": "viento en calma", "vis": "visibilidad", "ceil": "techo", "dry": "sin lluvia ni tormentas",
           "shear": "cizalladura del viento en pista {}", "shear_all": "cizalladura del viento en todas las pistas"},
}


# --- decoding --------------------------------------------------------------------------------------------

def _signed(v: str) -> int:
    return -int(v[1:]) if v.startswith("M") else int(v)


def decode(raw: str) -> dict[str, Any]:
    """The observed part of a METAR. Anything not recognised is simply absent; the raw report is kept."""
    body = _TREND.sub("", " " + " ".join(raw.replace("=", " ").split()))
    out: dict[str, Any] = {}
    if m := _WIND.search(body):
        k = 1.94384 if m[4] == "MPS" else 1
        out["wind_dir"] = None if m[1] == "VRB" else int(m[1])
        out["wind_kt"] = round(int(m[2]) * k)
        if m[3]:
            out["gust_kt"] = round(int(m[3]) * k)
    if "CAVOK" in body:
        out["visibility_m"] = 10000
    elif m := _VIS.search(body):
        out["visibility_m"] = 10000 if m[1] == "9999" else int(m[1])
    layers = [(m[1], int(m[2]) * 100, m[3]) for m in _CLOUD.finditer(body)]
    ceilings = [h for cover, h, _ in layers if cover in ("BKN", "OVC", "VV")]
    if ceilings:
        out["ceiling_ft"] = min(ceilings)
    if m := _TEMP.search(body):
        out["temp_c"], out["dewpoint_c"] = _signed(m[1]), _signed(m[2])
    if m := _QNH.search(body):
        out["qnh_hpa"] = int(m[1])
    elif m := _INHG.search(body):
        out["qnh_hpa"] = round(int(m[1]) / 100 * 33.8639)
    weather = []
    for token in body.split()[1:]:
        m = _WX.fullmatch(token)
        if m and (m[2] or m[3]) and token not in weather:
            weather.append(token)
    out["weather"] = weather
    out["thunderstorm"] = any("TS" in w and not w.startswith("VC") for w in weather)
    out["hail"] = any(code in w for w in weather for code in ("GR", "GS"))
    m = _SHEAR.search(body)
    out["wind_shear"] = (re.findall(r"\d{2}[LCR]?", m[1]) or ["all"]) if m else []      # runways
    return out


def _phrase(token: str, w: dict[str, str]) -> str:
    strength, kind, what = _WX.fullmatch(token).groups()
    things = [w[what[i:i + 2]] for i in range(0, len(what or ""), 2)]
    if kind in ("TS", "SH"):
        text = w[kind] + (f" {w['with']} " + ", ".join(things) if things else "")
    else:
        text = ", ".join(things)
    return w[strength].format(text) if strength and text else text


def describe(d: dict[str, Any], lang: str = "en") -> str:
    """One plain line, e.g. "heavy thunderstorm with rain, wind 190° 10 kt, visibility 8 km, ceiling 3,300 ft"."""
    w = WORDS.get(lang, WORDS["en"])
    parts = [p for p in (_phrase(t, w) for t in d["weather"]) if p]
    if d["wind_shear"]:
        parts.append(w["shear_all"] if d["wind_shear"] == ["all"] else w["shear"].format(", ".join(d["wind_shear"])))
    parts = parts or [w["dry"]]
    if d.get("wind_kt") is not None:
        if d["wind_kt"] == 0:
            parts.append(w["calm"])
        else:
            heading = w["var"] if d["wind_dir"] is None else f"{d['wind_dir']}°"
            parts.append(f"{w['wind']} {heading} {d['wind_kt']} kt"
                         + (f" {w['gust']} {d['gust_kt']} kt" if d.get("gust_kt") else ""))
    if d.get("visibility_m") is not None and d["visibility_m"] < 10000:
        parts.append(f"{w['vis']} {d['visibility_m'] / 1000:g} km")
    if d.get("ceiling_ft"):
        parts.append(f"{w['ceil']} {d['ceiling_ft']:,} ft")
    if d.get("temp_c") is not None:
        parts.append(f"{d['temp_c']} °C")
    return ", ".join(parts)


# --- recording -------------------------------------------------------------------------------------------

def _save(conn: sqlite3.Connection, station: str, reports: list[tuple[float, str]]) -> int:
    """A correction (COR) has the same time as the report it fixes, so the newest answer wins."""
    conn.executemany("INSERT INTO metars (station, observed_at, raw) VALUES (?, ?, ?) "
                     "ON CONFLICT(station, observed_at) DO UPDATE SET raw = excluded.raw",
                     [(station, t, raw) for t, raw in reports if raw])
    return len(reports)


def _backoff(conn: sqlite3.Connection, key: str, r: httpx.Response, now: float, default: float) -> str:
    wait = r.headers.get("Retry-After") or ""
    set_meta(conn, key, now + (float(wait) if wait.isdigit() else default))
    return f"HTTP {r.status_code}"


def _waiting(conn: sqlite3.Connection, key: str, now: float) -> bool:
    until = get_meta(conn, key)
    return bool(until) and now < float(until)


async def _archive(conn: sqlite3.Connection, http: httpx.AsyncClient, station: str, since: float, now: float) -> str:
    """Every report from `since` until now, in ONE request."""
    set_meta(conn, "metar_archive_retry_at", now + ARCHIVE_RETRY_S)      # whatever happens, don't hammer it
    iso = "%Y-%m-%dT%H:%MZ"
    r = await http.get(ARCHIVE_URL, params={
        "station": station, "data": "metar", "tz": "UTC", "format": "onlycomma", "report_type": ["3", "4"],
        "sts": datetime.fromtimestamp(since - 3600, UTC).strftime(iso), "ets": datetime.fromtimestamp(now, UTC).strftime(iso)})
    if r.status_code != 200 or not r.text.startswith("station,"):
        return f"archive {_backoff(conn, 'metar_archive_retry_at', r, now, ARCHIVE_RETRY_S)}"
    reports = [(datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp(), row["metar"])
               for row in csv.DictReader(io.StringIO(r.text)) if row.get("metar") and row.get("valid")]
    _save(conn, station, reports)
    set_meta(conn, "metar_archive_from", since)
    log.info("weather archive: %d reports for %s", len(reports), station)
    return "ok"


async def refresh(settings: Settings, conn: sqlite3.Connection, http: httpx.AsyncClient,
                  now: float | None = None) -> str:
    """One run. Returns a short status, also kept in meta. Never raises for upstream trouble."""
    now = time.time() if now is None else now
    station = settings.airport_icao
    if not station or not STATION_RE.fullmatch(station):
        return "no airport"
    last = conn.execute("SELECT MAX(observed_at) FROM metars WHERE station = ?", (station,)).fetchone()[0]
    first_pass = conn.execute("SELECT MIN(first_seen) FROM passes").fetchone()[0]
    gap_h = (now - last) / 3600 if last else math.inf
    status = []
    try:
        since = None
        if last and gap_h > MAX_HOURS:
            since = last
        elif first_pass and get_meta(conn, "metar_archive_from") is None:
            since = first_pass
        if since and not _waiting(conn, "metar_archive_retry_at", now):
            status.append(await _archive(conn, http, station, since, now))
            last = conn.execute("SELECT MAX(observed_at) FROM metars WHERE station = ?", (station,)).fetchone()[0]
            gap_h = (now - last) / 3600 if last else math.inf
        if not _waiting(conn, "metar_paused_until", now):
            hours = min(MAX_HOURS, max(2, math.ceil(gap_h) + 1)) if last else MAX_HOURS
            r = await http.get(NOAA_URL, params={"ids": station, "format": "json", "hours": hours})
            if r.status_code == 200:
                _save(conn, station, [(float(m["obsTime"]), m["rawOb"]) for m in r.json()])
                status.append("ok")
            elif r.status_code == 204:              # valid, but no reports
                status.append("ok")
            else:
                status.append(_backoff(conn, "metar_paused_until", r, now, BACKOFF_S if r.status_code == 429 else 0))
    except httpx.HTTPError as e:
        status.append(f"error: {type(e).__name__}")
    except (ValueError, KeyError, TypeError) as e:
        status.append(f"unexpected answer: {type(e).__name__}")
    bad = [s for s in status if s != "ok"]
    result = "; ".join(bad) if bad else ("ok" if status else "backing off")
    set_meta(conn, "metar_last_run_utc", datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    set_meta(conn, "metar_last_status", result[:200])
    conn.commit()
    return result


# --- reading ---------------------------------------------------------------------------------------------

def weather_at(conn: sqlite3.Connection, settings: Settings, when: float) -> dict[str, Any] | None:
    """The airport report closest in time to `when`, decoded. None when none is within `NEAR_S`."""
    if not settings.airport_icao:
        return None
    row = conn.execute("SELECT observed_at, raw FROM metars WHERE station = ? AND observed_at BETWEEN ? AND ? "
                       "ORDER BY ABS(observed_at - ?) LIMIT 1",
                       (settings.airport_icao, when - NEAR_S, when + NEAR_S, when)).fetchone()
    return None if row is None else {"observed_at": row["observed_at"], "raw": row["raw"], **decode(row["raw"])}


def _severity(d: dict[str, Any]) -> tuple[bool, ...]:
    return (d["hail"], d["thunderstorm"], bool(d["wind_shear"]), any(w.startswith("+") for w in d["weather"]), bool(d["weather"]))


def weather_during(conn: sqlite3.Connection, settings: Settings, start: float, end: float) -> dict[str, Any] | None:
    """The WORST report of a pass, so a long hold isn't described by the calm after the storm (measured: CMP159,
    30 Oct, went around in a heavy thunderstorm and its 43-min pass ended in light rain). The closest report
    when none falls within the pass."""
    if not settings.airport_icao:
        return None
    found = [{"observed_at": r["observed_at"], "raw": r["raw"], **decode(r["raw"])} for r in conn.execute(
        "SELECT observed_at, raw FROM metars WHERE station = ? AND observed_at BETWEEN ? AND ? ORDER BY observed_at",
        (settings.airport_icao, start - LEAD_S, end))]
    return max(found, key=_severity) if found else weather_at(conn, settings, (start + end) / 2)


def weather_status(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    n = conn.execute("SELECT COUNT(*) FROM metars WHERE station = ?", (settings.airport_icao,)).fetchone()[0]
    return {"enabled": settings.metar_enabled, "source": "NOAA/NWS METAR", "reports": n,
            "last_run_utc": get_meta(conn, "metar_last_run_utc"), "last_status": get_meta(conn, "metar_last_status")}
