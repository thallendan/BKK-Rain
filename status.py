#!/usr/bin/env python3
"""
status.py

Builds status.json: one small summary per Bangkok weather site, for the hub page
(index.html) and the shared nav bar (bkk-nav.js).

Reads (local, written earlier by fetch_data.py and your monsoon script):
    data.json       macro page: teleconnections, dams, Pak Nam tide
    monsoon.json    monsoon page: 850 hPa winds, model rain, cyclones

Fetches (CloudFront, the same feeds the pages themselves read):
    bma-rain-latest.json, outlying-rain-latest.json   rain gauge page
    klongmap-latest.json                              klong page + HydroView
    master_water_level_data.json                      HydroView

Rules:
  * Nothing is simulated. A feed that cannot be read gives level "unknown".
  * Levels: unknown < normal < watch < warning < critical.
  * "stale" means the underlying data is older than the site's max_age_min.
    The hub re-checks this in the browser, so a stale status.json cannot show
    a false "Normal".
  * Python standard library only.
"""

import json
import os
import re
import ssl
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

OUTPUT_FILE = "status.json"
HISTORY_FILE = "history.json"
HISTORY_POINTS = 168          # hourly points kept: 7 days
DATA_JSON = "data.json"
MONSOON_JSON = "monsoon.json"

CDN = "https://d2jyi6rznjny0r.cloudfront.net/"
URL_BMA = CDN + "bma-rain-latest.json"
URL_OUTLYING = CDN + "outlying-rain-latest.json"
URL_KLONG = CDN + "klongmap-latest.json"
URL_MASTER = CDN + "master_water_level_data.json"

# Tune these to how often each feed is really refreshed.
MAX_AGE_MIN = {
    "macro": 360,     # data.json: climate indices are monthly, dams daily, tide live
    "monsoon": 360,   # monsoon.json: model run
    "gauges": 20,     # BMA gauges, written every 5 min (the page itself warns at 20)
    "hydro": 120,     # master water file + klong map
    "klongs": 45,     # klong map
    "roads": 100,     # BMA roadside sensors report once an hour (stamped on the hour) plus publishing delay
}

# Same box the klong page uses for the Bangna focus area.
BANGNA_BOUNDS = ((13.5883, 100.5170), (13.7217, 100.7230))

# Water IDs HydroView shows as klong/pump/gate nodes.
HYDRO_WATER_IDS = {"10", "19", "114", "43", "28", "42", "108", "109",
                   "132", "123", "184", "118", "106", "113", "102"}

LEVELS = ["unknown", "normal", "watch", "warning", "critical"]
RANK = {name: i for i, name in enumerate(LEVELS)}


# --------------------------------------------------------------------------- helpers

def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    """Parse an ISO-8601 string to an aware UTC datetime, or None."""
    if not s or not isinstance(s, str):
        return None
    try:
        s = s.strip().replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc)
    except ValueError:
        return None


def age_min(dt):
    return None if dt is None else (now_utc() - dt).total_seconds() / 60.0


def worst(*levels):
    return max(levels, key=lambda lv: RANK.get(lv, 0))


def num(v):
    """Return v as float, or None (also None for NaN)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def load_local(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        print(f"  ! cannot read {path}: {e}")
        return None


def fetch_json(url, timeout=20):
    """GET url and parse JSON. Returns None on any failure."""
    req = urllib.request.Request(url + "?t=" + str(int(now_utc().timestamp())),
                                 headers={"User-Agent": "Mozilla/5.0 BKK-status/1.0",
                                          "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=ssl.create_default_context()) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:  # network, HTTP, JSON: all mean "feed unavailable"
        print(f"  ! cannot fetch {url}: {e}")
        return None


def site(level="unknown", headline="No data", details=None, updated=None,
         key=None, ok=False, metrics=None):
    """Standard site record."""
    lim = MAX_AGE_MIN.get(key, 60)
    a = age_min(updated)
    return {
        "level": level,
        "headline": headline,
        "details": details or [],
        "ok": ok,
        "updated_utc": iso(updated) if updated else None,
        "max_age_min": lim,
        "stale": (a is None) or (a > lim),
        "metrics": metrics or {},
    }


# --------------------------------------------------------------------------- macro

def build_macro(dj):
    if not dj or dj.get("is_live") is False or dj.get("status") == "FETCH_FAILED":
        return site(headline="Climate feed unavailable", key="macro",
                    updated=parse_iso((dj or {}).get("updated_at_utc")))

    updated = parse_iso(dj.get("updated_at_utc") or dj.get("timestamp_utc"))
    level, parts, details = "normal", [], []

    # Source health (written by fetch_data.py). Absent in older data.json files: then skip.
    health = dj.get("source_health") or {}
    parsed_n = dj.get("parsed_count")
    total_n = dj.get("core_endpoints") or dj.get("total_endpoints")
    if parsed_n is not None and total_n:
        if parsed_n < 4:
            return site(headline=f"Only {parsed_n} of {total_n} climate sources parsed", key="macro",
                        updated=updated, details=[f"{k}: {v.get('error') or 'no values parsed'}"
                                                  for k, v in health.items() if not v.get("parsed")][:4])
        missing = [k for k, v in health.items()
                   if not v.get("parsed") and not v.get("carried") and not v.get("optional")]
        carried = [k for k, v in health.items() if v.get("carried")]
        if missing:
            details.append("No data from: " + ", ".join(missing))
        if carried:
            details.append("Using last good values (older) for: " + ", ".join(carried))
        if parsed_n < total_n:
            parts_suffix = f"{parsed_n}/{total_n} sources current"
        else:
            parts_suffix = None
    else:
        parts_suffix = None

    # Bangkok-zone net monsoon anomaly (your own teleconnection model, +/-60 % scale)
    zones = dj.get("zones") or []
    bkk = next((z for z in zones if z.get("id") == "ZONE01"), None)
    net = num(bkk.get("net_anomaly")) if bkk else None
    if net is not None:
        state = "wetter" if net >= 0 else "drier"
        parts.append(f"Monsoon {net:+.0f}% {state}")
        if net >= 40:
            level = worst(level, "warning")
        elif net >= 20:
            level = worst(level, "watch")
        details.append(f"Bangkok-zone net teleconnection anomaly {net:+.1f}%")

    tc = dj.get("teleconnections") or {}
    if tc.get("mjo_phase") is not None:
        details.append(f"MJO phase {tc['mjo_phase']} (amp {num(tc.get('mjo_amplitude')) or 0:.2f})")
    if num(tc.get("enso")) is not None:
        details.append(f"Nino 3.4 {num(tc['enso']):+.2f} C")

    # Dams
    dams = dj.get("dams") or {}
    comb = num(dams.get("combined_chao_phraya_storage_pct"))
    if comb is not None:
        parts.append(f"4-dam {comb:.0f}%")
        details.append(f"Chao Phraya 4-dam storage {comb:.1f}%")
        if comb >= 90:
            level = worst(level, "watch")
    near_full = [k for k in ("bhumibol", "sirikit", "kwai_noi", "pasak", "srinagarind", "vajiralongkorn")
                 if (num((dams.get(k) or {}).get("current_storage_pct")) or 0) >= 95]
    if near_full:
        # Informational only: full reservoirs at the end of the wet season are normal, and without
        # inflow or spill data they are not a hazard signal by themselves.
        details.append("Near full (95%+): " + ", ".join(near_full))

    # Pak Nam tide
    pk = dj.get("paknam_gauge") or {}
    msl = num(pk.get("water_level_msl"))
    if msl is not None:
        parts.append(f"Pak Nam {msl:+.2f} m")
        risk = pk.get("surge_risk")
        details.append(f"Pak Nam tide {msl:+.3f} m MSL, surge risk {risk}")
        if msl >= (num(pk.get("flood_wall_threshold_msl")) or 1.80):
            level = worst(level, "critical")
        elif risk == "HIGH":
            level = worst(level, "warning")
        elif risk == "MODERATE":
            level = worst(level, "watch")

    if not parts:
        return site(headline="Feed loaded but empty", key="macro", updated=updated)
    if parts_suffix:
        parts.append(parts_suffix)
    return site(level, " · ".join(parts), details, updated, "macro", ok=True,
                metrics={"tide_msl": msl, "surge_risk": pk.get("surge_risk") if msl is not None else None})


# --------------------------------------------------------------------------- monsoon

def build_monsoon(mj):
    if not mj or not mj.get("series"):
        return site(headline="Monsoon model unavailable", key="monsoon",
                    updated=parse_iso((mj or {}).get("updated_utc")))

    updated = parse_iso(mj.get("updated_utc"))
    s = mj["series"]
    i = mj.get("now_index")
    try:
        regime = s["regime"][i]
        spd = s["core_spd850"][i]
        rain24 = sum((v or 0) for v in s["bkk_rain_mm"][i:i + 24])
    except (TypeError, KeyError, IndexError):
        return site(headline="Monsoon data malformed", key="monsoon", updated=updated)

    level = "normal"
    if rain24 >= 50:
        level = "warning"      # the monsoon page itself calls 50+ mm a flood risk
    elif rain24 >= 10:
        level = "watch"

    cyc = (mj.get("cyclones") or [None])[0]
    cyc_txt = "no cyclone"
    details = [f"Regime {regime}, 850 hPa wind {spd} m/s",
               f"Model rain for Bangkok, next 24 h: {rain24:.0f} mm"]
    if cyc and num(cyc.get("km")) is not None:
        km = num(cyc["km"])
        cyc_txt = f"{cyc.get('name', 'cyclone')} {km:.0f} km"
        details.append(f"Nearest cyclone {cyc.get('name')} {km:.0f} km, alert {cyc.get('alert')}")
        if km < 1000:
            level = worst(level, "warning" if str(cyc.get("alert", "")).lower() in ("orange", "red") else "watch")

    headline = f"{regime} {spd} m/s · {rain24:.0f} mm next 24 h · {cyc_txt}"
    return site(level, headline, details, updated, "monsoon", ok=True, metrics={"rain24": round(rain24, 1)})


# --------------------------------------------------------------------------- gauges

def build_gauges(bma, outlying):
    if not bma or not isinstance(bma.get("stations"), list):
        return site(headline="Gauge feed unavailable", key="gauges")

    updated = parse_iso(bma.get("newest_reading_utc") or bma.get("generated_utc"))
    fresh = [st for st in bma["stations"] if not st.get("stale")]
    if len(fresh) < 10:     # same guard the gauge page uses
        return site(headline=f"Only {len(fresh)} gauges reporting", key="gauges", updated=updated)

    r1 = [(num(st.get("rain_1h")) or 0.0, st) for st in fresh]
    wet = sum(1 for st in fresh if (num(st.get("rain_15m")) or 0) > 0)
    max1, top = max(r1, key=lambda t: t[0])
    max24 = max((num(st.get("rain_24h")) or 0.0) for st in fresh)

    # Thresholds from the gauge page's own 1 h and 24 h colour scales.
    level = "normal"
    if max1 >= 60 or max24 >= 120:
        level = "critical" if max1 >= 60 else "warning"
    elif max1 >= 30 or max24 >= 60:
        level = "warning" if max1 >= 30 else "watch"
    elif max1 >= 10:
        level = "watch"

    headline = f"{wet} of {len(fresh)} gauges wet"
    if max1 > 0:
        headline += f" · max {max1:.0f} mm/h ({top.get('district_en', 'Bangkok')})"
    details = [f"{len(fresh)} of {bma.get('count', len(bma['stations']))} gauges fresh",
               f"Heaviest 1 h: {max1:.1f} mm; heaviest 24 h: {max24:.1f} mm"]

    # Outlying rain, 20-150 km out
    if outlying and outlying.get("summary"):
        og = parse_iso(outlying.get("generated_utc"))
        oo = parse_iso(outlying.get("newest_obs_utc") or outlying.get("generated_utc"))
        ogm, oom = age_min(og), age_min(oo)
        o_stale = (ogm is not None and ogm > 45) or (oom is not None and oom > 90)
        sm, ap = outlying["summary"], outlying.get("approach") or {}
        if o_stale:
            details.append("Outlying rain data is stale")
        else:
            status = ap.get("status")
            details.append(f"Outlying rain: {sm.get('wet')} of {sm.get('stations')} stations wet, "
                           f"{sm.get('heavy')} heavy"
                           + (f", rain {status}" if status in ("approaching", "arrived") else ""))
            if status in ("approaching", "arrived"):
                level = worst(level, "watch")
                headline += " · rain " + ("at Bangkok edge" if status == "arrived" else "approaching")
    return site(level, headline, details, updated, "gauges", ok=True,
                metrics={"max_1h": round(max1, 1), "wet": wet, "fresh": len(fresh)})


# --------------------------------------------------------------------------- klongs / hydro

def _ms_stamp(v):
    """'/Date(1699999999000)/' -> aware datetime, else None."""
    m = re.search(r"-?\d+", str(v or ""))
    if not m:
        return None
    try:
        return datetime.fromtimestamp(int(m.group()) / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _stations(klong):
    if not klong:
        return None
    arr = klong.get("waterStation") or (klong.get("data") or {}).get("waterStation") or klong.get("data")
    return arr if isinstance(arr, list) else None


def _classify(item):
    """Return dict(level_state, wl, ts, pumps_active, kind, lat, lng, wid) for one station."""
    info = item.get("water_station_info") or {}
    wl = item.get("water_level_last") or {}
    pump_last = item.get("water_pump_last") or {}
    lat = num(info.get("latitude", item.get("latitude", wl.get("latitude"))))
    lng = num(info.get("longitude", item.get("longitude", wl.get("longitude"))))
    wl_in = num(wl.get("wl_in"))
    warn, crit = num(info.get("warning")), num(info.get("critical"))
    state = "normal"
    if wl_in is not None and wl_in != -99:
        if crit is not None and wl_in >= crit:
            state = "critical"
        elif warn is not None and wl_in >= warn:
            state = "warning"
    try:
        pump_count = int(info.get("pump_count") or 0)
    except (TypeError, ValueError):
        pump_count = 0
    active = sum(1 for p in range(1, pump_count + 1)
                 if pump_last.get(f"pump{p:02d}") in (True, 1, "1", "ON"))
    type_id = item.get("station_type_id", info.get("station_type_id"))
    try:
        gates = int(info.get("water_gate_count") or 0)
    except (TypeError, ValueError):
        gates = 0
    kind = "pump" if (type_id == 2 or pump_count > 0) else ("gate" if (type_id == 3 or gates > 0) else "level")
    wid = item.get("water_id") or info.get("water_id")
    name = (item.get("station_name_en") or (item.get("water_station_name") or {}).get("en")
            or (info.get("name") or {}).get("en") or item.get("station_name") or f"station {wid}")
    return {"name": str(name), "warn": warn, "crit": crit, "state": state, "wl_in": wl_in, "ts": _ms_stamp(wl.get("site_timestamp") or wl.get("dt") or item.get("dt")),
            "active": active, "kind": kind, "lat": lat, "lng": lng,
            "wid": str(wid) if wid is not None else None}


def build_roads(master):
    """Road flooding for the hub: BMA roadside sensors from the master file. Levels are a first guess,
    because BMA's depth units are not documented: any sensor with water = watch, 5 or more = warning."""
    rf = ((master or {}).get("parsed_summary") or {}).get("bma_roadside_flood")
    if not rf or not rf.get("sensor_count"):
        return site(headline="Road sensor data unavailable", key="roads")
    updated = parse_iso(rf.get("newest_obs"))
    wet, act, total = rf.get("flooded_count") or 0, rf.get("active_count") or 0, rf["sensor_count"]
    flooded = rf.get("flooded") or []
    districts = sorted({f.get("district_en") for f in flooded if f.get("district_en")})
    level = "warning" if wet >= 5 else "watch" if wet else "normal"
    headline = (f"{wet} sensor{'s' if wet != 1 else ''} report water" if wet else "No flooding reported") + f" · {act} of {total} sensors active"
    details = []
    if wet and flooded:
        top = flooded[0]
        details.append(f"Deepest: {top.get('name_en')} ({top.get('district_en')}), {top.get('depth')}")
        if districts:
            details.append("Districts: " + ", ".join(districts[:4]) + (" and more" if len(districts) > 4 else ""))
    details.append("Depth as reported by BMA (probably cm)")
    return site(level, headline, details, updated, "roads", ok=True, metrics={"flooded": wet, "active": act})


def build_klongs(klong):
    arr = _stations(klong)
    if not arr:
        return site(headline="Klong feed unavailable", key="klongs")
    (lo_lat, lo_lng), (hi_lat, hi_lng) = BANGNA_BOUNDS
    rows = [_classify(it) for it in arr]
    rows = [r for r in rows if r["lat"] is not None and r["lng"] is not None
            and lo_lat <= r["lat"] <= hi_lat and lo_lng <= r["lng"] <= hi_lng]
    if not rows:
        return site(headline="No Bangna stations in feed", key="klongs")

    crit = sum(r["state"] == "critical" for r in rows)
    warn = sum(r["state"] == "warning" for r in rows)
    pumps = sum(r["active"] for r in rows)
    offline = sum(1 for r in rows if r["kind"] == "level" and r["wl_in"] == -99)
    stamps = [r["ts"] for r in rows if r["ts"] and r["wl_in"] not in (None, -99)]
    updated = max(stamps) if stamps else None

    level = "critical" if crit else ("warning" if warn else "normal")
    alerts = [r for r in rows if r["state"] != "normal"]
    alerts.sort(key=lambda r: 0 if r["state"] == "critical" else 1)
    alert_notes = [f"{r['state'].capitalize()}: {r['name']} at {r['wl_in']:.2f} m "
                   f"(warning {r['warn']}, critical {r['crit']})" for r in alerts[:4]]
    headline = f"{len(rows)} stations · {crit} critical · {warn} warning"
    if pumps:
        headline += f" · {pumps} pumps on"
    details = alert_notes + [f"{sum(r['kind']=='level' for r in rows)} level sensors, "
               f"{sum(r['kind']=='gate' for r in rows)} gates, {sum(r['kind']=='pump' for r in rows)} pump stations",
               f"{offline} level sensors reporting offline (-99)"]
    return site(level, headline, details, updated, "klongs", ok=True,
                metrics={"critical": crit, "warning": warn, "stations": len(rows)})


def build_hydro(master, klong, dj):
    notes, level, parts, stamps = [], "normal", [], []
    got_any = False

    # Klong/pump/gate nodes HydroView shows
    arr = _stations(klong)
    if arr:
        got_any = True
        rows = [r for r in (_classify(it) for it in arr) if r["wid"] in HYDRO_WATER_IDS]
        crit = sum(r["state"] == "critical" for r in rows)
        warn = sum(r["state"] == "warning" for r in rows)
        off = sum(1 for r in rows if r["wl_in"] in (None, -99))
        stamps += [r["ts"] for r in rows if r["ts"] and r["wl_in"] not in (None, -99)]
        alerts = [r for r in rows if r["state"] != "normal"]
        alerts.sort(key=lambda r: 0 if r["state"] == "critical" else 1)
        if crit or warn:
            parts.append(f"{crit} critical · {warn} warning ({', '.join(r['name'] for r in alerts[:2])})")
        else:
            parts.append("klong nodes normal")
        notes.extend(f"{r['state'].capitalize()}: {r['name']} at {r['wl_in']:.2f} m "
                     f"(warning {r['warn']}, critical {r['crit']})" for r in alerts[:4])
        notes.append(f"{len(rows)} of {len(HYDRO_WATER_IDS)} klong nodes found, {off} offline")
        level = worst(level, "critical" if crit else ("warning" if warn else "normal"))

    # Pak Nam estuary and dams (data.json), same signals HydroView uses
    if dj and dj.get("is_live") is not False:
        pk = dj.get("paknam_gauge") or {}
        msl = num(pk.get("water_level_msl"))
        if msl is not None:
            got_any = True
            risk = pk.get("surge_risk")
            parts.append(f"Pak Nam {msl:+.2f} m")
            notes.append(f"Pak Nam {msl:+.3f} m MSL, surge risk {risk}")
            if msl >= (num(pk.get("flood_wall_threshold_msl")) or 1.80):
                level = worst(level, "critical")
            elif risk == "HIGH":
                level = worst(level, "warning")
            elif risk == "MODERATE":
                level = worst(level, "watch")
            pt = parse_iso(dj.get("timestamp_utc"))
            if pt:
                stamps.append(pt)
        dams = dj.get("dams") or {}
        full = [k for k, v in dams.items() if isinstance(v, dict)
                and (num(v.get("current_storage_pct")) or 0) >= 95]
        if full:
            notes.append("Dams near full (95%+): " + ", ".join(full))   # informational, not a level

    # Chao Phraya river block (master file): report, no thresholds known here
    cp = ((master or {}).get("parsed_summary") or {}).get("chaophraya_full")
    if master:
        got_any = True
        mt = parse_iso(master.get("timestamp_utc"))
        if mt:
            stamps.append(mt)
        have_rivers = bool((dj or {}).get("river_stations"))
        if cp and (cp.get("parse_error") or cp.get("success") is False) and have_rivers:
            pass    # river data comes from data.json (Thaiwater API); the master block is no longer needed
        elif cp and (cp.get("parse_error") or cp.get("success") is False):
            notes.append("Chao Phraya river block unavailable in master file: "
                         + str(cp.get("parse_error") or cp.get("error") or "fetch failed"))
        elif cp and not cp.get("parse_error"):
            c2 = (cp.get("itc") or {}).get("C2") or {}
            if num(c2.get("level_msl")) is not None:
                notes.append(f"C.2 Nakhon Sawan {num(c2['level_msl']):.2f} m MSL"
                             + (f", flow {num(c2['flow_cms']):.0f} m3/s" if num(c2.get("flow_cms")) is not None else ""))
        # no else: the master file no longer carries the Chao Phraya block (river data comes from data.json)

    rs = ((dj or {}).get("river_stations")) or {}
    c2 = rs.get("C.2") or {}
    if num(c2.get("level_msl")) is not None:
        notes.append(f"C.2 Nakhon Sawan {num(c2['level_msl']):.2f} m MSL"
                     + (f", flow {num(c2['flow_cms']):.0f} m3/s" if num(c2.get("flow_cms")) is not None else ""))

    if not got_any:
        return site(headline="Basin feeds unavailable", key="hydro")
    updated = max(stamps) if stamps else None
    return site(level, " · ".join(parts) or "Basin feeds loaded", notes, updated, "hydro", ok=True)


# --------------------------------------------------------------------------- main

def build_highlights(sites, master=None):
    """The few numbers worth seeing first. The hub greys a tile when its source site's data is stale."""
    m = lambda k: (sites.get(k) or {}).get("metrics") or {}
    g, mo, mc, kl = m("gauges"), m("monsoon"), m("macro"), m("klongs")
    h = []
    if g:
        lv = "critical" if g["max_1h"] >= 60 else "warning" if g["max_1h"] >= 30 else "watch" if g["max_1h"] >= 10 else "normal"
        h.append({"id": "rain_now", "site": "gauges", "label": "Rain now (heaviest, 1 h)", "value": f"{g['max_1h']:.0f} mm/h",
                  "detail": f"{g['wet']} of {g['fresh']} gauges wet", "level": lv})
    if mo:
        r = mo["rain24"]
        h.append({"id": "rain_24h", "site": "monsoon", "label": "Model rain, next 24 h", "value": f"{r:.0f} mm",
                  "detail": "Bangkok, weather model", "level": "warning" if r >= 50 else "watch" if r >= 10 else "normal"})
    if mc.get("tide_msl") is not None:
        risk = mc.get("surge_risk")
        h.append({"id": "tide", "site": "macro", "label": "Pak Nam tide", "value": f"{mc['tide_msl']:+.2f} m",
                  "detail": f"surge risk {str(risk).lower()}", "level": {"HIGH": "warning", "MODERATE": "watch"}.get(risk, "normal")})
    if kl:
        c, w = kl["critical"], kl["warning"]
        h.append({"id": "klongs", "site": "klongs", "label": "Klong alerts (Bangna)", "value": str(c + w),
                  "detail": f"{c} critical, {w} warning", "level": "critical" if c else "warning" if w else "normal"})
    rf = ((master or {}).get("parsed_summary") or {}).get("bma_roadside_flood")
    if rf and rf.get("sensor_count"):
        wet, act = rf.get("flooded_count") or 0, rf.get("active_count") or 0
        top = (rf.get("flooded") or [{}])[0]
        # Levels are a first guess (depth units from BMA are not documented): any wet sensor = watch, 5+ = warning.
        h.append({"id": "roads", "site": None, "label": "Flooded road sensors (BMA)", "value": str(wet),
                  "detail": (f"worst: {top.get('name_en')}, {top.get('depth')}" if wet and top else f"of {act} active sensors"),
                  "level": "warning" if wet >= 5 else "watch" if wet else "normal",
                  "updated_utc": iso(parse_iso(rf.get("newest_obs"))) if parse_iso(rf.get("newest_obs")) else None,
                  "max_age_min": 100})
    return h


LEVEL_NUM = {"unknown": 0, "normal": 1, "watch": 2, "warning": 3, "critical": 4}
PEAK_KEYS_PREFIX = ("lvl.", "rain", "roads_", "klong_")      # series where the hour's PEAK is kept (tide keeps the first value)


def history_update(sites, now, path=HISTORY_FILE):
    """Keep a compact 7-day hourly history in history.json (columnar: one array per series, aligned to "times").
    Within an hour the peak of each hazard series is kept; missing hours are filled with nulls."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            hist = json.load(f)
        assert isinstance(hist.get("times"), list) and isinstance(hist.get("series"), dict)
    except (OSError, ValueError, AssertionError, AttributeError):
        hist = {"schema": 1, "step_min": 60, "times": [], "series": {}}

    m = lambda k: (sites.get(k) or {}).get("metrics") or {}
    vals = {f"lvl.{k}": (LEVEL_NUM.get(s["level"], 0) if (s["ok"] and not s["stale"]) else 0) for k, s in sites.items()}
    tide = m("macro").get("tide_msl")
    vals["tide_msl"] = round(tide, 3) if isinstance(tide, (int, float)) else None
    vals["rain24"] = m("monsoon").get("rain24")
    vals["rain_max_1h"] = m("gauges").get("max_1h")
    vals["roads_flooded"] = m("roads").get("flooded")
    kl = m("klongs")
    vals["klong_alerts"] = (kl.get("critical", 0) + kl.get("warning", 0)) if kl else None

    times, series = hist["times"], hist["series"]
    bucket = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    stamp = iso(bucket)
    changed = False
    last = _parse_hist_time(times[-1]) if times else None
    if last is None or bucket > last:
        n_missing = 0 if last is None else min(int((bucket - last).total_seconds() // 3600) - 1, HISTORY_POINTS)
        for k in range(n_missing, 0, -1):                              # hours with no run become null points
            times.append(iso(bucket - timedelta(hours=k)))
        times.append(stamp)
        n = len(times)
        for key in set(series) | set(vals):
            arr = series.setdefault(key, [])
            while len(arr) < n - 1:
                arr.append(None)
            arr.append(vals.get(key))
        changed = True
    elif bucket == last:
        for key, v in vals.items():
            if v is None:
                continue
            arr = series.setdefault(key, [None] * len(times))
            cur = arr[-1]
            if cur is None or (key.startswith(PEAK_KEYS_PREFIX) and v > cur):
                arr[-1] = v
                changed = True
    if len(times) > HISTORY_POINTS:
        cut = len(times) - HISTORY_POINTS
        del times[:cut]
        for arr in series.values():
            del arr[:cut]
        changed = True
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(hist, f, separators=(",", ":"))
    return changed


def _parse_hist_time(s):
    return parse_iso(s) if s else None


def main():
    print("Building status.json ...")
    dj = load_local(DATA_JSON)
    mj = load_local(MONSOON_JSON)
    bma = fetch_json(URL_BMA)
    outlying = fetch_json(URL_OUTLYING)
    klong = fetch_json(URL_KLONG)
    master = fetch_json(URL_MASTER)

    sites = {
        "macro": build_macro(dj),
        "monsoon": build_monsoon(mj),
        "gauges": build_gauges(bma, outlying),
        "roads": build_roads(master),
        "hydro": build_hydro(master, klong, dj),
        "klongs": build_klongs(klong),
    }

    history_update(sites, now_utc())

    # Overall: worst level among sites whose data is current. Stale or unknown sites
    # never count as "normal", they are reported separately.
    live = {k: v for k, v in sites.items() if v["ok"] and not v["stale"]}
    lv = worst("normal", *[v["level"] for v in live.values()]) if live else "unknown"
    not_current = [k for k, v in sites.items() if k not in live]
    headline = {"normal": "All current feeds normal", "watch": "Watch: elevated conditions",
               "warning": "Warning: significant conditions", "critical": "Critical: act on local alerts",
               "unknown": "No current data"}[lv]
    if not_current and live:
        headline += f" ({len(not_current)} feed{'s' if len(not_current) != 1 else ''} stale or unavailable)"

    # "Level since": keep the old timestamp while a site stays at the same level.
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            prev_sites = json.load(f).get("sites") or {}
    except (OSError, ValueError):
        prev_sites = {}
    for k, v in sites.items():
        p = prev_sites.get(k) or {}
        v["level_since_utc"] = p.get("level_since_utc") if p.get("level") == v["level"] and p.get("level_since_utc") else iso(now_utc())

    out = {
        "schema": 2,
        "highlights": build_highlights(sites, master),
        "generated_utc": iso(now_utc()),
        "overall": {"level": lv, "headline": headline, "not_current": not_current},
        "sites": sites,
    }

    # Skip a rewrite when nothing changed and the file is fresh, so the repo is not
    # committed to every few minutes. Rewritten at least every 55 minutes.
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            old = json.load(f)
        old_gen = parse_iso(old.get("generated_utc"))
        a = {k: v for k, v in old.items() if k != "generated_utc"}
        b = {k: v for k, v in out.items() if k != "generated_utc"}
        if a == b and old_gen and age_min(old_gen) < 55:
            print("No change; status.json left as is.")
            return 0
    except (OSError, ValueError):
        pass

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    for k, v in sites.items():
        print(f"  {k:8s} {v['level']:8s} {'STALE ' if v['stale'] else ''}{v['headline']}")
    print(f"Wrote {OUTPUT_FILE} (overall: {lv}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
