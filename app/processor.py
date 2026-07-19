"""Core dividend processing logic.

Builds dividend events from:
1. NSE Corporate Actions API (structured, reliable)
2. NSE Announcements API (regex-extracted fields)
3. NSE Board Meetings API (official announcement dates)

Merges all sources into dividend_events table.
"""

import re
from datetime import datetime, timedelta, timezone


def _now_ist() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


def _today_ist() -> datetime:
    ist = _now_ist()
    return datetime(ist.year, ist.month, ist.day)


def _parse_date(v: str | None) -> datetime | None:
    if not v:
        return None
    s = str(v).strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{1,2})[- ]([A-Za-z]{3})[A-Za-z]*[- ](\d{4})$", s)
    if m:
        months = {"jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,
                  "jul":7,"aug":8,"sep":9,"oct":10,"nov":11,"dec":12}
        mo = months.get(m.group(2).lower())
        if mo:
            return datetime(int(m.group(3)), mo, int(m.group(1)))
    return None


def _iso(d: datetime | None) -> str:
    return d.strftime("%Y-%m-%d") if d else ""


def _business_day_before(d: datetime) -> datetime:
    prev = d - timedelta(days=1)
    while prev.weekday() >= 5:
        prev -= timedelta(days=1)
    return prev


# ── Corporate Actions processing ─────────────────────────────────────────

def _is_dividend_subject(subject: str) -> bool:
    if not subject:
        return False
    return bool(re.search(r"dividend", subject, re.IGNORECASE))


def _extract_amount(subject: str) -> float | None:
    pattern = r"(?:rs\.?|re\.?|inr|₹)\s*([0-9]+(?:,[0-9]+)*(?:\.[0-9]+)?)"
    matches = re.findall(pattern, subject, re.IGNORECASE)
    if not matches:
        return None
    total = sum(float(m.replace(",", "")) for m in matches)
    return round(total, 2) if total > 0 else None


def _get_board_meeting_date(symbol: str, ex_date: datetime | None, board_meetings: list[dict] | None) -> str:
    if not board_meetings or not ex_date:
        return ""

    candidates = []
    for bm in board_meetings:
        bm_sym = str(bm.get("bm_symbol", "")).strip().upper()
        if bm_sym != symbol.upper():
            continue
        purpose = str(bm.get("bm_purpose", ""))
        if "dividend" not in purpose.lower():
            continue
        bm_date = _parse_date(str(bm.get("bm_date", "")).strip())
        if not bm_date or bm_date > ex_date:
            continue
        candidates.append(bm_date)

    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return _iso(candidates[0])


def process_corporate_actions(ca_records: list[dict] | None, board_meetings: list[dict] | None = None) -> dict:
    """Process corporate actions into dividend events.

    Returns stats dict with counts for run log.
    """
    from app.database import get_or_create_company, create_event, find_existing_event, update_event_fields, insert_announcement, market_date_ist

    if not ca_records:
        return {"ca_fetched": 0, "events_created": 0, "events_updated": 0, "rows": 0}

    today = _today_ist()
    created = 0
    updated = 0
    seen_keys: set[str] = set()

    for rec in ca_records:
        if not isinstance(rec, dict):
            continue

        sym = str(rec.get("symbol", "")).strip().upper()
        subject = str(rec.get("subject", "")).strip()

        if not sym or not _is_dividend_subject(subject):
            continue

        ex_date_raw = str(rec.get("exDate", "")).strip()
        ex_date = _parse_date(ex_date_raw)
        ex_str = _iso(ex_date)

        if ex_date and ex_date < today:
            continue

        last_buy = _iso(_business_day_before(ex_date)) if ex_date else ""

        key = f"{sym}|{ex_str}|{subject}"
        if key in seen_keys:
            continue
        seen_keys.add(key)

        amount = _extract_amount(subject)
        company_name = str(rec.get("comp", "")).strip() or sym
        company_id = get_or_create_company(sym, company_name)
        ann_date = _get_board_meeting_date(sym, ex_date, board_meetings)

        # Determine financial year from ex_date
        fy = None
        if ex_date:
            fy_year = ex_date.year
            fy = f"{fy_year}-{str(fy_year + 1)[2:]}" if ex_date.month >= 4 else f"{fy_year - 1}-{str(fy_year)[2:]}"

        # Try to find existing event by (company_id, financial_year, event_type=None, ex_date)
        event_type = None
        if "interim" in subject.lower():
            event_type = "Interim"
        elif "final" in subject.lower():
            event_type = "Final"
        elif "special" in subject.lower():
            event_type = "Special"

        existing = find_existing_event(company_id, fy, event_type, ex_str)

        if existing:
            event_id = existing["id"]
            updates = {}
            if amount is not None and existing.get("dividend_amount") != amount:
                updates["dividend_amount"] = amount
            if ex_str and not existing.get("ex_date"):
                updates["ex_date"] = ex_str
            if updates:
                update_event_fields(event_id, updates, "")
                updated += 1
        else:
            event_data = {
                "company_id": company_id,
                "event_type": event_type or "Dividend",
                "status": "Active",
                "announcement_date": ann_date,
                "dividend_amount": amount,
                "record_date": None,
                "ex_date": ex_str or None,
                "agm_date": None,
                "payment_date": None,
                "financial_year": fy,
                "source": "corporate_actions",
            }
            event_id = create_event(event_data)
            created += 1

    return {
        "ca_fetched": len(ca_records),
        "events_created": created,
        "events_updated": updated,
        "rows": created + updated,
    }


# ── Announcements processing ─────────────────────────────────────────────

def process_announcements(announcements: list[dict] | None) -> dict:
    """Process corporate announcements into dividend events.

    Uses regex extraction from headline + description text only.
    No PDF downloads.
    """
    from app.announcement_parser import is_potential_dividend_announcement, extract_fields_from_text
    from app.database import get_or_create_company, find_existing_event, create_event, update_event_fields, insert_announcement, market_date_ist

    if not announcements:
        return {"announcements_fetched": 0, "events_created": 0, "events_updated": 0}

    created = 0
    updated = 0
    today_str = market_date_ist()

    for a in announcements:
        seq_id = str(a.get("seq_id") or "")
        symbol = (a.get("symbol") or "").strip().upper()
        headline = a.get("desc") or ""
        desc = a.get("attchmntText") or ""
        timestamp = a.get("an_dt") or a.get("sort_date") or a.get("news_dt") or today_str

        if not symbol or not seq_id:
            continue

        from app.database import get_announcement
        if get_announcement(seq_id) is not None:
            continue

        if not is_potential_dividend_announcement(headline, desc):
            company_name = a.get("sm_name") or a.get("companyName") or symbol
            company_id = get_or_create_company(symbol, company_name)
            insert_announcement({
                "id": seq_id, "event_id": None, "company_id": company_id,
                "exchange": a.get("exchange", "NSE"), "timestamp": timestamp,
                "headline": headline, "pdf_url": a.get("attchmntFile") or "",
                "raw_text": "", "extracted_fields": json.dumps({"skip_reason": "not_dividend"}),
                "parsing_confidence": 0.0, "doc_type": "unrelated", "is_new_event": 0,
            })
            continue

        fields = extract_fields_from_text(f"{headline}\n{desc}")
        has_amount = fields.get("dividend_amount") is not None
        has_ex = fields.get("ex_date") is not None
        has_rec = fields.get("record_date") is not None

        if not has_amount and not has_ex and not has_rec:
            company_name = a.get("sm_name") or a.get("companyName") or symbol
            company_id = get_or_create_company(symbol, company_name)
            insert_announcement({
                "id": seq_id, "event_id": None, "company_id": company_id,
                "exchange": a.get("exchange", "NSE"), "timestamp": timestamp,
                "headline": headline, "pdf_url": a.get("attchmntFile") or "",
                "raw_text": "", "extracted_fields": json.dumps({"skip_reason": "no_fields"}),
                "parsing_confidence": 0.0, "doc_type": "procedural_notice", "is_new_event": 0,
            })
            continue

        company_name = a.get("sm_name") or a.get("companyName") or symbol
        company_id = get_or_create_company(symbol, company_name)

        fy = fields.get("financial_year")
        event_type = fields.get("dividend_type")
        ex_str = fields.get("ex_date")
        existing = find_existing_event(company_id, fy, event_type, ex_str)

        if existing:
            event_id = existing["id"]
            updates = {}
            for f in ["dividend_amount", "dividend_percentage", "face_value",
                       "record_date", "ex_date", "agm_date", "payment_date", "financial_year"]:
                val = fields.get(f)
                if val is not None and existing.get(f) != val:
                    updates[f] = val
            if updates:
                update_event_fields(event_id, updates, seq_id)
                updated += 1
        else:
            event_data = {
                "company_id": company_id,
                "event_type": event_type or "Dividend",
                "status": "Active",
                "announcement_date": timestamp[:10] if timestamp else "",
                "dividend_amount": fields.get("dividend_amount"),
                "dividend_percentage": fields.get("dividend_percentage"),
                "face_value": fields.get("face_value"),
                "record_date": fields.get("record_date"),
                "ex_date": fields.get("ex_date"),
                "agm_date": fields.get("agm_date"),
                "payment_date": fields.get("payment_date"),
                "financial_year": fy,
                "source": "announcements",
            }
            event_id = create_event(event_data)
            created += 1

        insert_announcement({
            "id": seq_id, "event_id": event_id, "company_id": company_id,
            "exchange": a.get("exchange", "NSE"), "timestamp": timestamp,
            "headline": headline, "pdf_url": a.get("attchmntFile") or "",
            "raw_text": "", "extracted_fields": json.dumps(fields),
            "parsing_confidence": 0.75, "doc_type": "dividend_declaration", "is_new_event": 1,
        })

    return {
        "announcements_fetched": len(announcements) if announcements else 0,
        "events_created": created,
        "events_updated": updated,
    }
