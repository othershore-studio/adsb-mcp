"""Scheduled routes (VRS standing data) against a fake server (httpx.MockTransport — no network): cache and
daily re-check, unknown callsigns cached too, back-off, unsafe callsigns never reach a URL, the leg around
our airport, plausibility for routes that don't touch it, and the tools + board showing it with the credit."""

import asyncio
import json
import time

import httpx
import pytest

from adsb_mcp import feeder as feeder_mod
from adsb_mcp.board import build_board
from adsb_mcp.config import Settings
from adsb_mcp.feeder import FeederClient, Snapshots
from adsb_mcp.schedule import CREDIT, refresh, scheduled_route
from adsb_mcp.server import build_server
from adsb_mcp.store import connect

REAL_CLIENT = httpx.AsyncClient


def ap(icao, iata, city, lat, lon):
    return {"name": city + " airport", "icao": icao, "iata": iata, "location": city, "lat": lat, "lon": lon}


SEQM = ap("SEQM", "UIO", "Quito", -0.129, -78.358)
ROUTES = {
    "LNE1397": ("SEQM-SECO", "UIO-OCC", [SEQM, ap("SECO", "OCC", "Coca", -0.463, -76.987)]),
    "KLM751": ("EHAM-SEQM-SEGU-EHAM", "AMS-UIO-GYE-AMS",
               [ap("EHAM", "AMS", "Amsterdam", 52.31, 4.76), SEQM, ap("SEGU", "GYE", "Guayaquil", -2.157, -79.884)]),
    "OVR100": ("AAAA-BBBB", "AAA-BBB", [ap("AAAA", "AAA", "South", -5.0, -78.36), ap("BBBB", "BBB", "North", 5.0, -78.36)]),
    "FAR200": ("EGLL-LFPG", "LHR-CDG", [ap("EGLL", "LHR", "London", 51.47, -0.45), ap("LFPG", "CDG", "Paris", 49.01, 2.55)]),
}


class FakeVRS:
    def __init__(self, status=None):
        self.calls: list[str] = []
        self.status = status

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req.url.path)
        if self.status:
            return httpx.Response(self.status)
        cs = req.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        assert req.url.path == f"/routes/{cs[:2]}/{cs}.json"
        if cs not in ROUTES:
            return httpx.Response(404, text="<html>not found</html>")
        codes, iata, airports = ROUTES[cs]
        return httpx.Response(200, json={"callsign": cs, "airport_codes": codes, "_airport_codes_iata": iata,
                                         "_airports": airports})


@pytest.fixture
def settings(monkeypatch, tmp_path):
    for k, v in {"ADSB_AIRPORT_ICAO": "SEQM", "ADSB_AIRPORT_LAT": "-0.129", "ADSB_AIRPORT_LON": "-78.358",
                 "ADSB_AIRPORT_ELEV_FT": "7900", "ADSB_DB": str(tmp_path / "adsb.db"),
                 "ADSB_SCHEDULED_ROUTES": "on", "ADSB_SCHEDULE_URL": "https://vrs.test/"}.items():
        monkeypatch.setenv(k, v)
    for k in ("ADSB_SITE_LAT", "ADSB_SITE_LON", "ADSB_AIRPORT_ALIASES"):
        monkeypatch.delenv(k, raising=False)
    return Settings()


def go(s, fake, callsigns, now=1_000_000.0):
    http = REAL_CLIENT(transport=httpx.MockTransport(fake), base_url="https://vrs.test")
    return asyncio.run(refresh(s, connect(s.db_path), http, set(callsigns), now=now, pause_s=0))


def test_known_unknown_and_daily_recheck(settings):
    fake = FakeVRS()
    s = go(settings, fake, {"LNE1397", "KLM751", "ABX6012"})
    assert s["fetched"] == 3 and s["found"] == 2 and settings.schedule_url == "https://vrs.test"
    go(settings, fake, {"LNE1397", "KLM751", "ABX6012"}, now=1_000_000.0 + 3600)
    assert len(fake.calls) == 3                            # cached, the unknown one too
    go(settings, fake, {"LNE1397", "KLM751", "ABX6012"}, now=1_000_000.0 + 86400)
    assert len(fake.calls) == 6                            # re-checked after a day


def test_unsafe_callsigns_never_reach_a_url(settings):
    fake = FakeVRS()
    go(settings, fake, {"../x", "lne1397", "A", "LNE 1397"})
    assert fake.calls == []


def test_backs_off_on_429(settings):
    fake = FakeVRS(status=429)
    s = go(settings, fake, {"LNE1397", "KLM751"})
    assert len(fake.calls) == 1 and "backing off" in s["stopped"]
    go(settings, fake, {"LNE1397", "KLM751"}, now=1_000_000.0 + 600)
    assert len(fake.calls) == 1


def test_leg_around_our_airport_and_plausibility(settings):
    go(settings, FakeVRS(), set(ROUTES))
    conn = connect(settings.db_path)
    lne = scheduled_route(conn, "LNE1397", settings)
    assert lne["departing_to"] == {"icao": "SECO", "iata": "OCC", "city": "Coca"} and "arriving_from" not in lne
    klm = scheduled_route(conn, "KLM751", settings)
    assert klm["arriving_from"]["city"] == "Amsterdam" and klm["departing_to"]["iata"] == "GYE"
    assert klm["route_iata"] == "AMS-UIO-GYE-AMS" and klm["plausible"]
    over = scheduled_route(conn, "OVR100", settings)
    assert over["touches_airport"] is False and over["plausible"] and over["nearest_km"] < 5
    far = scheduled_route(conn, "FAR200", settings)
    assert far["plausible"] is False and far["nearest_km"] > 5000
    assert scheduled_route(conn, "ABX6012", settings) is None


def _call(s, name, args):
    res = asyncio.run(build_server(s).call_tool(name, args))
    return json.loads([c for c in res.content if c.type == "text"][-1].text)


def test_tools_and_board_show_it_with_the_credit(settings, monkeypatch):
    go(settings, FakeVRS(), set(ROUTES))
    raws = [{"hex": "e84071", "flight": "LNE1397 ", "t": "A319", "alt_baro": 12000, "baro_rate": 2000,
             "lat": -0.10, "lon": -78.30, "seen": 0.1, "seen_pos": 0.2},
            {"hex": "4851b1", "flight": "KLM751 ", "t": "B789", "alt_baro": 14000, "baro_rate": -1200, "gs": 220,
             "lat": -0.25, "lon": -78.25, "seen": 0.1, "seen_pos": 0.2}]
    monkeypatch.setattr(feeder_mod.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"now": time.time(), "aircraft": raws})), **kw))
    a = {x["callsign"]: x for x in _call(settings, "aircraft_overhead", {})["aircraft"]}
    assert a["LNE1397"]["scheduled_route"]["departing_to"]["city"] == "Coca"
    assert a["KLM751"]["scheduled_route"]["basis"].startswith("scheduled")
    board = build_board(settings, asyncio.run(Snapshots(FeederClient(settings)).get())[0], connect(settings.db_path))
    arr = next(r for r in board["arrivals"] if r["callsign"] == "KLM751")
    assert arr["scheduled_route"]["origin"] == "EHAM" and arr["scheduled_route"]["origin_city"] == "Amsterdam"
    assert board["credits"] == [CREDIT]
