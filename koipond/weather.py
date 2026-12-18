"""Today's weather for the grown-ups' badge, from Open-Meteo (free, no account or key).

A background thread fetches it every `weather.refresh_minutes` and keeps the last good result
in the state folder, so a reboot without internet still has something to show (for 3 hours).
Where you are comes from `weather.place`: "auto" asks ip-api.com once a day (it's the
approximate town of your internet connection), or give a town ("Portland, Oregon") or
"latitude, longitude". Nothing about the pond or the people in it is ever sent.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("koipond.weather")

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
IP_URL = "http://ip-api.com/json/"   # the free tier is http only
IMPERIAL = {"US", "LR", "MM"}
CACHE = "weather.json"
LOCATION = "location.json"
MAX_AGE = 3 * 3600

# WMO weather codes -> (words, icon)
CODES = {
    0: ("Clear", "sun"), 1: ("Mostly clear", "sun"), 2: ("Partly cloudy", "partly"), 3: ("Cloudy", "cloud"),
    45: ("Fog", "fog"), 48: ("Freezing fog", "fog"),
    51: ("Light drizzle", "drizzle"), 53: ("Drizzle", "drizzle"), 55: ("Heavy drizzle", "drizzle"),
    56: ("Freezing drizzle", "drizzle"), 57: ("Freezing drizzle", "drizzle"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"), 67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"), 77: ("Snow grains", "snow"),
    80: ("Showers", "rain"), 81: ("Showers", "rain"), 82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"), 86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorms", "storm"), 96: ("Storms and hail", "storm"), 99: ("Storms and hail", "storm"),
}


def describe(code):
    return CODES.get(int(code), ("", "cloud"))


def _get(url, params, timeout=10):
    from . import __version__

    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params),
                                 headers={"User-Agent": f"koi-pond/{__version__} (Raspberry Pi)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:   # Open-Meteo explains a 400 in the body: pass that on
        try:
            reason = json.loads(e.read().decode("utf-8")).get("reason")
        except (ValueError, OSError, AttributeError):
            reason = None
        raise RuntimeError(f"{urllib.parse.urlsplit(url).hostname} said {e.code}: {reason or e.reason}") from None


def locate(place, get=_get):
    """'auto', 'lat, lon' or a place name -> {lat, lon, name, country}."""
    place = (place or "auto").strip()
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$", place)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise RuntimeError(f"{place!r} isn't a latitude, longitude (latitude first, -90..90)")
        return {"lat": lat, "lon": lon, "name": "", "country": _roughly_us(lat, lon)}
    if place.lower() == "auto":
        d = get(IP_URL, {"fields": "status,message,countryCode,city,lat,lon"})
        if d.get("status") != "success":
            raise RuntimeError(f"couldn't work out where we are: {d.get('message', 'no answer')}")
        return {"lat": d["lat"], "lon": d["lon"], "name": d.get("city", ""), "country": d.get("countryCode", "")}
    parts = [p.strip() for p in place.split(",") if p.strip()]
    d = get(GEOCODE_URL, {"name": parts[0], "count": 10, "language": "en", "format": "json"})
    results = d.get("results") or []
    if not results:
        raise RuntimeError(f"no place called {parts[0]!r} - try 'Town, Country' or 'latitude, longitude'")
    best = results[0]
    rest = [p.lower() for p in parts[1:]]
    if rest:
        for r in results:
            fields = [str(r.get(k, "")).lower() for k in ("admin1", "admin2", "country", "country_code")]
            if all(any(f.startswith(p) or p == f for f in fields if f) for p in rest):
                best = r
                break
    return {"lat": best["latitude"], "lon": best["longitude"], "name": best.get("name", parts[0]),
            "country": best.get("country_code", "")}


def _roughly_us(lat, lon):
    """Coordinates give no country, but "auto" units need one: a rough US box (the lower 48,
    Alaska, Hawaii). Near the borders it can be wrong - set weather.units to be sure."""
    if 24.4 <= lat <= 49.4 and -125.0 <= lon <= -66.9 or 51 <= lat <= 71.5 and -170 <= lon <= -129.9 \
            or 18.8 <= lat <= 22.4 and -160.4 <= lon <= -154.7:
        return "US"
    return ""


def units_for(setting, country):
    if setting in ("imperial", "metric"):
        return setting
    return "imperial" if (country or "").upper() in IMPERIAL else "metric"


def forecast(loc, units, get=_get):
    params = {
        "latitude": round(loc["lat"], 3), "longitude": round(loc["lon"], 3),
        "current": "temperature_2m,weather_code,wind_speed_10m,is_day",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        "timezone": "auto", "forecast_days": 1,
    }
    if units == "imperial":
        params.update(temperature_unit="fahrenheit", wind_speed_unit="mph")
    d = get(FORECAST_URL, params)
    if d.get("error") or not isinstance(d.get("current"), dict):
        raise RuntimeError(f"no forecast: {d.get('reason') or 'unexpected answer from open-meteo.com'}")
    cur, day = d["current"], d.get("daily") or {}

    def first(key):
        v = day.get(key) or [None]
        return v[0]

    words, icon = describe(cur.get("weather_code", 3))
    is_day = bool(cur.get("is_day", 1))
    if icon in ("sun", "partly") and not is_day:
        icon = "moon" if icon == "sun" else "partly_night"
    return {
        "temp": cur.get("temperature_2m"), "code": cur.get("weather_code"), "words": words, "icon": icon,
        "is_day": is_day, "wind": cur.get("wind_speed_10m"), "hi": first("temperature_2m_max"),
        "lo": first("temperature_2m_min"), "rain": first("precipitation_probability_max"),
        "sunrise": first("sunrise"), "sunset": first("sunset"),
        "units": units, "place": loc.get("name", ""), "utc_offset": int(d.get("utc_offset_seconds", 0)),
        "fetched": time.time(),
    }


def clock_trusted():
    """The Pi has no battery clock: until it has set the time from the internet it starts from
    whenever it was last shut down. systemd-timesyncd marks the moment it syncs."""
    return os.path.exists("/run/systemd/timesync/synchronized") or not os.path.isdir("/run/systemd/timesync")


def ring_items(report, now=None, clock_ok=True):
    """The words that go round the badge, most important first."""
    now = time.time() if now is None else now
    items = []
    imperial = (report or {}).get("units") == "imperial"
    if report:
        off = report.get("utc_offset", 0)
        t = time.gmtime(now + off)
        if report.get("words"):
            items.append(report["words"].upper())
        if report.get("hi") is not None and report.get("lo") is not None:
            items.append(f"HIGH {round(report['hi'])}°  LOW {round(report['lo'])}°")
        if report.get("rain") is not None:
            items.append(f"RAIN {round(report['rain'])}%")
        if report.get("wind") is not None:
            items.append(f"WIND {round(report['wind'])} {'MPH' if imperial else 'KM/H'}")
    else:
        t = time.localtime(now)
    clock = time.strftime("%I:%M %p", t).lstrip("0") if imperial else time.strftime("%H:%M", t)
    if clock_ok:   # a wrong time is worse than none
        items.append(f"{time.strftime('%a %d %b', t).upper()}  {clock}")
    if report and report.get("place"):
        items.append(report["place"].upper())
    if not report:
        items.append("NO WEATHER YET")
    return items


def clock_text(report, now=None, clock_ok=True):
    if not clock_ok:
        return "--:--"
    now = time.time() if now is None else now
    if report:
        t = time.gmtime(now + report.get("utc_offset", 0))
        return time.strftime("%I:%M", t).lstrip("0") if report.get("units") == "imperial" else time.strftime("%H:%M", t)
    return time.strftime("%H:%M", time.localtime(now))


class WeatherService(threading.Thread):
    """Fetches in the background; `current()` never blocks the render loop."""

    RETRY = (60, 120, 300, 600, 1800)

    def __init__(self, wc, state, dlog=None, get=_get):
        super().__init__(name="weather", daemon=True)
        self.place = wc["place"]
        self.units_setting = wc["units"]
        self.every = float(wc["refresh_minutes"]) * 60
        self.state = state
        self.dlog = dlog
        self.get = get
        self._halt = threading.Event()
        self._report = self._load_cache()
        self.fails = 0
        self.last_error_logged = -1e9

    def _load_cache(self):
        try:
            with open(self.state / CACHE) as f:
                r = json.load(f)
            return r if 0 <= time.time() - r.get("fetched", 0) < MAX_AGE else None
        except (OSError, ValueError):
            return None

    def current(self):
        r = self._report
        if r and not 0 <= time.time() - r.get("fetched", 0) <= MAX_AGE:   # (or from "the future": the
            return None                                                       # clock was wrong then)
        return r

    def _location(self):
        try:
            with open(self.state / LOCATION) as f:
                loc = json.load(f)
            if loc.get("place") == self.place and time.time() - loc.get("at", 0) < 86400:
                return loc
        except (OSError, ValueError):
            pass
        loc = locate(self.place, self.get)
        loc.update(place=self.place, at=time.time())
        try:
            (self.state / LOCATION).write_text(json.dumps(loc))
        except OSError:
            pass
        return loc

    def fetch_once(self):
        t0 = time.monotonic()
        loc = self._location()
        rep = forecast(loc, units_for(self.units_setting, loc.get("country")), self.get)
        self._report = rep
        try:
            tmp = self.state / (CACHE + ".tmp")
            tmp.write_text(json.dumps(rep))
            tmp.replace(self.state / CACHE)
        except OSError:
            pass
        return rep, round((time.monotonic() - t0) * 1000)

    def run(self):
        while not self._halt.is_set():
            try:
                rep, ms = self.fetch_once()
                if self.dlog:
                    self.dlog.event("weather", ok=True, ms=ms, place=rep["place"], code=rep["code"],
                                    temp=rep["temp"], units=rep["units"], after_fails=self.fails)
                self.fails = 0
                wait = self.every
            except Exception as e:  # noqa: BLE001 - no internet is normal; keep trying
                self.fails += 1
                wait = self.RETRY[min(self.fails - 1, len(self.RETRY) - 1)]
                if time.monotonic() - self.last_error_logged > 3600:
                    self.last_error_logged = time.monotonic()
                    log.warning("Weather: %s (will keep trying)", e)
                    if self.dlog:
                        self.dlog.event("weather", ok=False, error=str(e)[:200], fails=self.fails)
            self._halt.wait(wait)

    def stop(self):
        self._halt.set()
