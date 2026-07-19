"""Regex-based announcement parser for dividend extraction.

Pure deterministic extraction — no AI, no PDF downloads.
Uses headline + description text only.
"""

import re
from datetime import datetime
from typing import Any


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _is_likely_year(val: float) -> bool:
    if 2020 <= val <= 2030:
        return True
    if val >= 2000 and val == int(val):
        return True
    return False


def clean_date_string(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", s)
    return s


def parse_date_str(s: str) -> str | None:
    cleaned = clean_date_string(s)

    m = re.match(r"^(\d{1,2})[-/\.](\d{1,2})[-/\.](\d{4})$", cleaned)
    if m:
        try:
            return f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
        except ValueError:
            pass

    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", cleaned)
    if m:
        try:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        except ValueError:
            pass

    m = re.match(r"^(\d{1,2})[\s\-,\.]*([a-z]{3,9})[\s\-,\.]*(\d{4})$", cleaned)
    if m:
        mo = _MONTHS.get(m.group(2))
        if mo:
            try:
                return f"{int(m.group(3)):04d}-{mo:02d}-{int(m.group(1)):02d}"
            except ValueError:
                pass

    m = re.match(r"^([a-z]{3,9})[\s\-,\.]*(\d{1,2})[\s\-,\.]+(\d{4})$", cleaned)
    if m:
        mo = _MONTHS.get(m.group(1))
        if mo:
            try:
                return f"{int(m.group(3)):04d}-{mo:02d}-{int(m.group(2)):02d}"
            except ValueError:
                pass

    return None


def extract_dates_near_keyword(text: str, keyword: str, window: int = 120) -> list[str]:
    matches = [m.start() for m in re.finditer(re.escape(keyword), text, re.IGNORECASE)]
    found = []

    date_patterns = [
        r"\b\d{1,2}(?:st|nd|rd|th)?[\s\-\/,]+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-\/,]+\d{4}\b",
        r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-\/,]+\d{1,2}(?:st|nd|rd|th)?[\s\-\/,]+\d{4}\b",
        r"\b\d{1,2}[\-\/\.]\d{1,2}[\-\/\.]\d{4}\b",
        r"\b\d{4}\-\d{1,2}\-\d{1,2}\b",
    ]
    combined = "|".join(date_patterns)

    for idx in matches:
        start = max(0, idx - window)
        end = min(len(text), idx + len(keyword) + window)
        snippet = text[start:end].lower()
        kw_pos = idx - start
        for match in re.finditer(combined, snippet):
            parsed = parse_date_str(match.group(0))
            if parsed and parsed not in found:
                found.append(parsed)

    return found


def extract_dividend_amount(text: str) -> float | None:
    patterns = [
        r"(?:\b(?:rs|re|inr)\b\.?|₹)\s*([0-9]+(?:\.[0-9]+)?)\s*(?:per|/-|\s|$|\))",
        r"dividend\s+(?:of|at)?\s*(?:\b(?:rs|re|inr)\b\.?|₹)?\s*([0-9]+(?:\.[0-9]+)?)",
    ]

    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            try:
                end = match.end()
                following = text[end:end + 20].lower()
                if any(k in following for k in ["%", "percent", "million", "lakh", "crore", "billion"]):
                    continue
                amt = float(match.group(1))
                if amt <= 0:
                    continue
                if _is_likely_year(amt):
                    continue
                if amt > 5000:
                    continue
                return round(amt, 2)
            except (ValueError, TypeError):
                continue
    return None


def extract_dividend_type(text: str) -> str | None:
    lower = text.lower()
    if "interim" in lower:
        return "Interim"
    if "special" in lower:
        return "Special"
    if "final" in lower:
        return "Final"
    return None


def extract_financial_year(text: str) -> str | None:
    m = re.search(r"\b(?:fy|financial\s+year)\s*(\d{4}(?:\-\d{2,4})?)\b", text, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r"\b(\d{4}\-(?:\d{2}|\d{4}))\b", text)
    if m:
        return m.group(1)
    return None


def _filter_stale_dates(dates: list[str], max_age_days: int = 180) -> list[str]:
    cutoff = datetime.now().strftime("%Y-%m-%d")
    return [d for d in dates if d >= cutoff]


def extract_fields_from_text(text: str) -> dict:
    amount = extract_dividend_amount(text)
    div_type = extract_dividend_type(text)
    fy = extract_financial_year(text)

    record_dates = _filter_stale_dates(extract_dates_near_keyword(text, "record date"))
    ex_dates = _filter_stale_dates(
        extract_dates_near_keyword(text, "ex-date") or extract_dates_near_keyword(text, "ex date")
    )
    agm_dates = extract_dates_near_keyword(text, "agm") or extract_dates_near_keyword(text, "annual general meeting")
    payment_dates = (
        extract_dates_near_keyword(text, "payment date")
        or extract_dates_near_keyword(text, "paid on")
        or extract_dates_near_keyword(text, "dispatched on")
        or extract_dates_near_keyword(text, "credited on")
    )

    record_date = record_dates[0] if record_dates else None
    ex_date = ex_dates[0] if ex_dates else None

    if record_date and ex_date and record_date < ex_date:
        record_date = None

    payment_date = None
    if payment_dates:
        for pd_str in payment_dates:
            if record_date and pd_str <= record_date:
                continue
            if ex_date and pd_str <= ex_date:
                continue
            payment_date = pd_str
            break

    return {
        "dividend_amount": amount,
        "dividend_type": div_type,
        "financial_year": fy,
        "record_date": record_date,
        "ex_date": ex_date,
        "agm_date": agm_dates[0] if agm_dates else None,
        "payment_date": payment_date,
    }


def is_dividend_announcement(headline: str, desc: str, pdf_text: str = "") -> bool:
    combined = f"{headline or ''} {desc or ''} {pdf_text or ''}".lower()
    if "dividend policy" in combined or "dividend distribution policy" in combined:
        return False
    keywords = ["dividend", "interim div", "final div", "special div", "div."]
    return any(k in combined for k in keywords)


def is_potential_dividend_announcement(headline: str, desc: str) -> bool:
    combined = f"{headline or ''} {desc or ''}".lower()

    if "dividend policy" in combined or "dividend distribution policy" in combined:
        return False

    is_definitely = any(k in combined for k in ["dividend", "interim div", "final div", "special div", "div."])
    squashed = re.sub(r'[\s_\-\/\.\(\)]+', '', combined)

    negative_squashed = [
        "bmintimation", "boardmeetingintimation", "meetingintimation", "priorintimation",
        "lossofshare", "duplicateshare", "sharecertificates", "newspaper", "advertisement",
        "publication", "pressrelease", "analystcall", "investorcall", "conferencecall",
        "earningscall", "concall", "transcript", "audiorecording", "presentation",
        "investorpresentation", "votingresults", "scrutinizer", "allotmentof",
        "appointment", "resignation", "tradingwindow", "shareholdingpattern", "creditrating",
        "corrigendum", "clarification", "postalballot", "litigation", "dispute",
        "pendencyof", "qip", "acquisition", "amalgamation", "merger", "schemeofarrangement",
        "openoffer", "buyback", "closureofbuyback", "changeinmanagement", "cessation",
        "spurtinvolume", "issueofsecurities", "optionstopurchasesecurities",
        "certificateundersebi", "takeoverregulations", "voluntarydelisting", "closureofoperations",
    ]

    negative_phrases = [
        "intimation of board meeting", "board meeting intimation", "board meeting schedule",
        "notice of board meeting", "board meeting notice", "bm intimation", "bm notice",
        "loss of share certificate", "duplicate share certificate", "loss of share",
        "newspaper publication", "newspaper advert", "newspaper notice", "newspaper clip",
        "analyst presentation", "investor presentation", "concall", "analyst call",
        "conference call", "earnings call", "transcript", "audio recording",
        "scrutinizer", "voting results", "disclosure of voting", "appointment", "resignation",
        "allotment of", "press release", "trading window", "shareholding pattern",
        "credit rating", "chairman speech", "chairman's speech", "corrigendum",
        "clarification", "postal ballot", "litigation", "dispute", "pendency of",
        "qualified institutional placement", "qip", "acquisition", "amalgamation",
        "merger", "scheme of arrangement", "open offer", "buyback", "closure of buy back",
        "change in management", "cessation", "spurt in volume", "issue of securities",
        "options to purchase", "certificate under sebi", "takeover regulations",
        "voluntary delisting", "closure of operations",
    ]

    has_negative = (
        any(ns in squashed for ns in negative_squashed)
        or any(np in combined for np in negative_phrases)
    )

    if has_negative and not is_definitely:
        return False

    if is_definitely:
        return True

    potential_keywords = [
        "record date", "book closure", "bookclosure", "annual report",
        "board meeting outcome", "outcome of board meeting", "outcome of the board",
        "annual general", "agm notice", "agm date", "agm venue",
        "closure of register", "closure of transfer",
    ]
    if any(k in combined for k in potential_keywords):
        return True

    if re.search(r"\b(?:dividend)\b", combined):
        return True

    return False
