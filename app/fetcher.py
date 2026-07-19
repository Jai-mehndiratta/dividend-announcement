"""NSE data fetcher — corporate actions and announcements.

Uses curl_cffi with Chrome impersonation to bypass NSE bot detection.
Session cookies are warmed before each API call.
"""

import re
from datetime import datetime, timedelta, timezone

from curl_cffi import requests


# ── Shared Chrome impersonation ──────────────────────────────────────────

_CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_HEADERS = {
    "User-Agent": _CHROME_UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nseindia.com",
    "Referer": "https://www.nseindia.com/",
}


def _session() -> requests.Session:
    """Create a Chrome-impersonated session."""
    s = requests.Session(impersonate="chrome120")
    s.headers.update(_HEADERS)
    return s


def _warm_cookies(session: requests.Session) -> None:
    """Hit NSE homepage to obtain required session cookies."""
    try:
        session.get("https://www.nseindia.com/", timeout=15)
    except Exception:
        pass


# ── Date helpers ──────────────────────────────────────────────────────────

def _now_ist() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


def _ddmmyyyy(d: datetime) -> str:
    return d.strftime("%d-%m-%Y")


def _date_window(days_back: int = 180, days_forward: int = 365) -> tuple[str, str]:
    ist = _now_ist()
    today = datetime(ist.year, ist.month, ist.day)
    return (
        _ddmmyyyy(today - timedelta(days=days_back)),
        _ddmmyyyy(today + timedelta(days=days_forward)),
    )


# ── Corporate Actions (dividends) ────────────────────────────────────────

def fetch_corporate_actions() -> list[dict] | None:
    """Fetch dividend corporate actions from NSE API."""
    from_date, to_date = _date_window()
    url = (
        "https://www.nseindia.com/api/corporates-corporateActions"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )

    s = _session()
    try:
        _warm_cookies(s)
        resp = s.get(url, timeout=30)
        if resp.status_code != 200:
            print(f"[fetcher] CA HTTP {resp.status_code}")
            return None
        data = resp.json()
    except Exception as exc:
        print(f"[fetcher] CA request failed: {exc}")
        return None
    finally:
        s.close()

    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    return None


# ── Corporate Announcements ──────────────────────────────────────────────

def fetch_announcements() -> list[dict] | None:
    """Fetch corporate announcements from NSE API."""
    from_date, to_date = _date_window(days_back=90, days_forward=180)
    url = (
        "https://www.nseindia.com/api/corporate-announcements"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )

    s = _session()
    try:
        _warm_cookies(s)
        resp = s.get(url, timeout=30)
        if resp.status_code != 200:
            print(f"[fetcher] Announcements HTTP {resp.status_code}")
            return None
        data = resp.json()
    except Exception as exc:
        print(f"[fetcher] Announcements request failed: {exc}")
        return None
    finally:
        s.close()

    if isinstance(data, list):
        return data
    return None


# ── Board Meetings ───────────────────────────────────────────────────────

def fetch_board_meetings() -> list[dict] | None:
    """Fetch board meetings from NSE — official announcement dates."""
    ist = _now_ist()
    today = datetime(ist.year, ist.month, ist.day)
    from_date = _ddmmyyyy(today - timedelta(days=120))
    to_date = _ddmmyyyy(today + timedelta(days=90))
    url = (
        "https://www.nseindia.com/api/corporate-board-meetings"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )

    s = _session()
    try:
        _warm_cookies(s)
        resp = s.get(url, timeout=30)
        if resp.status_code != 200:
            print(f"[fetcher] Board meetings HTTP {resp.status_code}")
            return None
        data = resp.json()
    except Exception as exc:
        print(f"[fetcher] Board meetings request failed: {exc}")
        return None
    finally:
        s.close()

    if isinstance(data, list):
        return data
    return None


# ── Convenience: fetch all ───────────────────────────────────────────────

def fetch_all() -> dict:
    """Fetch all NSE data sources sequentially."""
    return {
        "ca": fetch_corporate_actions(),
        "announcements": fetch_announcements(),
        "board_meetings": fetch_board_meetings(),
    }
