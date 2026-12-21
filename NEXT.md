# NEXT — adsb-mcp work queue / backlog

For the next Claude working in this repo. Read `CLAUDE.md` first (the *why*); this is the *what next*.
Follow `~/.claude/mcp-server-standard.md`. Deployment details (hosts, paths, secrets) live in the homelab
repo, never here.

## Done

- **Live tier** — `aircraft_overhead`, `aircraft_near`, `find_aircraft`. Validated against a real feeder.
- **Privacy** — `observer` (the exact site) removed from results; `reference: {"kind": ...}` instead.
- **Historical tier** — background recorder (`ADSB_POLL_SECONDS`, off by default), passes store (SQLite,
  write-through, restart-safe, outage-safe), airport reference fallback, arrival / presumed arrival /
  go-around / departure tracking, live tools reusing the recorder's snapshot, and two history tools:
  `traffic_stats`, `aircraft_history`.
- **Pass merge + approximate location** — coverage gaps reopen the pass; `ADSB_EXACT_LOCATION` opt-in.
- **Flight board** — `/board` + `/board.json` (see below).
- **OpenSky enrichment** — yesterday's passes get origin/destination (one call per airframe-day, budgeted);
  `usual_route` on live aircraft and the board, `unusual_route` on history, `traffic_stats(group_by="route")`.

## To validate on real data

- Run the recorder for a few days and check the arrival heuristics against what actually happened
  (thresholds are constants at the top of `passes.py`). Watch for: arrivals counted as `overflight`
  (approach not detected — descent threshold too strict?), `arrival_presumed` that were really
  overflights descending elsewhere, and go-arounds.
- Baro altitude is pressure altitude, not QNH: at a high airport the AGL estimate can be off by a few
  hundred feet. Landing is confirmed by `on_ground`, not altitude, for that reason.

### First week, measured (2026-10-23)

1,104 passes from 276 airframes in 6 days; peaks at 08:00 and 17–18:00 local. Outcomes: 448
`arrival_presumed`, 332 `overflight`, 323 `departure`, **0 confirmed `arrival` and 0 go-arounds** — the
receiver never sees an aircraft on the ground at SEQM, so `arrival_presumed` IS the arrival count here.
Enrichment: ~330 credits/day used, remaining reported ~4,900 — far under the cap, so the "fewer calls" idea
isn't needed at this volume yet. Roughly 40 % of eligible passes got at least one airport.

Fixed from this data: the departure rule (same daily flight split 3 departure / 4 overflight), airport
aliases (SEHI / SEAS), and distinct lookup states. Still open:
- **Correct history with enrichment**: `overflight` passes whose (aliased) origin is the airport were
  departures; destination = airport → arrival. A read-time `outcome_enriched` would fix the first week too
  (the widened rule only helps new passes). Measure after the new rule has run a week: how many remain.
- **Many routes have one end missing** (`SEQM-?` 92 passes): OpenSky didn't see the other end. Nothing to
  fix on our side; maybe show only the known end on the board (it does).
- **LNE1440 SEQM→SEQM** (21 Oct): a return to field, or a missing leg? Worth a look if it repeats.
- **N355GB** (BE30, 18 passes, always overflight): a local survey / calibration aircraft — a candidate for a
  "local / loitering" outcome if more show up.
- **One-off callsigns are the route gap**: 100+ callsigns were seen only once in the week — mostly cargo
  (ABX / LCO / LTG / GTI / LAE B763 / B744, a new flight number each trip) and GLG 16xx numbers. A
  per-callsign `usual_route` can never cover them.

### 7–15 Dec, measured (2026-12-15)

1,703 passes / 394 airframes, ~190 a day, no gaps. Presumed arrivals 717 ≈ departures 700. OpenSky no_match
42 %; scheduled routes known for 436 of 772 callsigns. The 5 Dec false go-around reads as a departure.
- **Fixed:** `unusual_route` ignored that an unknown airport isn't a difference (LNE1445 false alarms);
  `aircraft_history(outcome=...)` finds passes by outcome; an empty filter no longer says "no passes".
- **Go-arounds checked (2026-12-16): 6 since October, 5 confirmed, 1 likely.** The test that settles it: the
  same aircraft and callsign comes back for another approach. LPE2382 (7 Dec, back after 19 min), LNE1396
  (11 Nov, 12 min), ABX6011 (30 Oct, 38 min, then ~an hour of holding), AAL833 (1 Dec, ~3 h) and CMP159
  (30 Oct, ~2 h). GLG1633 (2 Dec) has no second pass but ran 3x longer than its normal arrival.
- **Built: diversions.** AAL833 and CMP159 were gone for hours under the same callsign, so they probably landed
  elsewhere and returned. Such a go-around now carries `diverted` + `returned_at`. Not covered: a flight that
  holds and leaves without trying to land, or one that returns under another callsign.
- **MEASURED 2026-12-20: holding vs loitering.** 14 of the 35 `loitering` passes are civil fixed-wing aircraft
  circling to land (12 airliners, 2 business jets); the other 21 are helicopters, military / police (ARPIA,
  FAE, AEE) and IGM628's survey flights. Rule that separates them: **not military, not rotorcraft, max ≥ 150 kt**
  → 14 of 14 right; one unclear (HCCZZ, A1, 193 kt, a 6-min 360° near the city).
  - 7 of the 14 held in bad weather at the airport (5 thunderstorms, 2 fog mornings: GLG1603 and LNE613,
    28 Nov, visibility 500 m).
  - 9 of the 14 got down to approach height (≤ ~10,400 ft) and probably LANDED, but read as loitering because the
    last reading wasn't "on approach". KLM755 (20 Dec) held 18 min, then left as a departure 2 h later.
  - 5 stayed high (16,750–26,850 ft) and left. GLG1791 (20 Dec) held 24 min and came back 2 h later: a hold
    that ended in a diversion, the case `diverted` doesn't cover.
  - `loitering` also switches off go-around counting, so a held airliner's go-around would be missed.
  - Holds inside presumed arrivals are rarer: in the latest 200, normal turning reaches 600° (median 78°;
    heavy jets from the south turn 300–360°); none reached 720°. ABX6011 (30 Oct, 2,739°) would.
  - **BUILT 2026-12-21:** outcome `holding` read on the stored `loitering` with the rule above (nothing
    rewritten); `held: true` on arrivals that turned ≥ 720°; a hold whose flight returned 1–6 h later gets
    `diverted`. Still open: check holds against the published holding fixes. Daniel: holds are usually
    flown near a VOR; the inference looks right, but the approach charts are needed to confirm it.
- The schedule can be stale: LNE1444 is listed SEGU-SKBO but 39 of 45 matched passes ended at SEQM.
- FAE452 transmits hex `800000` (India's range, probably a misconfigured transponder): OpenSky lookups by
  that hex could return someone else's flights.

### Two weeks to 6 Dec, measured (2026-12-06)

2,577 passes / 497 airframes (server moved hosts ~6 Dec without a gap). Departures 1,083 ≈ presumed
arrivals 1,049; overflights 427; 13 loitering; 4 go-arounds. OpenSky ~40 % no_match (was 51 %).
Scheduled routes: 387 callsigns known, 266 not (~59 %).
- **False go-around fixed**: LNE1445 (UIO→Lima, scheduled SEQM-SPJC) came out `go_around` on 5 Dec with
  the same climb as the days it was a departure. A departure can no longer count a go-around; past ones on
  a flight that began here read as `departure` once OpenSky confirms the origin. **The other 3 go-arounds
  (25 Nov – 5 Dec) are unchecked** — use `aircraft_history(outcome="go_around")`.
- Military / state: FAE051 (E135, 12 passes), FAE052 / FAE001 (Falcon 7X, and FAE001 also on an E135 —
  the presidential callsign moves between airframes), FAE002, FAE1031 (C-295), AEE301 / AEE472, IGM628,
  PAT007 (US Army C560), SHARK39 (C-130J). Civil helicopters: HC-CZM (B407), HC-CVK / HC-CZY (B505), HC-CRE.
- Rare: a 747-300 (3 Dec 20:52), a C-130J, a HondaJet, a PC-24, a Global 7500 and a SeaRey amphibian.

### Week of 1–7 Nov, measured (2026-11-07)

1,301 passes / 322 airframes. The previous-day window works (AAL833 MIA→UIO now matched: usual route
KMIA→SEQM 6/6). Departures 518 ≈ presumed arrivals 510. But OpenSky no_match stayed ~52 % (558 vs 525):
domestic departures (LNE1397, the GLG shuttle HC-CTX) were no_match every day — OpenSky first sees them
30+ min after takeoff, outside the 15-min slack. Fixed: same-callsign matches up to 3 h; `route_gap_min`
now recorded on every lookup. Also fixed: overflights whose route began/ended at the airport (AAL833 on
2 Nov) are corrected on read. **Next week: check no_match falls, and look at `route_gap_min` on what's
left** (no flights at all vs. flights too far off). Seen: US Navy C-40A (CNV4174, BuNo 170041) in/out
7 Nov; PAT085 (US Army King Air); AEE301; HIERRO19.

### The 27 Oct event, measured (2026-10-31)

- **Loitering works**: ARPIA formations circled the city centre for ~2 h on 26 Oct (two H145s, `e847fe` +
  FAE-1255, ~11,000° of turning each) and 27 Oct (`e847fe` + the G 120TP FAE1103 under the same callsign).
  `e847fe` is a third unregistered FAE H145. New tactical callsigns: HIERRO09, HIERR16 (sic), HIERRO26.
- **Missed**: FAE-640 (B735) flypast laps — 26 Oct a 2.4 h pass with 4,485° of turning came out
  `overflight` (spread > 15 km at jet speed). Fixed: 40 km spread for passes that reached ≥ 150 kt.
  Passes already closed keep their outcome.
- **Departures fixed**: since the widened rule, departures (418) ≈ presumed arrivals (416); overflights fell
  from ~30 % to ~21 %.
- **OpenSky no-match ~48 %**: evening arrivals (after 00:00 UTC) were never matched — the flight is filed
  under its departure day. Fixed: the query spans the previous UTC day (same 30 credits). Passes already
  marked `no_match` are not re-queried; a one-off re-check of the last 7 days is possible but would cost
  ~250 calls (~7,500 credits) — decide after a week of the new window.
- **Credit cap hit** on 31 Oct (3,000/3,000, 227 pending): ~100 airframe-days a day × 30. OpenSky still
  reported ~5,000 left, so the cap (ours) can rise — e.g. `ADSB_OPENSKY_DAILY_CREDITS=5000`.
- 2 `go_around` passes on 30 Oct — not yet checked.

### Military / state aircraft and helicopters (2026-10-25)

Seen 24–25 Oct, apparently practice for an event on **27 Oct** (expect more of it that day — a good
dataset to check the items below against):
- **FAE (Ecuadorian Air Force) helicopters fly tactical callsigns**, not FAE-xxx: ARPIA (two at once, both
  squawk 7377: `e847fc` = FAE-1254 H145, and `e847f9` — unregistered, almost certainly another FAE H145 by
  its address next to FAE's block `e847fc`–`e847ff`), HIERRO21 (FAE-1255 H145), HIERRO22 (`e847f9`).
  Long low loiters circling over the city centre (up to 43 min, ~9,000–9,500 ft pressure alt).
- Other FAE: FAE001 = FAE052 Falcon 7X (VIP), FAE-640 B735, FAE1103 Grob G 120TP (85-min training session
  overhead). AEE472 / AEE473 (`e84946` / `e84947`, unregistered, low) — likely Army aviation. PNE-220
  King Air 350 (likely national police). US military C-146A (Do 328, serial 11-3016, `ae68b5`, no callsign)
  SKBO → UIO 24 Oct, out 25 Oct.
- **Bug found:** the G 120TP's training was recorded as `go_around` with 4 go-arounds — the go-around rule
  fires on an aircraft working an area.

**Built 2026-10-25, ahead of the 27th** (items 1–3 below): readsb's military flag + `ADSB_MILITARY_PATTERNS`,
category in history + `traffic_stats(group_by="category", only="military"|"rotorcraft")`, and `loitering`
from accumulated heading change (stops the go-around misfire). After the 27th: check how many passes were
flagged, whether ARPIA / HIERRO's patrols came out `loitering`, and whether any real arrival with a holding
pattern was misread (`arrival_presumed` wins over `loitering`, so it shouldn't be).

To build (in this order; check against the 27 Oct data):
1. **Military / state flag** per pass: readsb's `dbFlags` military bit (not captured today) **plus**
   `ADSB_MILITARY_PATTERNS` (e.g. `FAE*,AEE*,HIERRO*,ARPIA*`) matched on callsign / registration — the
   patterns are what catch unregistered airframes on tactical callsigns. Expose in history; filterable.
2. **Category in history**: `category` (A7 = rotorcraft) is already stored per pass but not shown or
   groupable — add it to results and `traffic_stats(group_by="category")`, so "helicopters today" is one
   call. (Military airframes often have no `type`, so category is the reliable heli signal.)
3. **Loiter / circling detection**: accumulate absolute track change during a pass; ≥ 360° while staying
   within a small area → outcome `loitering` (patrols, training, survey flights like N355GB). Loitering
   passes must NOT feed the go-around rule. Needs a test from the G 120TP shape.

### Route coverage: plan (Daniel, 2026-10-23)

1. **Airframe fallback (local, free — build first):** when a live callsign has no usual route, use the
   *airframe's* usual route (`hex` → most common enriched route), labelled as such (`basis: "airframe"`).
   Cargo shuttles fly the same pairs under changing flight numbers.
2. **Feed adsb.lol** (Daniel, on the feeder — not this repo). Little or no Ecuador coverage today, so the
   feed helps them; and if their network covers the far-end airports (international origins), it may fill
   the `SEQM-?` / `?-SEHI` gaps. Their API is announced to require a key earned by feeding — fits the
   "earned" principle.
3. **Then measure** (1–2 weeks): share of live aircraft with a route from callsign / airframe / none, and
   of passes with one end missing. If "none" is still large, **evaluate adsb.lol's route lookup** for that
   remainder — it's hobbyist-run, so check before building: the actual endpoint and its plausibility check,
   the **licence of the route data itself** (may differ from the ODbL positions), accuracy on cargo /
   charter / multi-leg (LNE1423) against OpenSky's matched legs, and rate limits. Any tool that calls it
   live would be `openWorldHint=true`; a background job writing to the store would not change the hints.

### Field notes (Daniel, 2026-10-18 — after the first hours of the board)

- **Missed takeoffs look like overflights.** Terrain hides some departures; the receiver first sees them
  overhead as they turn south, so the outcome is `overflight`. Enrichment can correct this after the fact:
  if OpenSky's origin is our airport, it was a departure (and destination = our airport → an arrival).
  Idea: keep `outcome` as *observed* and add an `outcome_enriched` (or similar) set in `enrich._settle` —
  measure first how many overflights have origin/destination = `ADSB_AIRPORT_ICAO`.
- **Multi-leg flight numbers** (e.g. LNE1423: UIO→GYE, then GYE→Galápagos). OpenSky's `/flights/aircraft`
  reports each takeoff-to-landing **leg** as its own flight, and we match by time overlap, so a pass gets
  the leg it actually saw (UIO→GYE). `usual_route` per callsign is then "the leg seen here" — right for
  "where is it going now", but not the flight number's final destination. Check on real data that legs
  come back separately.
- **One airframe, several callsigns a day** (e.g. flights in Peru, then Ecuador, then elsewhere). Handled
  by design: passes are per airframe with their own callsign, and one OpenSky call per airframe-day
  returns all its legs, matched pass by pass. `aircraft_history` by hex shows the rotation.
- **Learning compounds**: ~80 flights/day here; the longer it runs, the better `usual_route` gets.
- **Board in Home Assistant works only on the LAN**: the iframe makes the *viewer's browser* fetch the board,
  and away from home it can't reach the LAN host (HA's own remote access only tunnels HA). Options:
  expose `/board` over https through the same proxy/tunnel as HA (it's PII-free and open, but it would then
  be a public view of the traffic around the airport), or let HA fetch `/board.json` itself with a RESTful
  sensor — then it works remotely through HA, and enables automations (747 on final, squawk 7700). If the
  sensor route is taken, consider a compact `/board/summary.json` sized for HA state attributes.

## Backlog

- **BUILT 2026-11-22: `scheduled_route`** (`schedule.py`, `ADSB_SCHEDULED_ROUTES`). Still open: compare
  scheduled vs observed (OpenSky) to flag diversions; measure how many live aircraft get a usual / scheduled
  / no route. The same upstream repo (vradarserver/standing-data, CC0) also has **airlines** (ICAO↔IATA —
  use it for the IATA flight-number search), airports, aircraft, code-blocks (ICAO address ranges →
  country / military), model-type and registration-prefixes.
- **routes.csv fallback for scheduled routes** (Daniel, 2026-11-22) — VRS is user-contributed and could
  disappear. Today there are three copies (VRS site, `vradarserver/standing-data` on GitHub, adsb.lol's
  mirror), `ADSB_SCHEDULE_URL` can be repointed, and our cache keeps everything already looked up. Add: a
  monthly download of the full `routes.csv` (~19 MB) from the GitHub repo into `/data`, used when the
  per-callsign lookup fails. CC0, so keeping and using a copy is allowed; once a month is a negligible load.
- **Scheduled routes from VRS standing-data — the best route source found so far** (2026-11-22). The
  adsb.lol `api` repo is archived (Aug 2026; the service still runs), but its route data is published
  separately: `https://vrs-standing-data.adsb.lol/` mirrors https://github.com/vradarserver/standing-data
  (crowd-sourced via Virtual Radar Server's SDM site), **CC0 upstream and mirror** — no restrictions, so it
  also settles the old "redistribution limits" worry (that was adsbdb's own claim). Updated hourly.
  - Access: per callsign `https://vrs-standing-data.adsb.lol/routes/{first 2 letters}/{CALLSIGN}.json`, or
    the whole `routes.csv` (~18.8 MB, ~630k routes: Callsign, Code, Number, AirlineCode, AirportCodes).
  - **Tested on 18 callsigns we know:** right for scheduled passenger flights, including ones OpenSky never
    gets — **LNE1397 = SEQM-SECO (Coca)**, AAL833 KMIA-SEQM, AVA108 SEQM-SKBO, DAL632 SEQM-KATL, CMP152
    MPTO-SEQM, GLG1607 SECU-SEQM, LAN710 SCEL-SKBO; multi-leg strings too (KLM751 EHAM-SEQM-SEGU-EHAM,
    LRC646 SAEZ-SEQM-MROC, UAE9915 OMDW-LEZG-MMSM-SEQM). **Weak on cargo** (GTI8050 / QTR8157 listed without
    UIO; ABX6012 missing) and some numbers missing (LNE1423, IBE0137, AEA039).
  - It's the **planned** route, live: complements OpenSky (**observed**, next day). Shape: `scheduled_route`
    beside `usual_route`; pick the leg that touches our airport from multi-leg strings; plausibility check
    (does the route pass near our area?) before showing it. Scheduled vs observed disagreeing = a
    diversion / unscheduled landing worth flagging.
  - Good-citizen: per-callsign JSON for live aircraft, cached a day (~100 small requests/day), rather than
    the 18.8 MB CSV daily — measure which is lighter. Credit "VRS standing data" on the board.
- **adsb.lol, evaluated 2026-11-22** (spec at `https://api.adsb.lol/api/openapi.json`, v0.0.2):
  - **Licence: ODbL** for the API and all data it publishes (same as OpenStreetMap): storing and reuse
    allowed with attribution; a derived database that's made public is share-alike.
  - **Quotas:** no key 500 requests/day per IP; a **feeder key is free: 7,200/day + 20 GB/month + the raw
    readsb re-api** (earned — Daniel feeds adsb.lol). 429 + `Retry-After` when over. Key in `x-api-key`.
  - **Route lookup:** `POST /api/0/routeset` with `{"planes": [{"callsign", "lat", "lng"}]}` — marked
    **free (not metered)**; position disambiguates reused callsigns. **Untested in practice:** every call
    from the dev machine returned `201` with an empty body, including the docs' own example (JBU1942) —
    either the service doesn't answer automated clients right now, or the office TLS proxy breaks POSTs
    (GETs worked). **Re-tested with the proxy off (same day): still `201`, empty** — so it's the service,
    not the network. Don't build on it; ask adsb.lol (their GitHub / Discord) whether routeset is meant for
    API clients or needs the feeder key, then re-test with the key.
  - Also there: `/v2/callsign|hex|reg|type|mil|sqk|point/...` (live positions, metered), `/1/trace/...`
    (tracks), `/api/0/airport/{icao}`. Live positions beyond our range could put inbound arrivals on the
    board early — but that's no longer only our own data, so keep it a separate, labelled tier.
  - If routeset works: use it **live** for aircraft with no `usual_route` (OpenSky is next-day only), once
    per callsign per day, cached; tools reading the cache stay `openWorld=false`. Credit "ADSB.lol (ODbL)"
    on the board footer next to the METAR credit.
- **FlightAware AeroAPI as a live enrichment** (Daniel, 2026-11-22: "can get away with not many calls if
  done properly"). Pay-per-query; **feeders get $10/month free usage** ($5 otherwise); Personal licence =
  an individual's own use → keep its data **off the open board**, and check the licence on storing before
  accumulating. Plan: only live aircraft with no usual route (and only if adsb.lol's routeset can't answer),
  once per callsign per day, with a **hard monthly spend cap under the free credit** (count calls locally;
  stop at the cap). First measure how many live aircraft per day lack a usual route — that sets the budget.

- **Search by IATA flight number** (Daniel, 2026-11-22) — aircraft broadcast the ICAO callsign (LNE1397), but
  people and consumer sites use the IATA flight number (XL1397). Add an ICAO↔IATA airline table (LNE↔XL,
  LAN↔LA, AVA↔AV, CMP↔CM, AAL↔AA, IBE↔IB, KLM↔KL, …) so `find_aircraft` / `aircraft_history` accept either,
  and results can show `flight_iata`. Candidate source: OpenFlights airlines list (ODbL) — check its
  coverage of the regional carriers seen here, or ship a small table of those. Caveat: the digits usually but
  not always match (LATAM yes; some airlines use different callsigns), so label it as derived.
- **Make recorder downtime visible in the data** (Daniel, 2026-11-22) — the server was off ~12 Nov evening →
  15 Nov 01:11, and in the history that looks the same as two days with no traffic. Have the recorder log its
  own gaps (last good poll → first good poll after a restart or outage, in `meta` or a small table), and
  have history results that cover a gap say so ("no data 12–15 Nov"). Fail loud, per the standard.
  Out of scope here: alerting on a down server is a lab concern (homelab repo), not this repo.

- **"First time seen here"** (Daniel, 2026-11-08) — flag the first pass ever of an aircraft type, for a
  highlight on the board and a Home Assistant notification. Wish list: 777-9 (B779), 737 MAX 10 (B3XM),
  A350F (code to confirm). A brand-new type may not be in the feeder's database yet and would arrive with a
  blank `type`, so also consider an alert list of watched types and a "new airframe, no type" case. The
  store already has the history to answer it; no new data needed.

- **BUILT 2026-12-16: airport METAR** (`weather.py`, `ADSB_METAR`), from NOAA directly instead of datamask
  (same data, public domain, storable).
- **MEASURED 2026-12-16: don't correct the outcome rules for QNH.** ADS-B heights read low here by ~350 ft
  (median QNH 1026; range −61 to +481 ft; 1 of 1,213 reports below 1013). Estimated from each pass's lowest
  altitude (per-poll tracks aren't stored):
  - Latest 200 departures and 200 presumed arrivals: **0 would change**, they sit far from the 5,000 / 10,000 ft
    limits.
  - Go-arounds would get WORSE: 3–4 of the 6 known ones would be lost (3 with a 7,900 ft field elevation, 4 with
    7,841). Coverage ends ~1,700 ft (uncorrected) above the field, so corrected heights land right at the
    2,000 ft limit (`GA_LOW_AGL`). That limit fits uncorrected heights; correcting would mean raising it to
    ~2,400–2,500 ft, for about the same result.
  - If anyone changes the recorder to corrected heights, move `GA_LOW_AGL` in the same commit.
  Still possible, display only: true height above the field in results (see "Exact altitudes" below).
- **October had 52 thunderstorm reports on 17 days but no hail code (GR/GS)** at the airport, though Daniel saw
  intense hail: the airport is outside the city, so METAR won't show city hail.
- **Five of the six go-arounds had a storm, wind shear or fog reported at about the same time** (checked live
  2026-12-16); ABX6011 went around just before the 30 Oct storm was reported. Wind shear is rare: 6 of 1,214
  reports, on 3 days.
- **METAR via datamask** (not used; notes kept) — https://datamask.org/api-docs, reviewed 2026-11-08.
  Open rather than earned: no key, limits unenforced ("please be reasonable"), but open only on good behaviour.
  - `GET /api/v1/metar/{icao}` (raw + decoded, incl. QNH and flight category), `/taf/{icao}` (raw only),
    `/health`. Tested once: SEQM works. Source is NOAA's tgftp feed; beta v1.
  - **Conditions:** cite "NOAA NWS · Datamask Aviation" wherever shown (each response has an `attribution`
    field); cache aggressively; email admin@datamask.org before production or high-volume use. Storing and
    redistribution are **not stated** and there's no explicit licence: ask before accumulating METARs in
    the store. "Not for flight planning or navigation."
  - **Good-citizen shape:** one airport, a background job every 15–30 min (< 100 requests/day), tools and
    the board read the cached value, so hints stay `openWorld=false` (a tool calling it live would be `true`).
  - **Why it's worth it:** QNH corrects height above the field. ADS-B altitude is pressure altitude: Q1027
    on the test call puts true altitude ~400 ft above it, the same size as the go-around and departure
    margins in `passes.py`. Also: current weather on the board, and go-arounds / diversions vs. weather.
  - **Where the credit goes** (Daniel): the board page, in its footer. The MCP tools produce data, not
    cards, so tool results only need to carry the `attribution` field through.
  - **Exact altitudes** (Daniel): QNH-corrected altitude minus a known elevation gives true height: above
    the field (airport elevation, public) and above the receiver (site elevation, known to the operator).
    A new `ADSB_SITE_ELEV_FT` would be secret-tier like `ADSB_SITE_LAT/LON`: elevation narrows down where
    the site is, so env only, never echoed.

- **Dedicated analytics tools** (if callers benefit — `traffic_stats` covers them today):
  `most_common_flights`, `seen_before`, `busiest_times`, `rarest_visitors`, `aircraft_stats`.
- **Operator / owner** — OpenSky publishes an aircraft database as a downloadable file (hex → operator,
  owner, model). Importing it periodically would name the airline with ZERO API calls. Check it's still
  offered and its licence first.
- **Validate enrichment on real data** — field names (`estDepartureAirport` / `estArrivalAirport` /
  `firstSeen` / `lastSeen`) come from OpenSky's Python client; confirm against real responses, and check
  how often airports come back null around a high-altitude airport with sparse coverage.
- **Fewer OpenSky calls as history grows** (Daniel's idea; check after a few weeks of data) — skip the
  lookup for a callsign whose usual route is already reliable (e.g. ≥ 5 passes, ≥ 90 % one route) and only
  sample it now and then (say weekly) so changes and diversions are still caught. Measure first: credits
  per day vs. how many lookups just confirmed the usual route.
- **Live route hint on the board** is the callsign's usual route; a real-time source would need a
  different (earned) API — FlightAware AeroAPI for feeders is worth a look, FR24's new API is restrictive.
- **Retention / backup tooling** — the store accumulates; a `backup` subcommand (SQLite online backup) may
  be worth it. If you add one-shot subcommands run via `docker run --rm`, bind `/data` explicitly (the
  image declares `VOLUME /data`; an unbound `--rm` run writes to a throwaway anonymous volume).

## The ambient FIDS board — `board.json` + `board.html` (the "something interesting"; Daniel, 2026-10-17)

**Built** (2026-10-18): `/board` + `/board.json` as below, `ADSB_BOARD=open|token|off`, `ADSB_AIRPORT_NAME`,
`?lang=es`, `?interval=`, `?sections=`. Arrivals include held (`arrival_presumed`) and `landed` rows from the
store. Still open: the HA RESTful-sensor idea under *Later*, and checking it on the real wall device.

An **airport arrivals / FIDS board**: an ambient display of what's overhead and arriving, to run on an old
phone/tablet on a wall **and** embedded in Home Assistant. Minimal, **client-side render**, one data source.

**Two tiny additions, both served by the existing ASGI app (alongside `/healthz`):**

1. **`GET /board.json`** — a read-only snapshot for a display, **airport-referenced** (the public reference
   point), so it carries **no site/home PII** and can stay **open** (no bearer), like `/healthz`. Built from
   the live snapshot classified by the pass/airport logic. Shape (draft):
   - `now`, `airport: {icao, name?}`
   - `overhead`: in range now, nearest first — `{hex, callsign, type, registration, altitude_ft,
     ground_speed_kt, track_deg, distance_km, bearing_deg, vertical_rate_fpm, category}`
   - `arrivals`: on approach — `{callsign, type, distance_km, altitude_ft, eta_min?, status:
     approaching|arrival_presumed}`
   - `departures`: climbing out — `{callsign, type, altitude_ft}`
   - `recent`: last few **closed** passes (just landed / departed / overflew) — the board's "just happened" row.

2. **`GET /board` (board.html)** — one **self-contained** HTML file (HTML+CSS+JS, **no build, no deps**) that
   polls `/board.json` every ~5–10 s and renders a split-flap / FIDS board **client-side** (the old device
   does the work; the server only serves JSON + the static file). **Responsive by requirement:** works
   **landscape** (wall), **portrait** (phone), and a **small iframe** (HA card) — CSS grid/flex that reflows,
   font scales, drop low-priority columns at narrow widths. One file, one breakpoint set.

**That completes it — one `board.json`, one `board.html`, two homes:**
- **Standalone:** point an old phone/tablet at `…/board` → full-screen FIDS board (the Kurena wall-panel idea
  in the homelab `someday/todo.md`).
- **In HA:** an `iframe`/webpage Lovelace card embedding the same `…/board` URL — it fits because board.html is
  responsive. (If the HA dashboard is https, serve `/board` via an https name so the browser doesn't block an
  http iframe.)

**Design rules:** airport-referenced (keeps `/board.json` PII-free + openable) · client-side render (scales to
N displays at ~zero server cost) · no front-end build or deps (sovereign, runs on anything with a browser).
*Later:* the same `/board.json` can also feed HA **entities** via a RESTful sensor — for the proactive triggers
(747-on-final push, squawk-watch) that need aircraft as entities, not a picture.
