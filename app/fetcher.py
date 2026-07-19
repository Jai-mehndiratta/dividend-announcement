"""NSE data fetcher — corporate actions, announcements, board meetings, F&O bhavcopy."""

import io
import re
import zipfile
from datetime import datetime, timedelta, timezone

import csv
from curl_cffi import requests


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
    s = requests.Session(impersonate="chrome120")
    s.headers.update(_HEADERS)
    return s


def _warm_cookies(session: requests.Session) -> None:
    try:
        session.get("https://www.nseindia.com/", timeout=15)
    except Exception:
        pass


def _now_ist() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


def _ddmmyyyy(d: datetime) -> str:
    return d.strftime("%d-%m-%Y")


def _date_window(days_back: int = 365, days_forward: int = 120) -> tuple[str, str]:
    ist = _now_ist()
    today = datetime(ist.year, ist.month, ist.day)
    return (
        _ddmmyyyy(today - timedelta(days=days_back)),
        _ddmmyyyy(today + timedelta(days=days_forward)),
    )


def fetch_corporate_actions() -> list[dict] | None:
    from_date, to_date = _date_window()
    url = (
        "https://www.nseindia.com/api/corporates-corporateActions"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    s = _session()
    try:
        _warm_cookies(s)
        resp = s.get(url, timeout=60)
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


def fetch_announcements() -> list[dict] | None:
    from_date, to_date = _date_window(days_back=180, days_forward=30)
    url = (
        "https://www.nseindia.com/api/corporate-announcements"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    s = _session()
    try:
        _warm_cookies(s)
        resp = s.get(url, timeout=60)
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


def fetch_board_meetings() -> list[dict] | None:
    ist = _now_ist()
    today = datetime(ist.year, ist.month, ist.day)
    from_date = _ddmmyyyy(today - timedelta(days=180))
    to_date = _ddmmyyyy(today + timedelta(days=180))
    url = (
        "https://www.nseindia.com/api/corporate-board-meetings"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    s = _session()
    try:
        _warm_cookies(s)
        resp = s.get(url, timeout=60)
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


def _bhavcopy_date() -> datetime:
    ist = _now_ist()
    d = datetime(ist.year, ist.month, ist.day)
    if ist.hour < 18:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def fetch_fo_symbols() -> set[str] | None:
    d = _bhavcopy_date()
    date_str = d.strftime("%Y%m%d")
    url = (
        f"https://nsearchives.nseindia.com/content/fo/"
        f"BhavCopy_NSE_FO_0_0_0_{date_str}_F_0000.csv.zip"
    )
    s = _session()
    try:
        _warm_cookies(s)
        resp = s.get(url, timeout=60)
        if resp.status_code != 200:
            print(f"[fetcher] F&O bhavcopy HTTP {resp.status_code}")
            return None
        content = resp.content
    except Exception as exc:
        print(f"[fetcher] F&O bhavcopy request failed: {exc}")
        return None
    finally:
        s.close()

    fo_set = set()
    index_pattern = re.compile(
        r"^(NIFTY|BANKNIFTY|FINNIFTY|MIDCPNIFTY|NIFTYNXT)", re.IGNORECASE
    )
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            csv_name = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_name:
                return fo_set
            with zf.open(csv_name[0]) as f:
                text_stream = io.TextIOWrapper(f, encoding="utf-8-sig")
                reader = csv.reader(text_stream)
                try:
                    headers = next(reader)
                except StopIteration:
                    return fo_set
                headers = [h.strip() for h in headers]
                col_instr_idx = None
                for candidate in ["FinInstrmTp", "INSTRUMENT", "instrument"]:
                    if candidate in headers:
                        col_instr_idx = headers.index(candidate)
                        break
                col_symbol_idx = None
                for candidate in ["TckrSymb", "SYMBOL", "symbol"]:
                    if candidate in headers:
                        col_symbol_idx = headers.index(candidate)
                        break
                if col_symbol_idx is None:
                    return fo_set
                for row in reader:
                    if not row or len(row) <= col_symbol_idx:
                        continue
                    sym = row[col_symbol_idx].strip()
                    if not sym:
                        continue
                    if col_instr_idx is not None and len(row) > col_instr_idx:
                        instr = row[col_instr_idx].strip().upper()
                        is_stock = instr in ("STF", "STO", "FUTSTK", "OPTSTK")
                        if instr and not is_stock:
                            continue
                    if index_pattern.match(sym.upper()):
                        continue
                    fo_set.add(sym)
    except Exception as exc:
        print(f"[fetcher] F&O bhavcopy parse failed: {exc}")
        return None
    return fo_set


def fetch_all() -> dict:
    return {
        "ca": fetch_corporate_actions(),
        "announcements": fetch_announcements(),
        "board_meetings": fetch_board_meetings(),
        "fo_symbols": fetch_fo_symbols(),
    }


def fetch_current_prices(symbols: list[str]) -> dict[str, float | None]:
    """Fetch current prices using Angel One API."""
    if not symbols:
        return {}
    try:
        from app.angelone import fetch_prices
        return fetch_prices(symbols)
    except Exception as exc:
        print(f"[fetcher] Angel One price fetch failed: {exc}")
        return {sym: None for sym in symbols}
