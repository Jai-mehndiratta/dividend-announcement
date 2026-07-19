"""FastAPI application — NSE Dividend Tracker."""

import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import database as db
from app.fetcher import fetch_all
from app.processor import process_corporate_actions, process_announcements

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

FETCH_TOKEN = os.getenv("FETCH_TOKEN", "change-me-to-a-random-string")


def _verify_fetch_token(request: Request) -> None:
    token = request.query_params.get("token", "")
    if FETCH_TOKEN != "change-me-to-a-random-string" and token != FETCH_TOKEN:
        raise HTTPException(status_code=403, detail="Invalid or missing token")


def _now_ist() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


def _run_fetch_job() -> None:
    try:
        start_time = time.time()
        data = fetch_all()
        ca_stats = process_corporate_actions(data.get("ca"), data.get("board_meetings"), data.get("fo_symbols"))
        ann_stats = process_announcements(data.get("announcements"))
        completed = db.auto_complete_events(db.market_date_ist())

        # Fetch current prices for all active symbols using Angel One
        symbols = db.get_all_active_symbols()
        if symbols:
            price_map = fetch_current_prices(symbols)
            price_rows = [
                {"symbol": sym, "date": db.market_date_ist(), "close_price": price}
                for sym, price in price_map.items()
                if price is not None
            ]
            if price_rows:
                db.upsert_price_history(price_rows)
                # Update dividend_events with latest price
                for sym, price in price_map.items():
                    if price is not None:
                        db.execute(
                            "UPDATE dividend_events SET current_market_price = ? WHERE company_id = (SELECT id FROM companies WHERE symbol = ?)",
                            (price, sym),
                        )

        stats = {
            **ca_stats,
            **ann_stats,
            "errors": 0,
            "execution_time_s": round(time.time() - start_time, 1),
        }
        db.insert_run_log(stats)
        print(f"[scheduler] Fetch complete: {stats}")
    except Exception as exc:
        print(f"[scheduler] Fetch failed: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="NSE Market Tools",
    description="Dividends tracker — automated from NSE",
    version="1.0.0",
    lifespan=lifespan,
)

_STATIC_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


def _format_price(val) -> str:
    if val is None or val == "":
        return "—"
    try:
        return "₹" + f"{float(val):,.2f}"
    except (ValueError, TypeError):
        return str(val)


def _format_yield(val) -> str:
    if val is None or val == "":
        return "—"
    try:
        return f"{float(val):.2f}%"
    except (ValueError, TypeError):
        return str(val)


def _yield_color(val) -> str:
    if val is None or val == "":
        return "text-gray-400"
    try:
        v = float(val)
    except (ValueError, TypeError):
        return "text-gray-400"
    if v >= 3:
        return "text-green-600 font-semibold"
    if v >= 2:
        return "text-green-500"
    if v >= 1:
        return "text-yellow-500"
    return "text-gray-500"


def _format_indian_date(val) -> str:
    if not val:
        return "—"
    try:
        parts = str(val).strip().split("-")
        if len(parts) == 3 and len(parts[0]) == 4:
            return f"{parts[2]}-{parts[1]}-{parts[0]}"
    except Exception:
        pass
    return str(val)


templates.env.filters["price"] = _format_price
templates.env.filters["yield_pct"] = _format_yield
templates.env.filters["yield_color"] = _yield_color
templates.env.filters["indian_date"] = _format_indian_date


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    stats = db.get_dashboard_stats()
    return templates.TemplateResponse(request, "home.html", {
        "stats": stats,
    })


@app.get("/dividends", response_class=HTMLResponse)
async def dividends_dashboard(
    request: Request,
    sort: str = Query("ex_date"),
    order: str = Query("asc"),
    fo_only: bool = Query(False),
    search: str = Query(""),
    min_yield: str = Query(""),
    new_today: bool = Query(False),
):
    min_yield_val = float(min_yield) if min_yield else None
    rows = db.get_active_events(
        fo_only=fo_only,
        include_incomplete=True,
    )
    if search:
        rows = [r for r in rows if search.lower() in r.get("symbol", "").lower() or search.lower() in r.get("company_name", "").lower()]
    if min_yield_val is not None:
        filtered = []
        for r in rows:
            price = r.get("current_market_price")
            amt = r.get("dividend_amount")
            if price and amt and price > 0:
                yld = (amt / price) * 100
                if yld >= min_yield_val:
                    filtered.append(r)
        rows = filtered
    if new_today:
        today = db.market_date_ist()
        rows = [r for r in rows if r.get("first_seen") == today]
    valid_sorts = {
        "symbol": "symbol", "company_name": "company_name",
        "current_market_price": "current_market_price",
        "dividend_amount": "dividend_amount",
        "dividend_yield_pct": "dividend_amount",
        "ex_date": "ex_date",
        "record_date": "record_date",
        "announcement_date": "announcement_date",
        "last_buy_date": "last_buy_date",
        "availability_status": "availability_status",
        "fo_eligible": "fo_eligible",
    }
    sort_col = valid_sorts.get(sort, "ex_date")
    reverse = order.lower() == "desc"
    if sort_col in ("ex_date", "announcement_date", "last_buy_date"):
        rows.sort(key=lambda r: r.get(sort_col) or "", reverse=reverse)
    elif sort_col == "dividend_amount":
        rows.sort(key=lambda r: r.get("dividend_amount") or 0, reverse=reverse)
    elif sort_col == "fo_eligible":
        rows.sort(key=lambda r: r.get("fo_eligible") or 0, reverse=reverse)
    else:
        rows.sort(key=lambda r: str(r.get(sort_col, "")), reverse=reverse)
    for r in rows:
        price = r.get("current_market_price")
        amt = r.get("dividend_amount")
        r["dividend_yield_pct"] = round((amt / price) * 100, 2) if price and amt and price > 0 else None

    company_ids = list({r["company_id"] for r in rows if r.get("company_id")})
    ann_map = db.get_latest_announcement_by_company_ids(company_ids)
    for r in rows:
        ann = ann_map.get(r["company_id"], {})
        r["attachment_file"] = ann.get("pdf_url", "")
        r["attachment_text"] = ann.get("raw_text", "")
        # Sync announcement_date to match the latest announcement being displayed
        if ann.get("timestamp"):
            r["announcement_date"] = ann["timestamp"].split(" ")[0]

    # Also include companies with dividend announcements but no CA data yet
    ann_only = db.get_announcement_only_companies(days_back=14)
    existing_company_ids = {r["company_id"] for r in rows}
    for ann in ann_only:
        if ann["company_id"] not in existing_company_ids:
            rows.append({
                "symbol": ann.get("symbol", ""),
                "company_name": ann.get("company_name", ""),
                "event_type": "Dividend",
                "announcement_date": ann.get("announcement_date", ""),
                "attachment_file": ann.get("attachment_file", ""),
                "attachment_text": ann.get("attachment_text", ""),
                "dividend_amount": None,
                "current_market_price": None,
                "ex_date": None,
                "record_date": None,
                "dividend_yield_pct": None,
                "fo_eligible": None,
                "company_id": ann.get("company_id"),
            })

    symbols = [r["symbol"] for r in rows if r.get("symbol")]
    price_map = db.get_latest_prices(symbols)
    for r in rows:
        r["current_market_price"] = price_map.get(r["symbol"])

    stats = db.get_dashboard_stats()
    last_updated = db.get_last_updated()
    market_date = db.market_date_ist()
    return templates.TemplateResponse(request, "dividends.html", {
        "rows": rows,
        "stats": stats,
        "last_updated": last_updated,
        "market_date": market_date,
        "sort": sort,
        "order": order,
        "fo_only": fo_only,
        "min_yield": min_yield_val,
        "search": search,
        "new_today": new_today,
    })


@app.get("/api/dividends")
async def api_dividends(
    sort: str = Query("ex_date"),
    order: str = Query("asc"),
    fo_only: bool = Query(False),
    min_yield: str = Query(""),
    search: str = Query(""),
    new_today: bool = Query(False),
):
    min_yield_val = float(min_yield) if min_yield else None
    rows = db.get_active_events(fo_only=fo_only, include_incomplete=True)
    if search:
        rows = [r for r in rows if search.lower() in r.get("symbol", "").lower() or search.lower() in r.get("company_name", "").lower()]
    if new_today:
        today = db.market_date_ist()
        rows = [r for r in rows if r.get("first_seen") == today]
    valid_sorts = {
        "symbol": "symbol", "company_name": "company_name",
        "current_market_price": "current_market_price",
        "dividend_amount": "dividend_amount",
        "ex_date": "ex_date",
        "record_date": "record_date",
        "announcement_date": "announcement_date",
        "fo_eligible": "fo_eligible",
    }
    sort_col = valid_sorts.get(sort, "ex_date")
    reverse = order.lower() == "desc"
    if sort_col in ("ex_date", "announcement_date", "record_date"):
        rows.sort(key=lambda r: r.get(sort_col) or "", reverse=reverse)
    elif sort_col == "dividend_amount":
        rows.sort(key=lambda r: r.get("dividend_amount") or 0, reverse=reverse)
    elif sort_col == "fo_eligible":
        rows.sort(key=lambda r: r.get("fo_eligible") or 0, reverse=reverse)
    else:
        rows.sort(key=lambda r: str(r.get(sort_col, "")), reverse=reverse)
    for r in rows:
        price = r.get("current_market_price")
        amt = r.get("dividend_amount")
        r["dividend_yield_pct"] = round((amt / price) * 100, 2) if price and amt and price > 0 else None

    company_ids = list({r["company_id"] for r in rows if r.get("company_id")})
    ann_map = db.get_latest_announcement_by_company_ids(company_ids)
    for r in rows:
        ann = ann_map.get(r["company_id"], {})
        r["attachment_file"] = ann.get("pdf_url", "")
        r["attachment_text"] = ann.get("raw_text", "")
        # Sync announcement_date to match the latest announcement being displayed
        if ann.get("timestamp"):
            r["announcement_date"] = ann["timestamp"].split(" ")[0]

    # Also include companies with dividend announcements but no CA data yet
    ann_only = db.get_announcement_only_companies(days_back=14)
    existing_company_ids = {r["company_id"] for r in rows}
    for ann in ann_only:
        if ann["company_id"] not in existing_company_ids:
            rows.append({
                "symbol": ann.get("symbol", ""),
                "company_name": ann.get("company_name", ""),
                "event_type": "Dividend",
                "announcement_date": ann.get("announcement_date", ""),
                "attachment_file": ann.get("attachment_file", ""),
                "attachment_text": ann.get("attachment_text", ""),
                "dividend_amount": None,
                "current_market_price": None,
                "ex_date": None,
                "record_date": None,
                "dividend_yield_pct": None,
                "fo_eligible": None,
                "company_id": ann.get("company_id"),
            })

    symbols = [r["symbol"] for r in rows if r.get("symbol")]
    price_map = db.get_latest_prices(symbols)
    for r in rows:
        r["current_market_price"] = price_map.get(r["symbol"])

    return {
        "rows": rows,
        "stats": db.get_dashboard_stats(),
        "last_updated": db.get_last_updated(),
        "market_date": db.market_date_ist(),
    }


@app.api_route("/fetch", methods=["GET", "POST"])
async def trigger_fetch(request: Request, background_tasks: BackgroundTasks):
    _verify_fetch_token(request)
    background_tasks.add_task(_run_fetch_job)
    return JSONResponse({
        "status": "ok",
        "message": "Fetch started in background.",
    })


@app.get("/api/health")
async def health():
    return {"status": "healthy", "dividend_count": db.get_event_count()}

