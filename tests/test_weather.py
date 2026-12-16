"""Airport weather (METAR) and diversions. Fake NOAA + archive (httpx.MockTransport — no network): one archive
request for the past, then only the hours since the last report; back-off; decoding real SEQM reports, incl.
the 30 Oct 2026 storm; weather beside the passes, the live tool and the board; `diverted` go-arounds."""

import asyncio
import json
import time
from datetime import UTC, datetime

import httpx
import pytest

from adsb_mcp import feeder as feeder_mod
from adsb_mcp.board import build_board
from adsb_mcp.config import Settings
from adsb_mcp.server import build_server
from adsb_mcp.store import connect
from adsb_mcp.weather import CREDIT, decode, describe, refresh, weather_at, weather_during

REAL_CLIENT = httpx.AsyncClient
STORM = "COR SEQM 302225Z 19010KT 8000 +TSRA FEW030CB BKN033 OVC080 15/13 Q1025 BECMG AT2310 RA RMK A3026"
CALM = "METAR SEQM 160500Z 11006KT 9999 FEW033 SCT200 14/12 Q1025 NOSIG RMK A3028"
H = 3600


def epoch(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp()


class FakeWeather:
    def __init__(self, archive=(), noaa=(), status=200):
        self.archive, self.noaa, self.status = archive, noaa, status
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, req):
        host = req.url.host
        self.calls.append((host, dict(req.url.params)))
        if self.status != 200:
            return httpx.Response(self.status)
        if "iastate" in host:
            return httpx.Response(200, text="station,valid,metar\n" + "".join(
                f"SEQM,{when},{raw}\n" for when, raw in self.archive))
        return httpx.Response(200, json=[{"obsTime": int(t), "rawOb": raw} for t, raw in self.noaa])

    def to(self, host):
        return [p for h, p in self.calls if host in h]


@pytest.fixture
def settings(monkeypatch, tmp_path):
    for k, v in {"ADSB_AIRPORT_ICAO": "SEQM", "ADSB_AIRPORT_LAT": "-0.129", "ADSB_AIRPORT_LON": "-78.358",
                 "ADSB_AIRPORT_ELEV_FT": "7900", "ADSB_DB": str(tmp_path / "adsb.db"), "ADSB_METAR": "on",
                 "ADSB_POLL_SECONDS": "15"}.items():
        monkeypatch.setenv(k, v)
    for k in ("ADSB_SITE_LAT", "ADSB_SITE_LON", "ADSB_AIRPORT_ALIASES", "ADSB_TZ"):
        monkeypatch.delenv(k, raising=False)
    return Settings()


def go(s, fake, now):
    http = REAL_CLIENT(transport=httpx.MockTransport(fake))
    return asyncio.run(refresh(s, connect(s.db_path), http, now=now))


def add_pass(conn, hx, callsign, start, end, outcome):
    conn.execute("INSERT INTO passes (hex, callsign, type, first_seen, last_seen, last_in_zone, points, open, "
                 "reference, outcome) VALUES (?, ?, 'A320', ?, ?, ?, 5, 0, 'airport', ?)",
                 (hx, callsign, start, end, end, outcome))
    conn.commit()


def add_metar(conn, when, raw):
    conn.execute("INSERT INTO metars VALUES ('SEQM', ?, ?)", (when, raw))
    conn.commit()


def _call(s, name, args):
    res = asyncio.run(build_server(s).call_tool(name, args))
    return json.loads([c for c in res.content if c.type == "text"][-1].text)


# --- decoding ---------------------------------------------------------------------------------------------

def test_the_30_october_storm():
    d = decode(STORM)
    assert d["weather"] == ["+TSRA"] and d["thunderstorm"] and not d["hail"]
    assert (d["wind_dir"], d["wind_kt"], d["visibility_m"], d["ceiling_ft"]) == (190, 10, 8000, 3300)
    assert (d["temp_c"], d["dewpoint_c"], d["qnh_hpa"]) == (15, 13, 1025)
    assert describe(d) == "heavy thunderstorm with rain, wind 190° 10 kt, visibility 8 km, ceiling 3,300 ft, 15 °C"
    assert describe(d, "es").startswith("tormenta con lluvia fuerte, viento 190° 10 kt")


@pytest.mark.parametrize("raw, summary", [
    (CALM, "no rain or storms, wind 110° 6 kt, 14 °C"),
    ("SEQM 301900Z 34024G35KT 9999 VCSH SCT033TCU BKN300 22/13 Q1022", "showers nearby, wind 340° 24 kt gusting 35 kt"),
    ("SEQM 310200Z 00000KT 4000 -RA BCFG FEW002 BKN030 M02/M05 Q1029 TEMPO 3000 RA", "light rain, fog, calm wind"),
    ("SEQM 302225Z VRB06KT 2000 +TSRAGR OVC010 12/11 Q1025", "heavy thunderstorm with rain, hail, wind variable 6 kt"),
    ("SEQM 302225Z 19010KT CAVOK VA 12/11 Q1025 RERA", "volcanic ash, wind 190° 10 kt"),
])
def test_descriptions(raw, summary):
    assert describe(decode(raw)).startswith(summary)


def test_forecasts_and_remarks_are_not_observed_weather():
    d = decode("SEQM 302142Z 30006KT 9999 VCSH BKN033 17/13 Q1023 TEMPO TSRAGR RMK A3023 TS")
    assert d["weather"] == ["VCSH"] and not d["thunderstorm"] and not d["hail"]
    assert decode("SEQM 1200Z 00000KT 9999 VCTS 10/M01 Q1020")["thunderstorm"] is False        # nearby, not here
    assert decode("complete nonsense")["weather"] == []


@pytest.mark.parametrize("group, runways, text", [
    ("WS R36", ["36"], "wind shear on runway 36"),
    ("WS RWY18L RWY36R", ["18L", "36R"], "wind shear on runway 18L, 36R"),
    ("WS ALL RWY", ["all"], "wind shear on all runways"),
])
def test_wind_shear(group, runways, text):
    d = decode(f"SEQM 111616Z VRB04KT 9999 FEW040 BKN300 25/07 Q1027 {group} NOSIG RMK A3034")
    assert d["wind_shear"] == runways
    assert describe(d) == f"{text}, wind variable 4 kt, ceiling 30,000 ft, 25 °C"
    assert describe(d, "es").startswith("cizalladura del viento en")
    assert decode(CALM)["wind_shear"] == [] and decode(CALM + " WS R36")["wind_shear"] == []      # remarks don't count


def test_wind_shear_outranks_rain_and_alerts_the_board(settings):
    conn = connect(settings.db_path)
    t = time.time()
    shear = "SEQM 111616Z VRB04KT 9999 FEW040 25/07 Q1027 WS R36 NOSIG"
    add_metar(conn, t - 600, shear)
    add_metar(conn, t - 60, "SEQM 111630Z 19010KT 9999 +RA BKN033 15/13 Q1025")
    assert weather_during(conn, settings, t - 700, t)["raw"] == shear
    assert build_board(settings, {"now": t - 600, "aircraft": []}, conn)["weather"]["alert"] is True


# --- recording --------------------------------------------------------------------------------------------

def test_one_archive_request_then_only_the_missing_hours(settings):
    start = epoch("2026-10-30 22:00")
    now = epoch("2026-12-16 05:10")
    add_pass(connect(settings.db_path), "0c2065", "CMP159", start, start + 900, "go_around")
    fake = FakeWeather(archive=[("2026-10-30 22:25", STORM)], noaa=[(epoch("2026-12-16 05:00"), CALM)])
    assert go(settings, fake, now) == "ok"
    (archive,) = fake.to("iastate")
    assert archive["sts"] == "2026-10-30T21:00Z" and archive["station"] == "SEQM"
    assert fake.to("aviationweather")[0]["hours"] == "240"                                    # the archive's last was old
    go(settings, fake, now + 1800)
    assert len(fake.to("iastate")) == 1 and fake.to("aviationweather")[1]["hours"] == "2"
    conn = connect(settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM metars").fetchone()[0] == 2                     # no duplicates
    assert weather_at(conn, settings, start + 900)["raw"] == STORM                            # verbatim
    assert weather_at(conn, settings, start + 10 * H) is None                                 # too far off


def test_a_long_outage_goes_back_to_the_archive(settings):
    conn = connect(settings.db_path)
    t = epoch("2026-12-01 00:00")
    add_pass(conn, "e80001", "X1", t, t + 60, "overflight")
    go(settings, FakeWeather(noaa=[(t, CALM)]), t + 600)
    fake = FakeWeather()
    go(settings, fake, t + 15 * 24 * H)
    assert fake.to("iastate")[0]["sts"] == "2026-11-30T23:00Z"


def test_backs_off_when_refused(settings):
    t = epoch("2026-12-01 00:00")
    add_pass(connect(settings.db_path), "e80001", "X1", t, t + 60, "overflight")
    fake = FakeWeather(status=429)
    assert "429" in go(settings, fake, t + H)
    assert len(fake.calls) == 2
    assert go(settings, fake, t + H + 600) == "backing off" and len(fake.calls) == 2


def test_a_server_error_is_retried_on_the_next_run(settings):
    t = epoch("2026-12-01 00:00")
    assert "502" in go(settings, FakeWeather(status=502), t)
    fake = FakeWeather(noaa=[(t, CALM)])
    assert go(settings, fake, t + 1800) == "ok" and len(fake.to("aviationweather")) == 1


def test_a_long_pass_gets_its_worst_report(settings):
    # CMP159, 30 Oct: storm at 22:25, went around at about 22:40, pass over at 23:14 in light rain.
    conn = connect(settings.db_path)
    add_metar(conn, epoch("2026-10-30 22:00"), "SEQM 302200Z 20006KT 9999 TS VCSH FEW030CB 17/12 Q1024 TEMPO TSRA")
    add_metar(conn, epoch("2026-10-30 22:25"), STORM)
    add_metar(conn, epoch("2026-10-30 23:10"), "SEQM 302310Z 19010KT 9999 -RA SCT033 13/12 Q1025 RETSRA NOSIG")
    start, end = epoch("2026-10-30 22:30"), epoch("2026-10-30 23:14")
    assert weather_during(conn, settings, start, end)["raw"] == STORM
    quiet = epoch("2026-10-31 00:20")                           # nothing within this one: the closest report
    assert weather_during(conn, settings, quiet, quiet + 60)["raw"].startswith("SEQM 302310Z")


# --- weather and diversions beside the passes ---------------------------------------------------------------

@pytest.fixture
def evening(settings):
    conn = connect(settings.db_path)
    t = int(time.time()) - 3 * 86400
    add_pass(conn, "a32bf5", "AAL833", t, t + 760, "go_around")                  # 1 Dec: away for 2 h 47...
    add_pass(conn, "a32bf5", "AAL833", t + 760 + 10040, t + 11300, "overflight")  # ...and back
    add_pass(conn, "e8026d", "LPE2382", t, t + 500, "go_around")                 # 7 Dec: a second try...
    add_pass(conn, "e8026d", "LPE2382", t + 500 + 1150, t + 2250, "arrival_presumed")   # ...19 min later
    add_pass(conn, "a7beea", "GLG1633", t, t + 600, "go_around")                 # its next pass is another flight
    add_pass(conn, "a7beea", "GLG1602", t + 6000, t + 6200, "departure")
    add_metar(conn, t + 600, STORM)
    return settings


def test_a_flight_back_hours_later_was_diverted(evening):
    d = _call(evening, "aircraft_history", {"outcome": "diverted"})
    assert [p["callsign"] for p in d["passes"]] == ["AAL833"] and d["total_passes"] == 1
    assert d["passes"][0]["diverted"] is True and d["passes"][0]["returned_at"]
    around = _call(evening, "aircraft_history", {"outcome": "go_around"})["passes"]
    assert {p["callsign"]: p.get("diverted", False) for p in around} == {
        "AAL833": True, "LPE2382": False, "GLG1633": False}                      # a diversion is still a go-around


def test_weather_beside_a_pass_and_recorder_health(evening):
    d = _call(evening, "aircraft_history", {"query": "AAL833"})
    back, around = d["passes"]
    assert around["weather"]["summary"].startswith("heavy thunderstorm with rain") and around["weather"]["raw"] == STORM
    assert "weather" not in back                                                  # no report near it: absent, not guessed
    assert d["recorder"]["weather"]["enabled"] is True and d["recorder"]["weather"]["reports"] == 1


def test_weather_now_in_the_live_tool_and_on_the_board(settings, monkeypatch):
    now = time.time()
    conn = connect(settings.db_path)
    add_metar(conn, now - 600, STORM)
    monkeypatch.setattr(feeder_mod.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"now": now, "aircraft": []})), **kw))
    w = _call(settings, "aircraft_overhead", {})["airport_weather"]
    assert w["airport"] == "SEQM" and w["credit"] == CREDIT and "thunderstorm" in w["summary"]
    board = build_board(settings, {"now": now, "aircraft": []}, conn)
    assert board["weather"]["alert"] is True and "tormenta" in board["weather"]["es"] and CREDIT in board["credits"]
    assert build_board(settings, {"now": now + 5 * H, "aircraft": []}, conn)["weather"] is None     # stale: hidden
