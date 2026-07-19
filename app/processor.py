"""Core dividend processing logic."""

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


def _detect_dividend_type(subject: str, details: str = "") -> str | None:
    combined = f"{subject or ''} {details or ''}".lower()
    if "special dividend" in combined or "special div" in combined:
        return "Special"
    if "interim dividend" in combined or "interim div" in combined:
        return "Interim"
    if "final dividend" in combined or "final div" in combined:
        return "Final"
    return None


def _extract_amount(subject: str) -> float | None:
    pattern = r"(?:rs\.?|re\.?|inr|₹)\s*([0-9]+(?:,[0-9]+)*(?:\.[0-9]+)?)"
    matches = re.findall(pattern, subject, re.IGNORECASE)
    if not matches:
        return None
    total = sum(float(m.replace(",", "")) for m in matches)
    return round(total, 2) if total > 0 else None


def _extract_face_value(subject: str) -> float | None:
    patterns = [
        r"face\s+value\s+(?:of\s+)?(?:rs\.?|re\.?|inr|₹)?\s*([0-9]+)",
        r"(?:rs\.?|re\.?|inr|₹)\s*([0-9]+)\s*(?:face|fv)",
    ]
    for pattern in patterns:
        match = re.search(pattern, subject, re.IGNORECASE)
        if match:
            try:
                return float(match.group(1))
            except (ValueError, TypeError):
                pass
    return None


def _parse_record_date(rec: dict) -> str | None:
    raw = str(rec.get("recDate", "")).strip()
    if not raw or raw == "-":
        return None
    d = _parse_date(raw)
    return _iso(d) if d else None


def _parse_broadcast_date(rec: dict) -> str | None:
    raw = rec.get("caBroadcastDate")
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s == "-" or s.lower() == "null":
        return None
    d = _parse_date(s)
    return _iso(d) if d else None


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


def _determine_financial_year(ex_date: datetime | None) -> str | None:
    if not ex_date:
        return None
    fy_year = ex_date.year
    if ex_date.month >= 4:
        return f"{fy_year}-{str(fy_year + 1)[2:]}"
    else:
        return f"{fy_year - 1}-{str(fy_year)[2:]}"


def process_corporate_actions(ca_records: list[dict] | None, board_meetings: list[dict] | None = None, fo_symbols: set[str] | None = None) -> dict:
    from app.database import get_or_create_company, create_event, find_existing_event, update_event_fields, market_date_ist, save_fo_symbols

    if not ca_records:
        return {"ca_fetched": 0, "events_created": 0, "events_updated": 0, "rows": 0}

    today = _today_ist()
    created = 0
    updated = 0
    seen_keys: set[str] = set()
    fo_set = fo_symbols or set()

    if fo_set:
        save_fo_symbols(fo_set)

    for rec in ca_records:
        if not isinstance(rec, dict):
            continue
        sym = str(rec.get("symbol", "")).strip().upper()
        subject = str(rec.get("subject", "")).strip()
        if not sym:
            continue
        is_dividend = bool(re.search(r"dividend", subject, re.IGNORECASE))
        if not is_dividend:
            continue
        ex_date_raw = str(rec.get("exDate", "")).strip()
        ex_date = _parse_date(ex_date_raw)
        ex_str = _iso(ex_date)
        if ex_date and ex_date < today:
            continue
        key = f"{sym}|{ex_str}|{subject}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        amount = _extract_amount(subject)
        face_value = rec.get("faceVal") or _extract_face_value(subject)
        if face_value is not None:
            try:
                face_value = float(face_value)
            except (ValueError, TypeError):
                face_value = None
        dividend_type = _detect_dividend_type(subject)
        company_name = str(rec.get("comp", "")).strip() or sym
        company_id = get_or_create_company(sym, company_name)
        ann_date = _parse_broadcast_date(rec) or _get_board_meeting_date(sym, ex_date, board_meetings)
        record_date = _parse_record_date(rec)
        fy = _determine_financial_year(ex_date)
        fo_eligible = 1 if sym in fo_set else 0
        existing = find_existing_event(company_id, fy, dividend_type, ex_str)
        if existing:
            event_id = existing["id"]
            updates = {}
            if amount is not None and existing.get("dividend_amount") != amount:
                updates["dividend_amount"] = amount
            if face_value is not None and existing.get("face_value") != face_value:
                updates["face_value"] = face_value
            if dividend_type and not existing.get("event_type"):
                updates["event_type"] = dividend_type
            if ex_str and not existing.get("ex_date"):
                updates["ex_date"] = ex_str
            if record_date and not existing.get("record_date"):
                updates["record_date"] = record_date
            if ann_date and not existing.get("announcement_date"):
                updates["announcement_date"] = ann_date
            if updates:
                update_event_fields(event_id, updates, None)
                updated += 1
        else:
            event_data = {
                "company_id": company_id,
                "event_type": dividend_type or "Dividend",
                "status": "Active",
                "announcement_date": ann_date,
                "dividend_amount": amount,
                "dividend_percentage": None,
                "face_value": face_value,
                "record_date": record_date,
                "ex_date": ex_str or None,
                "agm_date": None,
                "payment_date": None,
                "financial_year": fy,
                "source": "corporate_actions",
                "fo_eligible": fo_eligible,
            }
            event_id = create_event(event_data)
            created += 1
    return {
        "ca_fetched": len(ca_records),
        "events_created": created,
        "events_updated": updated,
        "rows": created + updated,
    }


_BLOCK_PHRASES = [
    "iepf", "iepf authority", "iepf account",
    "investor education and protection fund", "investor education & protection fund",
    "investor education and protection fund authority",
    "unclaimed dividend", "unclaimed dividends", "unclaimed dividend(s)",
    "unclaimed dividend and shares", "unclaimed dividend and equity shares",
    "transfer of unclaimed dividend", "transfer of unclaimed dividends",
    "transfer of unclaimed dividend and shares", "transfer of unclaimed dividend and equity shares",
    "transfer of shares to iepf", "transfer of equity shares to iepf", "transfer to iepf",
    "transferring unclaimed dividend", "transferring unclaimed dividends",
    "claim unclaimed dividend", "claim unclaimed dividends",
    "claim the unclaimed dividend", "claim the unclaimed dividends",
    "seven consecutive years", "7 consecutive years",
    "unclaimed for seven years", "unclaimed for 7 years", "remained unclaimed",
    "underlying shares to iepf", "underlying equity shares to iepf", "corresponding shares to iepf",
    "due to be transferred to iepf",
    "tax deduction at source", "deduction of tax at source",
    "deduction of tax", "tax deduction",
    "tds", "tds on dividend", "tds on final dividend",
    "withholding tax", "withholding tax on dividend", "tax withholding", "tax on dividend",
    "deduction of tax on dividend", "tax deduction on dividend",
    "tax deduction at source on dividend", "deduction of tax at source on dividend",
    "income tax on dividend", "income-tax", "income tax act", "income-tax act",
    "taxable in the hands of shareholders", "taxable in the hands", "prescribed tax rates", "prescribed rates",
    "tax certificate", "certificate of tax deduction",
    "documents required for deduction of tax", "documents required for tds",
    "shareholder tax communication", "shareholders tax communication",
    "communication regarding tds", "communication to shareholders regarding tds",
    "communication sent to shareholders regarding tds",
    "communication regarding tax deduction", "communication to shareholders regarding tax deduction",
    "intimation of tax deduction", "intimation on tax deduction",
    "intimation of tds", "intimation on tds",
    "process on withholding tax", "process of withholding tax", "process on deduction of tax",
    "tax rates applicable to dividend", "tax treatment of dividend",
    "dividend warrant", "dividend warrants", "dividend cheque", "dividend cheques",
    "payment through dividend warrants", "payment through warrants",
    "payment through cheques", "payable-at-par warrants", "warrants or cheques",
    "dividend payment through warrants", "dividend payment through cheques",
    "discontinuation of dividend warrants", "discontinuation of dividend cheques",
]

_GENUINE_DIVIDEND_SIGNALS = [
    "declared", "recommended", "proposed", "declaration of", "recommendation of",
    "interim dividend", "final dividend", "special dividend",
    "dividend of rs", "dividend of re", "dividend of inr",
    "dividend amount", "dividend rate",
    "record date", "ex-date", "ex date", "book closure",
    "payment date", "revised date", "corrigendum",
    "change in dividend", "update in dividend", "revised dividend",
    "cancellation of dividend", "withdrawal of dividend",
    "not recommend", "not declare", "decline to declare",
]

_WEAK_DIVIDEND_SIGNALS = [
    "dividend",  # weak signal: keeps non-blocked announcements
]


def _contains_any(text: str, phrases: list[str]) -> bool:
    lowered = text.lower()
    return any(p in lowered for p in phrases)


def _is_genuine_dividend_announcement(a: dict) -> bool:
    symbol = (a.get("symbol") or "").strip().upper()
    headline = (a.get("desc") or "").strip()
    attachment = (a.get("attchmntText") or "").strip()
    combined = f"{headline} {attachment}"

    # If the company has an active dividend event, be lenient: accept if it mentions "dividend"
    from app.database import get_connection
    has_active_event = False
    conn = get_connection()
    try:
        row = conn.execute(
            """SELECT 1 FROM dividend_events de
               JOIN companies c ON de.company_id = c.id
               WHERE c.symbol = ? AND de.status = 'Active' LIMIT 1""",
            (symbol,)
        ).fetchone()
        if row:
            has_active_event = True
    except Exception:
        pass
    finally:
        conn.close()

    if has_active_event and "dividend" in combined.lower():
        return True

    has_blocked = _contains_any(combined, _BLOCK_PHRASES)
    has_strong_genuine = _contains_any(combined, _GENUINE_DIVIDEND_SIGNALS)
    has_weak_genuine = _contains_any(combined, _WEAK_DIVIDEND_SIGNALS)

    if has_blocked:
        # Blocked topic present: only keep if strong genuine dividend signal
        return has_strong_genuine

    # No blocked topic: keep if any dividend signal present
    return has_strong_genuine or has_weak_genuine


def _is_dividend_announcement(a: dict) -> bool:
    return _is_genuine_dividend_announcement(a)


def process_announcements(announcements: list[dict] | None) -> dict:
    from app.database import get_or_create_company, get_announcement, insert_announcement, get_all_announcement_ids

    if not announcements:
        return {"announcements_fetched": 0, "announcements_created": 0, "events_created": 0, "events_updated": 0}

    # Filter to dividend-related only
    dividend_anns = [a for a in announcements if _is_dividend_announcement(a)]
    print(f"[processor] Filtered {len(dividend_anns)} dividend announcements from {len(announcements)} total")

    # Bulk load existing IDs to avoid N+1 queries
    existing_ids = get_all_announcement_ids()
    created = 0

    for a in dividend_anns:
        seq_id = str(a.get("seq_id") or a.get("seqId") or "").strip()
        symbol = (a.get("symbol") or "").strip().upper()
        headline = a.get("desc") or ""
        attachment_file = a.get("attchmntFile") or ""
        attachment_text = a.get("attchmntText") or ""
        timestamp = a.get("an_dt") or a.get("sort_date") or a.get("news_dt") or ""

        if not symbol or not seq_id:
            continue
        if seq_id in existing_ids:
            continue

        company_name = a.get("sm_name") or a.get("companyName") or symbol
        company_id = get_or_create_company(symbol, company_name)

        insert_announcement({
            "id": seq_id,
            "event_id": None,
            "company_id": company_id,
            "exchange": a.get("exchange", "NSE"),
            "timestamp": timestamp,
            "headline": headline,
            "pdf_url": attachment_file,
            "raw_text": attachment_text,
            "extracted_fields": "{}",
            "parsing_confidence": 0.0,
            "doc_type": "announcement",
            "is_new_event": 0,
        })
        existing_ids.add(seq_id)
        created += 1

    return {
        "announcements_fetched": len(announcements) if announcements else 0,
        "announcements_created": created,
        "events_created": 0,
        "events_updated": 0,
    }
