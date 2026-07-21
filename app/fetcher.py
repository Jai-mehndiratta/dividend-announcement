"""Exchange data fetcher — corporate actions, announcements, board meetings, F&O bhavcopy."""

import io
import os
import re
import zipfile
import random
from datetime import datetime, timedelta, timezone

import csv
from curl_cffi import requests

from dotenv import load_dotenv
load_dotenv()


_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:126.0) Gecko/20100101 Firefox/126.0",
]

_HEADERS_BASE = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Origin": "https://www.nseindia.com",
    "Referer": "https://www.nseindia.com/",
}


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
                from urllib.parse import quote
                creds = f"{quote(user)}:{quote(passwd)}"
            else:
                from urllib.parse import quote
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


def _get_proxy() -> str:
    raw = os.getenv("NSE_PROXY", "").strip()
    if not raw:
        return ""
    for p in raw.split(","):
        p = p.strip()
        safe = _safe_proxy_url(p)
        if safe:
            return safe
    return ""


def _now_ist() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


def _ddmmyyyy(d: datetime) -> str:
    return d.strftime("%d-%m-%Y")


def _date_window(days_back: int = 3, days_forward: int = 1) -> tuple[str, str]:
    ist = _now_ist()
    today = datetime(ist.year, ist.month, ist.day)
    return (
        _ddmmyyyy(today - timedelta(days=days_back)),
        _ddmmyyyy(today + timedelta(days=days_forward)),
    )


def _create_session(proxy_url: str = "") -> requests.Session:
    s = requests.Session(impersonate="chrome")
    ua = random.choice(_USER_AGENTS)
    headers = {
        "User-Agent": ua,
        **_HEADERS_BASE,
    }
    s.headers.update(headers)
    if proxy_url:
        s.proxies = {"http": proxy_url, "https": proxy_url}
    else:
        s.proxies = {"http": "", "https": ""}
    return s


def _warm_cookies(session: requests.Session) -> None:
    try:
        session.get("https://www.nseindia.com/", timeout=20)
    except Exception:
        pass


def _fetch_with_retry(session: requests.Session, url: str, timeout: int = 30, is_json: bool = True) -> bytes | dict | None:
    for attempt in range(2):
        try:
            _warm_cookies(session)
            resp = session.get(url, timeout=timeout)
            if resp and resp.status_code == 200:
                return resp.json() if is_json else resp.content
            else:
                code = resp.status_code if resp else "No response"
                print(f"[fetcher] Attempt {attempt+1} to {url.split('?')[0]} failed with status {code}")
        except Exception as exc:
            print(f"[fetcher] Attempt {attempt+1} to {url.split('?')[0]} exception: {exc}")
    return None


def fetch_corporate_actions(session: requests.Session) -> list[dict] | None:
    from_date, to_date = _date_window(days_back=180, days_forward=120)
    url = (
        "https://www.nseindia.com/api/corporates-corporateActions"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    data = _fetch_with_retry(session, url)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    print("[fetcher] CA date-filtered fetch failed, trying without date params...")
    fallback_url = "https://www.nseindia.com/api/corporates-corporateActions?index=equities"
    data = _fetch_with_retry(session, fallback_url)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    return None


def fetch_announcements(session: requests.Session) -> list[dict] | None:
    from_date, to_date = _date_window(days_back=60, days_forward=30)
    url = (
        "https://www.nseindia.com/api/corporate-announcements"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    data = _fetch_with_retry(session, url)
    if isinstance(data, list):
        return data
    print("[fetcher] Announcements date-filtered fetch failed, trying without date params...")
    fallback_url = "https://www.nseindia.com/api/corporate-announcements?index=equities"
    data = _fetch_with_retry(session, fallback_url)
    if isinstance(data, list):
        return data
    return None


def fetch_board_meetings(session: requests.Session) -> list[dict] | None:
    ist = _now_ist()
    today = datetime(ist.year, ist.month, ist.day)
    from_date = _ddmmyyyy(today - timedelta(days=90))
    to_date = _ddmmyyyy(today + timedelta(days=30))
    url = (
        "https://www.nseindia.com/api/corporate-board-meetings"
        f"?index=equities&from_date={from_date}&to_date={to_date}"
    )
    data = _fetch_with_retry(session, url)
    if isinstance(data, list):
        return data
    print("[fetcher] Board meetings date-filtered fetch failed, trying without date params...")
    fallback_url = "https://www.nseindia.com/api/corporate-board-meetings?index=equities"
    data = _fetch_with_retry(session, fallback_url)
    if isinstance(data, list):
        return data
    return None


def fetch_fo_symbols(session: requests.Session) -> set[str] | None:
    d = _bhavcopy_date()
    date_str = d.strftime("%Y%m%d")
    url = (
        f"https://nsearchives.nseindia.com/content/fo/"
        f"BhavCopy_NSE_FO_0_0_0_{date_str}_F_0000.csv.zip"
    )
    content = _fetch_with_retry(session, url, is_json=False)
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


def _bhavcopy_date() -> datetime:
    ist = _now_ist()
    d = datetime(ist.year, ist.month, ist.day)
    if ist.hour < 18:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def fetch_all(fetch_cycles: int = 1) -> dict:
    proxy_url = _get_proxy()
    print(f"[fetcher] Creating persistent NSE session (proxy={'yes' if proxy_url else 'direct'})")

    all_ca: list[dict] = []
    all_ann: list[dict] = []
    all_bm: list[dict] = []
    seen_ca_ids: set[str] = set()
    seen_ann_ids: set[str] = set()
    seen_bm_ids: set[str] = set()

    for cycle in range(fetch_cycles):
        print(f"[fetcher] === Fetch cycle {cycle+1}/{fetch_cycles} ===")
        session = _create_session(proxy_url=proxy_url)
        try:
            probe = _fetch_with_retry(session, "https://www.nseindia.com/", timeout=15, is_json=False)
            if probe is None:
                print("[fetcher] WARNING: Cannot reach nseindia.com from this environment. Skipping cycle.")
                continue
            print(f"[fetcher] NSE homepage reachable ({len(probe)} bytes). Session warmed.")

            ca = fetch_corporate_actions(session) or []
            ann = fetch_announcements(session) or []
            bm = fetch_board_meetings(session) or []
            fo = fetch_fo_symbols(session) or set()

            for item in ca:
                item_id = item.get("symbol", "") + item.get("exDate", "") + item.get("subject", "")
                if item_id not in seen_ca_ids:
                    seen_ca_ids.add(item_id)
                    all_ca.append(item)

            for item in ann:
                item_id = item.get("symbol", "") + item.get("an_dt", "") + item.get("attchmntFile", "")
                if item_id not in seen_ann_ids:
                    seen_ann_ids.add(item_id)
                    all_ann.append(item)

            for item in bm:
                item_id = item.get("symbol", "") + item.get("bm_date", "")
                if item_id not in seen_bm_ids:
                    seen_bm_ids.add(item_id)
                    all_bm.append(item)

            print(f"[fetcher] Cycle {cycle+1} accumulated: CA={len(all_ca)}, Ann={len(all_ann)}, BM={len(all_bm)}, FO={len(fo)}")
        finally:
            session.close()

    print(f"[fetcher] Final totals: CA={len(all_ca)}, Announcements={len(all_ann)}, Board meetings={len(all_bm)}")
    return {
        "ca": all_ca,
        "announcements": all_ann,
        "board_meetings": all_bm,
        "fo_symbols": fetch_fo_symbols(_create_session(proxy_url=proxy_url)) or set(),
    }


def fetch_current_prices(symbols: list[str]) -> dict[str, float | None]:
    """Fetch current prices using Yahoo Finance."""
    if not symbols:
        return {}
    return _fetch_yahoo_prices(symbols)


def _fetch_yahoo_prices(symbols: list[str]) -> dict[str, float | None]:
    """Fallback price fetcher using Yahoo Finance chart API."""
    result: dict[str, float | None] = {sym: None for sym in symbols}

    def fetch_single_price(sym: str) -> tuple[str, float | None]:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}.NS"
        s = _create_session()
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
