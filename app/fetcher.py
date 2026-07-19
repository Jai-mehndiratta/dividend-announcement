"""Exchange data fetcher — corporate actions, announcements, board meetings, F&O bhavcopy."""

import io
import os
import re
import zipfile
from datetime import datetime, timedelta, timezone

import csv
from curl_cffi import requests

from dotenv import load_dotenv
load_dotenv()


_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Origin": "https://www.nseindia.com",
    "Referer": "https://www.nseindia.com/",
}


from urllib.parse import quote, urlparse, urlunparse

def _safe_proxy_url(proxy_url: str) -> str:
    if not proxy_url:
        return ""
    proxy_url = proxy_url.strip()
    if "***" in proxy_url or not proxy_url:
        return ""
    try:
        scheme = "http"
        rest = proxy_url
        if "://" in proxy_url:
            scheme, rest = proxy_url.split("://", 1)
            
        if "@" in rest:
            creds, host_part = rest.rsplit("@", 1)
            if ":" in creds:
                user, passwd = creds.split(":", 1)
                creds = f"{quote(user)}:{quote(passwd)}"
            else:
                creds = quote(creds)
            safe_rest = f"{creds}@{host_part}"
        else:
            host_part = rest
            safe_rest = host_part
            
        if not host_part or "***" in host_part:
            return ""
            
        if ":" in host_part:
            _, port = host_part.rsplit(":", 1)
            port = port.replace("]", "")
            if not port.isdigit():
                return ""
                
        return f"{scheme}://{safe_rest}"
    except Exception:
        return ""


def _parse_proxy_list(proxy_env: str) -> list[str]:
    if not proxy_env:
        return []
    proxies = []
    for p in proxy_env.split(","):
        p = p.strip()
        safe = _safe_proxy_url(p)
        if safe:
            proxies.append(safe)
    return proxies


def _session(proxy_list: list[str] | None = None, attempt_index: int = 0) -> requests.Session:
    s = requests.Session(impersonate="chrome")
    s.headers.update(_HEADERS)
    if proxy_list:
        idx = attempt_index % len(proxy_list)
        proxy_url = proxy_list[idx]
        s.proxies = {
            "http": proxy_url,
            "https": proxy_url,
        }
    else:
        s.proxies = {
            "http": "",
            "https": "",
        }
    return s


def _check_proxy(proxy_url: str, timeout: int = 5) -> bool:
    """Quick connectivity check for a proxy using the actual NSE API."""
    s = None
    try:
        s = requests.Session(impersonate="chrome")
        s.proxies = {"http": proxy_url, "https": proxy_url}
        s.headers.update(_HEADERS)
        url = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=01-01-2025&to_date=01-01-2025"
        resp = s.get(url, timeout=timeout)
        return resp is not None and resp.status_code == 200
    except Exception:
        return False
    finally:
        if s:
            try:
                s.close()
            except Exception:
                pass


def _get_healthy_proxies(proxy_list: list[str]) -> list[str]:
    if not proxy_list:
        return []
    healthy = []
    print(f"[fetcher] Checking {len(proxy_list)} proxies...")
    for proxy in proxy_list:
        if _check_proxy(proxy):
            healthy.append(proxy)
            print(f"[fetcher] Proxy OK: {proxy}")
        else:
            print(f"[fetcher] Proxy dead: {proxy}")
    print(f"[fetcher] Healthy proxies: {len(healthy)}/{len(proxy_list)}")
    return healthy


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


def _fetch_url_with_retry(url: str, timeout: int = 60, is_json: bool = True, proxy_list: list[str] | None = None):
    for attempt in range(3):
        s = _session(proxy_list=proxy_list, attempt_index=attempt)
        proxy_url = s.proxies.get("http", "") if s.proxies else ""
        try:
            _warm_cookies(s)
            print(f"[fetcher] Attempt {attempt+1} to {url.split('?')[0]} using proxy {proxy_url or 'direct'}")
            resp = s.get(url, timeout=timeout)
            if resp and resp.status_code == 200:
                return resp.json() if is_json else resp.content
            else:
                code = resp.status_code if resp else "No response"
                print(f"[fetcher] Attempt {attempt+1} to {url.split('?')[0]} failed with status {code}")
        except Exception as exc:
            print(f"[fetcher] Attempt {attempt+1} to {url.split('?')[0]} exception: {exc}")
        finally:
            s.close()
    return None


def _get_proxy_list() -> list[str]:
    raw = os.getenv("NSE_PROXY", "").strip()
    proxies = _parse_proxy_list(raw)
    healthy = _get_healthy_proxies(proxies)
    print(f"[fetcher] Using {len(healthy)} healthy NSE proxies")
    return healthy


def fetch_corporate_actions(proxy_list: list[str] | None = None) -> list[dict] | None:
    from_date, to_date = _date_window()
    url = (
        "https://www.nseindia.com/api/corporates-corporateActions"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    data = _fetch_url_with_retry(url, proxy_list=proxy_list)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    return None


def fetch_announcements(proxy_list: list[str] | None = None) -> list[dict] | None:
    from_date, to_date = _date_window(days_back=180, days_forward=30)
    url = (
        "https://www.nseindia.com/api/corporate-announcements"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    data = _fetch_url_with_retry(url, proxy_list=proxy_list)
    if isinstance(data, list):
        return data
    return None


def fetch_board_meetings(proxy_list: list[str] | None = None) -> list[dict] | None:
    ist = _now_ist()
    today = datetime(ist.year, ist.month, ist.day)
    from_date = _ddmmyyyy(today - timedelta(days=180))
    to_date = _ddmmyyyy(today + timedelta(days=180))
    url = (
        "https://www.nseindia.com/api/corporate-board-meetings"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    data = _fetch_url_with_retry(url, proxy_list=proxy_list)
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


def fetch_fo_symbols(proxy_list: list[str] | None = None) -> set[str] | None:
    d = _bhavcopy_date()
    date_str = d.strftime("%Y%m%d")
    url = (
        f"https://nsearchives.nseindia.com/content/fo/"
        f"BhavCopy_NSE_FO_0_0_0_{date_str}_F_0000.csv.zip"
    )
    content = _fetch_url_with_retry(url, is_json=False, proxy_list=proxy_list)
    if not content:
        return None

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


def _warm_cookies(session: requests.Session) -> None:
    try:
        session.get("https://www.nseindia.com/", timeout=15)
    except Exception:
        pass


def fetch_all() -> dict:
    proxy_list = _get_proxy_list()
    ca = fetch_corporate_actions(proxy_list=proxy_list)
    announcements = fetch_announcements(proxy_list=proxy_list)
    board_meetings = fetch_board_meetings(proxy_list=proxy_list)
    fo_symbols = fetch_fo_symbols(proxy_list=proxy_list)
    return {
        "ca": ca if ca is not None else [],
        "announcements": announcements if announcements is not None else [],
        "board_meetings": board_meetings if board_meetings is not None else [],
        "fo_symbols": fo_symbols if fo_symbols is not None else set(),
    }


def fetch_current_prices(symbols: list[str]) -> dict[str, float | None]:
    """Fetch current prices using Yahoo Finance."""
    if not symbols:
        return {}
    return _fetch_yahoo_prices(symbols)


def _fetch_yahoo_prices(symbols: list[str]) -> dict[str, float | None]:
    """Fallback price fetcher using Yahoo Finance chart API."""
    result: dict[str, float | None] = {sym: None for sym in symbols}
    proxy_list = _get_proxy_list()
    
    def fetch_single_price(sym: str) -> tuple[str, float | None]:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}.NS"
        s = _session(proxy_list=proxy_list, attempt_index=0)
        try:
            resp = s.get(url, timeout=10)
            if not resp or resp.status_code != 200:
                return sym, None
            data = resp.json()
            chart_result = data.get("chart", {}).get("result")
            if not chart_result or not isinstance(chart_result, list):
                return sym, None
            meta = chart_result[0].get("meta", {})
            price = meta.get("regularMarketPrice")
            if price is not None:
                return sym, float(price)
        except Exception:
            pass
        finally:
            s.close()
        return sym, None

    from concurrent.futures import ThreadPoolExecutor, as_completed
    try:
        with ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(fetch_single_price, sym) for sym in symbols]
            for future in as_completed(futures):
                sym, price = future.result()
                if price is not None:
                    result[sym] = price
    except Exception as exc:
        print(f"[fetcher] Yahoo Finance request failed: {exc}")
    return result
