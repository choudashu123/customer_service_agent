"""
Automated checks for the deterministic core: the policy engine, the RAG index,
the agent tools, and the REST API. These need no LLM key — the chat agent
(LangGraph ReAct over the same tools) is exercised manually.

Run:  .venv/bin/python -m pytest -q
"""
from __future__ import annotations

import importlib
from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient

import policy
import rag


def _now():
    return datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)


def _in_days(d):
    return (_now() + timedelta(days=d)).isoformat()


# --------------------------------------------------------------------------- #
# policy.evaluate                                                             #
# --------------------------------------------------------------------------- #
def test_flex_full_refund():
    r = policy.evaluate(rate_plan="FLEX", check_in=_in_days(10), nights=3,
                        nightly_rate=150.0, taxes_fees=0.0, amount_paid=450.0,
                        now=_now())
    assert r["refund_amount"] == 450.00
    assert r["refund_pct"] == 100.0


def test_semi_partial_refund():
    r = policy.evaluate(rate_plan="SEMI", check_in=_in_days(3), nights=4,
                        nightly_rate=100.0, taxes_fees=0.0, amount_paid=400.0,
                        now=_now())
    assert r["refund_amount"] == 200.00


def test_nonref_tax_only():
    r = policy.evaluate(rate_plan="NONREF", check_in=_in_days(15), nights=3,
                        nightly_rate=100.0, taxes_fees=35.0, amount_paid=335.0,
                        now=_now())
    assert r["refund_amount"] == 35.00


def test_flex_one_night_penalty_inside_48h():
    r = policy.evaluate(rate_plan="FLEX", check_in=_in_days(1), nights=3,
                        nightly_rate=200.0, taxes_fees=0.0, amount_paid=600.0,
                        now=_now())
    assert r["refund_amount"] == 400.00


def test_boundary_exactly_48h_is_full():
    r = policy.evaluate(rate_plan="FLEX", check_in=(_now() + timedelta(hours=48)).isoformat(),
                        nights=2, nightly_rate=100.0, taxes_fees=0.0,
                        amount_paid=200.0, now=_now())
    assert r["refund_amount"] == 200.00


def test_semi_boundary_exactly_7_days_is_full():
    r = policy.evaluate(rate_plan="SEMI", check_in=(_now() + timedelta(days=7)).isoformat(),
                        nights=2, nightly_rate=100.0, taxes_fees=10.0,
                        amount_paid=210.0, now=_now())
    assert r["refund_amount"] == 210.00


def test_parse_accepts_z_suffix():
    r = policy.evaluate(rate_plan="FLEX", check_in="2026-09-21T15:00:00.000Z",
                        nights=2, nightly_rate=100.0, taxes_fees=0.0,
                        amount_paid=200.0, now=_now())
    assert r["ok"] and r["refund_amount"] == 200.00


# --------------------------------------------------------------------------- #
# RAG index                                                                    #
# --------------------------------------------------------------------------- #
def test_rag_finds_nonrefundable_for_promo_question():
    hits = rag.search("Is the promo rate refundable if I cancel?", k=3)
    assert hits
    assert hits[0]["source"] == "non-refundable-rate.md"


def test_rag_empty_query_returns_nothing():
    assert rag.search("", k=3) == []


# --------------------------------------------------------------------------- #
# Agent tools (the layer the LangGraph agent calls into)                      #
# --------------------------------------------------------------------------- #
def _fresh_db(tmp_path):
    import db as db_mod
    db_mod.DB_PATH = tmp_path / "test.db"
    importlib.reload(db_mod)
    db_mod.init_db(force=True)
    return db_mod


def test_tool_lookup_rejects_wrong_surname(tmp_path):
    db = _fresh_db(tmp_path)
    assert db.lookup_booking("HTL-101", "Nope")["found"] is False
    assert db.lookup_booking("HTL-101", "Davis")["found"] is True


def test_tool_cancellation_flow_is_two_phase(tmp_path):
    db = _fresh_db(tmp_path)

    quote = db.evaluate_cancellation_policy("HTL-101")
    assert quote["ok"] and quote["refund_amount"] == 450.00

    preview = db.cancel_booking("HTL-101", confirm=False)
    assert preview["needs_confirmation"] is True
    assert db.get_booking("HTL-101")["status"] == "CONFIRMED"

    done = db.cancel_booking("HTL-101", confirm=True, reason="guest confirmed")
    assert done["ok"] and done["refund_amount"] == 450.00
    assert done["refund_code"].startswith("RF-")
    assert db.get_booking("HTL-101")["status"] == "CANCELLED"

    again = db.cancel_booking("HTL-101", confirm=True)
    assert again["ok"] and again.get("already_cancelled")


def test_tool_search_policy_returns_matches(tmp_path):
    db = _fresh_db(tmp_path)
    out = db.search_policy("non-refundable promo rate refund")
    assert out["matches"]
    assert out["query"] == "non-refundable promo rate refund"


# --------------------------------------------------------------------------- #
# REST API (no chat — the agent needs an LLM key)                             #
# --------------------------------------------------------------------------- #
def _client(tmp_path):
    import db as db_mod
    db_mod.DB_PATH = tmp_path / "test.db"
    import app as app_mod
    importlib.reload(app_mod)
    return app_mod, TestClient(app_mod.app)


def test_seed_and_reset(tmp_path):
    app_mod, client = _client(tmp_path)

    r = client.get("/api/bookings").json()
    assert len(r["bookings"]) == 4
    assert all(b["status"] == "CONFIRMED" for b in r["bookings"])
    assert r["agent_mode"] == "llm"

    app_mod.db.cancel_booking("HTL-101", confirm=True)
    assert client.get("/api/bookings").json()["bookings"][0]["status"] == "CANCELLED"

    rr = client.post("/api/reset").json()
    assert all(b["status"] == "CONFIRMED" for b in rr["bookings"])


def test_hotel_catalog_and_booking_flow(tmp_path):
    _app_mod, client = _client(tmp_path)

    hotels = client.get("/api/hotels").json()["hotels"]
    assert len(hotels) == 4
    hotel_id = hotels[0]["hotel_id"]

    body = {
        "hotel_id": hotel_id, "rate_plan": "FLEX",
        "check_in": (datetime.now(timezone.utc) + timedelta(days=20)).isoformat(),
        "nights": 2, "guest_name": "Test Guest", "last_name": "Guest",
        "email": "guest@example.com",
    }
    r = client.post("/api/bookings", json=body)
    assert r.status_code == 201
    booking = r.json()["booking"]
    assert booking["booking_id"] not in ("HTL-101", "HTL-102", "HTL-103", "HTL-104")
    assert booking["status"] == "CONFIRMED"

    mine = client.get("/api/bookings", params={"email": "guest@example.com"}).json()
    assert len(mine["bookings"]) == 1
    assert mine["bookings"][0]["booking_id"] == booking["booking_id"]

    bad = client.post("/api/bookings", json={**body, "hotel_id": "NOPE"})
    assert bad.status_code == 400


if __name__ == "__main__":
    import subprocess, sys
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))


# --------------------------------------------------------------------------- #
# weather (network faked)                                                     #
# --------------------------------------------------------------------------- #
def _fake_fetch(url, params):
    days = [(date(2026, 10, 7) + timedelta(days=i)).isoformat() for i in range(16)]
    return {"current": {"temperature_2m": 10.0, "apparent_temperature": 8.0,
                        "weather_code": 61},
            "daily": {"time": days, "weather_code": [63] * 16,
                      "temperature_2m_max": [14.0] * 16, "temperature_2m_min": [4.0] * 16,
                      "precipitation_probability_max": [80] * 16,
                      "wind_speed_10m_max": [20.0] * 16}}


def test_weather_clipped_to_stay_with_tips():
    import weather
    r = weather.stay_weather("Queenstown", "2026-10-10T15:00:00", 2,
                             fetch=_fake_fetch, today=date(2026, 10, 7))
    assert [d["date"] for d in r["forecast"]] == ["2026-10-10", "2026-10-11"]
    assert any("umbrella" in t for t in r["tips"])
    assert any("Cold nights" in t for t in r["tips"])


def test_weather_beyond_horizon_and_failure():
    import weather
    far = weather.stay_weather("Sydney", "2027-01-01", 3, fetch=_fake_fetch,
                               today=date(2026, 10, 7))
    assert far["forecast"] == [] and "window" in far["note"]

    def boom(url, params):
        raise OSError("offline")
    assert weather.stay_weather("Sydney", fetch=boom)["ok"] is False


def test_get_weather_resolves_city_from_booking(monkeypatch):
    import db, weather
    seen = {}
    monkeypatch.setattr(weather, "stay_weather",
                        lambda city, ci, n: seen.update(city=city) or {"ok": True})
    monkeypatch.setattr(db, "get_booking", lambda b: {
        "hotel": "Alpine Lodge, Queenstown", "check_in": "2026-10-17T15:00:00+00:00",
        "nights": 3})
    assert db.get_weather(booking_id="HTL-105")["ok"] is True
    assert seen["city"] == "Queenstown"


def test_weather_geocodes_country_code_alias_and_bad_date():
    import weather
    queries = []

    def fake_fetch(url, params):
        if "geocoding" in url:
            queries.append(params["name"])
            if params["name"] == "London, UK":
                return {"results": []}
            if params["name"] == "London":
                return {"results": [
                    {"name": "London", "admin1": "Ontario", "country": "Canada",
                     "country_code": "CA", "latitude": 42.98, "longitude": -81.25},
                    {"name": "London", "admin1": "England", "country": "United Kingdom",
                     "country_code": "GB", "latitude": 51.51, "longitude": -0.13},
                ]}
            if params["name"] == "Bengaluru":
                return {"results": [
                    {"name": "Bengaluru", "admin1": "Karnataka", "country": "India",
                     "country_code": "IN", "latitude": 12.97, "longitude": 77.59},
                ]}
            return {"results": []}
        return _fake_fetch(url, params)

    uk = weather.stay_weather("London, UK", fetch=fake_fetch, today=date(2026, 10, 7))
    assert uk["ok"] is True
    assert uk["location"] == "London, England, United Kingdom"
    assert len(uk["forecast"]) == 3

    blr = weather.stay_weather("Bangalore", fetch=fake_fetch, today=date(2026, 10, 7))
    assert blr["ok"] is True
    assert "Bengaluru" in queries and blr["location"] == "Bengaluru, Karnataka, India"

    bad = weather.stay_weather("Sydney", check_in="not-a-date", fetch=_fake_fetch)
    assert bad["ok"] is False and "check_in" in bad["reason"]


def test_get_weather_prefers_explicit_different_city_over_booking(monkeypatch):
    import db, weather
    seen = {}
    monkeypatch.setattr(weather, "stay_weather",
                        lambda city, ci, n: seen.update(city=city, ci=ci, n=n) or {"ok": True})
    monkeypatch.setattr(db, "get_booking", lambda b: {
        "hotel": "Harbour View Hotel, Sydney", "check_in": "2026-10-17T15:00:00+00:00",
        "nights": 3})
    assert db.get_weather(booking_id="HTL-101", city="Tokyo")["ok"] is True
    assert seen == {"city": "Tokyo", "ci": None, "n": 1}
