"""Angel One API client for fetching stock prices."""

import json
import os
import time
from typing import Any

import pyotp
import requests

from app.database import get_connection

_ANGEL_ONE_BASE_URL = "https://apiconnect.angelbroking.com"
_ANGEL_ONE_LOGIN_URL = f"{_ANGEL_ONE_BASE_URL}/rest/auth/angelbroking/user/v1/loginByPassword"
_ANGEL_ONE_PRICE_URL = f"{_ANGEL_ONE_BASE_URL}/rest/secure/v1/market/fullMarketQuote"
_ANGEL_ONE_LTP_URL = f"{_ANGEL_ONE_BASE_URL}/rest/secure/v1/market/ltp"


def _get_env(key: str) -> str:
    val = os.getenv(key, "")
    if not val:
        raise RuntimeError(f"{key} not set in .env")
    return val


def _get_totp_code() -> str:
    secret = _get_env("ANGEL_TOTP_SECRET")
    totp = pyotp.TOTP(secret)
    return totp.now()


def _login() -> dict[str, Any]:
    """Login to Angel One and return auth tokens."""
    api_key = _get_env("ANGEL_API_KEY")
    client_id = _get_env("ANGEL_CLIENT_ID")
    mpin = _get_env("ANGEL_MPIN")
    totp_code = _get_totp_code()
    client_type = os.getenv("BROKER_CLIENT_TYPE", "angel_one")

    payload = {
        "clientcode": client_id,
        "password": mpin,
        "totp": totp_code,
        "apiKey": api_key,
    }

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1",
        "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00",
        "X-PrivateKey": api_key,
    }

    resp = requests.post(_ANGEL_ONE_LOGIN_URL, json=payload, headers=headers, timeout=15)
    resp.raise_for_status()
    data = resp.json()

    if data.get("status") is False or data.get("data", {}).get("jwtToken") is None:
        raise RuntimeError(f"Angel One login failed: {data}")

    return {
        "jwt_token": data["data"]["jwtToken"],
        "refresh_token": data["data"]["refreshToken"],
        "feed_token": data["data"]["feedToken"],
    }


def _get_headers(tokens: dict[str, Any]) -> dict[str, str]:
    api_key = _get_env("ANGEL_API_KEY")
    return {
        "Authorization": f"Bearer {tokens['jwt_token']}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1",
        "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00",
        "X-PrivateKey": api_key,
    }


def fetch_prices(symbols: list[str]) -> dict[str, float | None]:
    """Fetch current prices for a list of symbols from Angel One.

    Args:
        symbols: List of NSE symbols (e.g., ["RELIANCE", "TCS", "INFY"])

    Returns:
        Dict mapping symbol -> price (float) or None if unavailable
    """
    if not symbols:
        return {}

    tokens = _login()
    results: dict[str, float | None] = {sym: None for sym in symbols}

    try:
        # Angel One uses exchange token mapping. For NSE cash market:
        # Symbol format: "RELIANCE-EQ" for cash, but we can try plain symbol first
        # The API expects: {"symbols": "RELIANCE-EQ,TCS-EQ,INFY-EQ"}

        # Try batch LTP request first (faster)
        symbol_batch = ",".join(f"{s}-EQ" for s in symbols)
        payload = {"symbols": symbol_batch}

        headers = _get_headers(tokens)
        resp = requests.post(_ANGEL_ONE_LTP_URL, json=payload, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        if data.get("status") and data.get("data"):
            for item in data["data"]:
                symbol = item.get("tradingSymbol", "").replace("-EQ", "")
                ltp = item.get("ltp")
                if symbol in results and ltp is not None:
                    try:
                        results[symbol] = float(ltp)
                    except (ValueError, TypeError):
                        pass

        # Fallback: try individual full market quote for missing symbols
        missing = [s for s in symbols if results.get(s) is None]
        if missing:
            _fetch_full_quotes(missing, results, tokens)

    except Exception as exc:
        print(f"[angelone] Price fetch failed: {exc}")
    finally:
        # Clean up tokens from memory
        tokens.clear()

    return results


def _fetch_full_quotes(symbols: list[str], results: dict[str, float | None], tokens: dict[str, Any]) -> None:
    """Fallback: fetch full market quotes for individual symbols."""
    headers = _get_headers(tokens)

    for sym in symbols:
        try:
            payload = {"symbol": f"{sym}-EQ", "exchange": "NSE"}
            resp = requests.post(_ANGEL_ONE_PRICE_URL, json=payload, headers=headers, timeout=10)
            resp.raise_for_status()
            data = resp.json()

            if data.get("status") and data.get("data"):
                price = data["data"].get("lastPrice")
                if price is not None:
                    try:
                        results[sym] = float(price)
                    except (ValueError, TypeError):
                        pass
        except Exception:
            pass


def get_price_history(symbol: str, days: int = 30) -> list[dict[str, Any]]:
    """Fetch historical price data for a symbol.

    Args:
        symbol: NSE symbol
        days: Number of days of history

    Returns:
        List of {"date": "YYYY-MM-DD", "close": float} dicts
    """
    tokens = _login()
    results: list[dict[str, Any]] = []

    try:
        to_date = time.strftime("%Y-%m-%d")
        from_date = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))

        payload = {
            "symbol": f"{symbol}-EQ",
            "exchange": "NSE",
            "fromdate": from_date,
            "todate": to_date,
            "interval": "ONE_DAY",
        }

        headers = _get_headers(tokens)
        resp = requests.post(
            f"{_ANGEL_ONE_BASE_URL}/rest/secure/v1/market/historicalData",
            json=payload,
            headers=headers,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()

        if data.get("status") and data.get("data"):
            for candle in data["data"]:
                results.append({
                    "date": candle.get("date", ""),
                    "close": float(candle.get("close", 0)),
                })
    except Exception as exc:
        print(f"[angelone] History fetch failed for {symbol}: {exc}")
    finally:
        tokens.clear()

    return results


def sync_price_history(days: int = 30) -> dict[str, float]:
    """Sync price history for all active symbols.

    Fetches recent prices for all symbols in dividend_events
    and updates price_history table.

    Returns:
        Dict of symbol -> latest price
    """
    conn = get_connection()
    try:
        symbols = [r["symbol"] for r in conn.execute(
            "SELECT DISTINCT c.symbol FROM dividend_events de "
            "JOIN companies c ON de.company_id = c.id "
            "WHERE de.status = 'Active'"
        ).fetchall()]
    finally:
        conn.close()

    if not symbols:
        return {}

    price_map = fetch_prices(symbols)

    # Update price_history table
    today = time.strftime("%Y-%m-%d")
    conn = get_connection()
    try:
        for sym, price in price_map.items():
            if price is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO price_history (symbol, date, close_price) VALUES (?, ?, ?)",
                    (sym, today, price),
                )
        conn.commit()
    finally:
        conn.close()

    return price_map
