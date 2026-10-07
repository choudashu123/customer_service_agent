"""
Live weather for a stay, via Open-Meteo (free, no API key).

`stay_weather` is the only entry point: current conditions plus a daily forecast
clipped to the stay dates, with packing/travel tips derived from the numbers.
Network failures return `{"ok": False, ...}` rather than raising, so the agent
can say the forecast is unavailable instead of crashing the chat turn.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from typing import Callable, Optional

_GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST = "https://api.open-meteo.com/v1/forecast"
_HORIZON_DAYS = 16  # Open-Meteo's forecast limit

# The demo hotels' cities, pinned so ambiguous names (Queenstown NZ vs ZA)
# never geocode to the wrong place. Anything else goes through the geocoder.
_KNOWN = {
    "sydney": (-33.8688, 151.2093),
    "queenstown": (-45.0312, 168.6626),
    "melbourne": (-37.8136, 144.9631),
    "gold coast": (-28.0167, 153.4000),
}

# WMO weather interpretation codes -> plain words.
_WMO = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "rain",
    65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow",
    73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers",
    81: "showers", 82: "heavy showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail",
}

Fetch = Callable[[str, dict], dict]


def _get_json(url: str, params: dict) -> dict:
    with urllib.request.urlopen(
            f"{url}?{urllib.parse.urlencode(params)}", timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _locate(city: str, fetch: Fetch) -> Optional[tuple]:
    key = city.strip().lower()
    if key in _KNOWN:
        return _KNOWN[key]
    hits = fetch(_GEOCODE, {"name": city, "count": 1}).get("results") or []
    return (hits[0]["latitude"], hits[0]["longitude"]) if hits else None


def _tips(days: list) -> list:
    """Packing / travel advice from the forecast numbers."""
    if not days:
        return []
    tips = []
    hi = max(d["max_c"] for d in days)
    lo = min(d["min_c"] for d in days)
    rain = max(d["rain_chance_pct"] or 0 for d in days)
    wind = max(d["wind_kmh"] or 0 for d in days)
    text = " ".join(d["conditions"] for d in days)
    if lo <= 5:
        tips.append("Cold nights: pack a warm jacket, layers and a beanie.")
    elif lo <= 12:
        tips.append("Cool mornings and evenings: bring a light jacket or jumper.")
    if hi >= 30:
        tips.append("Hot days: pack light breathable clothes, sunscreen, a hat "
                    "and a water bottle.")
    elif hi >= 24:
        tips.append("Warm days: sunscreen and sunglasses are worth packing.")
    if "snow" in text:
        tips.append("Snow is forecast: waterproof boots and gloves, and check "
                    "road/shuttle conditions before travelling.")
    if "thunder" in text:
        tips.append("Thunderstorms are possible: keep plans flexible for "
                    "outdoor activities.")
    if rain >= 50:
        tips.append("Good chance of rain: pack a compact umbrella or waterproof "
                    "jacket.")
    if wind >= 40:
        tips.append("Strong winds expected: allow extra time for ferries or "
                    "flights and secure loose items.")
    return tips or ["Mild, settled conditions: casual clothes will do."]


def stay_weather(city: str, check_in: Optional[str] = None, nights: int = 1,
                 fetch: Fetch = _get_json, today: Optional[date] = None) -> dict:
    """Current weather and forecast for `city`, clipped to the stay if given.

    `check_in` is an ISO date or datetime. Without it, returns the next 3 days.
    """
    today = today or date.today()
    try:
        where = _locate(city, fetch)
        if not where:
            return {"ok": False, "reason": f"Couldn't find a location called '{city}'."}
        lat, lon = where
        data = fetch(_FORECAST, {
            "latitude": lat, "longitude": lon, "timezone": "auto",
            "forecast_days": _HORIZON_DAYS,
            "current": "temperature_2m,apparent_temperature,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                     "precipitation_probability_max,wind_speed_10m_max",
        })
    except Exception as e:  # network, DNS, bad JSON — never break the chat turn
        return {"ok": False,
                "reason": f"Live weather is unavailable right now ({type(e).__name__})."}

    d = data["daily"]
    days = [{
        "date": d["time"][i],
        "conditions": _WMO.get(d["weather_code"][i], "unsettled"),
        "max_c": d["temperature_2m_max"][i],
        "min_c": d["temperature_2m_min"][i],
        "rain_chance_pct": d["precipitation_probability_max"][i],
        "wind_kmh": d["wind_speed_10m_max"][i],
    } for i in range(len(d["time"]))]

    cur = data.get("current", {})
    out = {
        "ok": True, "city": city,
        "current": {"temp_c": cur.get("temperature_2m"),
                    "feels_like_c": cur.get("apparent_temperature"),
                    "conditions": _WMO.get(cur.get("weather_code"), "unsettled")},
    }

    if check_in:
        start = datetime.fromisoformat(check_in.strip().replace("Z", "")).date()
        end = start + timedelta(days=max(nights, 1) - 1)
        out["stay"] = {"check_in": start.isoformat(), "check_out_night": end.isoformat()}
        days = [x for x in days if start.isoformat() <= x["date"] <= end.isoformat()]
        if not days:
            last = d["time"][-1]
            out["forecast"] = []
            out["note"] = (f"The stay is beyond the {_HORIZON_DAYS}-day forecast "
                           f"window (forecasts run to {last}). Give current "
                           "conditions only and suggest checking back closer to "
                           "the date.")
            return out
        if end.isoformat() > d["time"][-1]:
            out["note"] = (f"Forecast covers only part of the stay (to {d['time'][-1]}).")
    else:
        days = days[:3]

    out["forecast"] = days
    out["tips"] = _tips(days)
    return out
