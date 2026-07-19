"""SQLite database layer — schema, CRUD, and queries."""

import os
import sqlite3
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


DB_PATH = os.getenv("DATABASE_PATH", "dividends.db")


def get_db_path() -> str:
    path = os.getenv("DATABASE_PATH", DB_PATH)
    parent = Path(path).parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        path = str(Path("dividends.db").resolve())
    return path


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    conn = get_connection()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS dividend_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL,
                event_type TEXT DEFAULT NULL,
                status TEXT NOT NULL DEFAULT 'Active',
                announcement_date TEXT DEFAULT '',
                dividend_amount REAL DEFAULT NULL,
                dividend_percentage REAL DEFAULT NULL,
                face_value REAL DEFAULT NULL,
                record_date TEXT DEFAULT NULL,
                ex_date TEXT DEFAULT NULL,
                agm_date TEXT DEFAULT NULL,
                payment_date TEXT DEFAULT NULL,
                financial_year TEXT DEFAULT NULL,
                source TEXT DEFAULT 'corporate_actions',
                current_version INTEGER DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                first_seen TEXT DEFAULT '',
                fo_eligible INTEGER DEFAULT NULL,
                FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS announcements (
                id TEXT PRIMARY KEY,
                event_id INTEGER DEFAULT NULL,
                company_id INTEGER NOT NULL,
                exchange TEXT NOT NULL DEFAULT 'NSE',
                timestamp TEXT NOT NULL,
                headline TEXT NOT NULL,
                pdf_url TEXT DEFAULT '',
                raw_text TEXT DEFAULT '',
                extracted_fields TEXT DEFAULT '{}',
                parsing_confidence REAL DEFAULT 0.0,
                doc_type TEXT DEFAULT '',
                is_new_event INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (event_id) REFERENCES dividend_events(id) ON DELETE SET NULL,
                FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS field_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                field_name TEXT NOT NULL,
                previous_value TEXT DEFAULT NULL,
                new_value TEXT DEFAULT NULL,
                announcement_id TEXT DEFAULT NULL,
                timestamp TEXT NOT NULL,
                FOREIGN KEY (event_id) REFERENCES dividend_events(id) ON DELETE CASCADE,
                FOREIGN KEY (announcement_id) REFERENCES announcements(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS run_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_time TEXT NOT NULL,
                ca_fetched INTEGER DEFAULT 0,
                announcements_fetched INTEGER DEFAULT 0,
                events_created INTEGER DEFAULT 0,
                events_updated INTEGER DEFAULT 0,
                rows_written INTEGER DEFAULT 0,
                errors INTEGER DEFAULT 0,
                execution_time_s REAL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                date TEXT NOT NULL,
                close_price REAL NOT NULL,
                UNIQUE(symbol, date)
            );

            CREATE TABLE IF NOT EXISTS fo_symbols (
                symbol TEXT PRIMARY KEY
            );
        """)
        try:
            conn.execute("ALTER TABLE dividend_events ADD COLUMN fo_eligible INTEGER DEFAULT NULL")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE dividend_events ADD COLUMN current_market_price REAL DEFAULT NULL")
        except Exception:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_dividend_events_fo ON dividend_events(fo_eligible)")
        except Exception:
            pass
        conn.commit()
    finally:
        conn.close()


def market_date_ist() -> str:
    now_utc = datetime.now(timezone.utc)
    ist = now_utc.replace(tzinfo=None) + timedelta(hours=5, minutes=30)
    if ist.hour < 20 or (ist.hour == 20 and ist.minute < 30):
        ist -= timedelta(days=1)
    return ist.strftime("%Y-%m-%d")


def get_or_create_company(symbol: str, name: str) -> int:
    conn = get_connection()
    try:
        row = conn.execute("SELECT id FROM companies WHERE symbol = ?", (symbol.upper(),)).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO companies (symbol, name) VALUES (?, ?)",
            (symbol.upper(), name)
        )
        conn.commit()
        if cur.lastrowid:
            return cur.lastrowid
        row = conn.execute("SELECT id FROM companies WHERE symbol = ?", (symbol.upper(),)).fetchone()
        if row:
            return row["id"]
        raise RuntimeError(f"Failed to create company row for symbol {symbol}")
    except sqlite3.IntegrityError:
        conn.rollback()
        row = conn.execute("SELECT id FROM companies WHERE symbol = ?", (symbol.upper(),)).fetchone()
        if row:
            return row["id"]
        raise RuntimeError(f"Failed to resolve company row for symbol {symbol}")
    finally:
        conn.close()


def create_event(event: dict) -> int:
    conn = get_connection()
    try:
        cur = conn.execute(
            """INSERT INTO dividend_events
               (company_id, event_type, status, announcement_date,
                dividend_amount, dividend_percentage, face_value,
                record_date, ex_date, agm_date, payment_date,
                financial_year, source, current_version, created_at, updated_at, first_seen, fo_eligible)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
            (
                event["company_id"],
                event.get("event_type", "Dividend"),
                event.get("status", "Active"),
                event.get("announcement_date", ""),
                event.get("dividend_amount"),
                event.get("dividend_percentage"),
                event.get("face_value"),
                event.get("record_date"),
                event.get("ex_date"),
                event.get("agm_date"),
                event.get("payment_date"),
                event.get("financial_year"),
                event.get("source", "corporate_actions"),
                datetime.now().isoformat(),
                datetime.now().isoformat(),
                market_date_ist(),
                event.get("fo_eligible"),
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def find_existing_event(company_id: int, financial_year: str | None, event_type: str | None, ex_date: str | None) -> dict | None:
    conn = get_connection()
    try:
        query = """
            SELECT * FROM dividend_events
            WHERE company_id = ? AND status = 'Active'
        """
        params = [company_id]
        if financial_year:
            query += " AND financial_year = ?"
            params.append(financial_year)
        if event_type:
            query += " AND event_type = ?"
            params.append(event_type)
        if ex_date:
            query += " AND ex_date = ?"
            params.append(ex_date)
        query += " LIMIT 1"
        row = conn.execute(query, params).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_event_fields(event_id: int, updates: dict, announcement_id: str | None = None) -> None:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM dividend_events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            return
        current = dict(row)
        changed_fields = {}
        for field, new_val in updates.items():
            if field in current:
                old_str = str(current[field]) if current[field] is not None else ""
                new_str = str(new_val) if new_val is not None else ""
                if old_str != new_str:
                    changed_fields[field] = (current[field], new_val)
        if changed_fields:
            set_clause = ", ".join([f"{f} = ?" for f in updates.keys()])
            params = list(updates.values()) + [event_id]
            conn.execute(
                f"UPDATE dividend_events SET {set_clause}, updated_at = ? WHERE id = ?",
                params[:-1] + [datetime.now().isoformat(), event_id]
            )
            now_str = datetime.now().isoformat()
            for field, (old_val, new_val) in changed_fields.items():
                conn.execute(
                    """INSERT INTO field_history
                       (event_id, field_name, previous_value, new_value, announcement_id, timestamp)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (event_id, field, str(old_val) if old_val is not None else None,
                     str(new_val) if new_val is not None else None, announcement_id, now_str),
                )
            conn.commit()
    finally:
        conn.close()


def insert_announcement(a: dict) -> None:
    conn = get_connection()
    try:
        conn.execute(
            """INSERT OR IGNORE INTO announcements
               (id, event_id, company_id, exchange, timestamp, headline, pdf_url,
                raw_text, extracted_fields, parsing_confidence, doc_type,
                is_new_event, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                a["id"],
                a.get("event_id"),
                a["company_id"],
                a.get("exchange", "NSE"),
                a["timestamp"],
                a["headline"],
                a.get("pdf_url", ""),
                a.get("raw_text", ""),
                a.get("extracted_fields", "{}"),
                a.get("parsing_confidence", 0.0),
                a.get("doc_type", ""),
                a.get("is_new_event", 0),
                datetime.now().isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_all_announcement_ids() -> set[str]:
    conn = get_connection()
    try:
        rows = conn.execute("SELECT id FROM announcements").fetchall()
        return {r["id"] for r in rows}
    finally:
        conn.close()


def get_announcement(announcement_id: str) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM announcements WHERE id = ?", (announcement_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_latest_announcement_by_company_ids(company_ids: list[int]) -> dict[int, dict]:
    if not company_ids:
        return {}
    conn = get_connection()
    try:
        placeholders = ",".join("?" for _ in company_ids)
        rows = conn.execute(
            f"""SELECT company_id, pdf_url, raw_text, timestamp
                FROM announcements
                WHERE company_id IN ({placeholders})
                AND (pdf_url != '' OR raw_text != '')
                ORDER BY timestamp DESC""",
            company_ids,
        ).fetchall()
        result = {}
        for r in rows:
            cid = r["company_id"]
            if cid not in result:
                result[cid] = {"pdf_url": r["pdf_url"], "raw_text": r["raw_text"], "timestamp": r["timestamp"]}
        return result
    finally:
        conn.close()


def get_attachments_for_events(event_ids: list[int]) -> dict[int, dict]:
    if not event_ids:
        return {}
    conn = get_connection()
    try:
        placeholders = ",".join("?" for _ in event_ids)
        rows = conn.execute(
            f"""SELECT event_id, pdf_url, raw_text
                FROM announcements
                WHERE event_id IN ({placeholders})
                AND pdf_url != ''
                ORDER BY created_at DESC""",
            event_ids,
        ).fetchall()
        result = {}
        for r in rows:
            eid = r["event_id"]
            if eid not in result:
                result[eid] = {"pdf_url": r["pdf_url"], "raw_text": r["raw_text"]}
        return result
    finally:
        conn.close()


def get_announcement_only_companies(days_back: int = 14) -> list[dict]:
    """Get companies with recent dividend announcements but no dividend_events row.

    These are companies where NSE announced a dividend but the CA API
    hasn't caught up yet. They show up as placeholder rows with
    announcement date + attachment, but no amount/ex-date/yield.
    """
    from app.processor import _parse_date, _today_ist

    conn = get_connection()
    try:
        cutoff = _today_ist() - timedelta(days=days_back)
        rows = conn.execute(
            """
            SELECT a.company_id, c.symbol, c.name as company_name,
                   a.timestamp as announcement_date,
                   a.pdf_url as attachment_file,
                   a.raw_text as attachment_text,
                   a.created_at
            FROM announcements a
            JOIN companies c ON a.company_id = c.id
            LEFT JOIN dividend_events de ON de.company_id = a.company_id
                AND de.status = 'Active'
                AND (de.dividend_amount IS NOT NULL OR de.ex_date IS NOT NULL AND de.ex_date != '')
            WHERE de.id IS NULL
            ORDER BY a.timestamp DESC
            """
        ).fetchall()
        result = []
        seen_companies = set()
        for r in rows:
            cid = r["company_id"]
            if cid in seen_companies:
                continue
            seen_companies.add(cid)
            # Parse timestamp and filter by cutoff
            ts = _parse_date(str(r["announcement_date"]).split(" ")[0])
            if ts and ts >= cutoff:
                result.append(dict(r))
        return result
    finally:
        conn.close()


def get_active_events(company_id: int | None = None, fo_only: bool = False, include_incomplete: bool = True) -> list[dict]:
    conn = get_connection()
    try:
        today = market_date_ist()
        query = """
            SELECT de.*, c.symbol, c.name as company_name
            FROM dividend_events de
            JOIN companies c ON de.company_id = c.id
            WHERE de.status = 'Active'
        """
        params = []

        if include_incomplete:
            # Show events that are still "upcoming":
            # - ex_date in future, OR
            # - ex_date not set but record_date in future, OR
            # - neither set but dividend_amount exists (Gemini may not have extracted dates yet)
            query += """ AND (
                (de.ex_date IS NOT NULL AND de.ex_date != '' AND de.ex_date >= ?)
                OR (de.ex_date IS NULL OR de.ex_date = '') AND (de.record_date IS NULL OR de.record_date = '' OR de.record_date >= ?)
                OR (de.ex_date IS NULL OR de.ex_date = '') AND (de.record_date IS NULL OR de.record_date = '') AND de.dividend_amount IS NOT NULL
            ) """
            params.extend([today, today])
        else:
            # Only show events with confirmed future ex_date
            query += " AND de.ex_date IS NOT NULL AND de.ex_date != '' AND de.ex_date >= ?"
            params.append(today)

        if company_id is not None:
            query += " AND de.company_id = ?"
            params.append(company_id)
        if fo_only:
            query += " AND de.fo_eligible = 1"
        query += " ORDER BY de.ex_date ASC"
        return [dict(r) for r in conn.execute(query, params).fetchall()]
    finally:
        conn.close()


def get_all_events_for_company(company_id: int) -> list[dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM dividend_events WHERE company_id = ? ORDER BY created_at DESC",
            (company_id,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def auto_complete_events(today: str) -> int:
    conn = get_connection()
    try:
        cur = conn.execute(
            "UPDATE dividend_events SET status = 'Completed' "
            "WHERE status = 'Active' AND ex_date IS NOT NULL AND ex_date != '' AND ex_date < ?",
            (today,),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def get_event_count() -> int:
    conn = get_connection()
    try:
        return conn.execute("SELECT COUNT(*) FROM dividend_events").fetchone()[0]
    finally:
        conn.close()


def get_dashboard_stats() -> dict:
    conn = get_connection()
    try:
        total = conn.execute("SELECT COUNT(*) FROM dividend_events").fetchone()[0]
        active = conn.execute("SELECT COUNT(*) FROM dividend_events WHERE status = 'Active'").fetchone()[0]
        with_ex = conn.execute(
            "SELECT COUNT(*) FROM dividend_events WHERE ex_date IS NOT NULL AND ex_date != ''"
        ).fetchone()[0]
        fo_count = conn.execute(
            "SELECT COUNT(*) FROM dividend_events WHERE fo_eligible = 1"
        ).fetchone()[0]
        today = market_date_ist()
        new_today = conn.execute(
            "SELECT COUNT(*) FROM dividend_events WHERE first_seen = ?",
            (today,),
        ).fetchone()[0]
        return {
            "total": total,
            "active": active,
            "with_ex": with_ex,
            "fo_count": fo_count,
            "new_today": new_today,
        }
    finally:
        conn.close()


def get_last_updated() -> str:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT run_time FROM run_logs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row and row["run_time"]:
            try:
                dt = datetime.fromisoformat(row["run_time"])
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ist_offset = timezone(timedelta(hours=5, minutes=30))
                dt_ist = dt.astimezone(ist_offset)
                return dt_ist.strftime("%d-%b-%Y %I:%M %p")
            except Exception:
                return row["run_time"]
                
        row = conn.execute(
            "SELECT updated_at FROM dividend_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row or not row["updated_at"]:
            return ""
        try:
            dt = datetime.fromisoformat(row["updated_at"])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ist_offset = timezone(timedelta(hours=5, minutes=30))
            dt_ist = dt.astimezone(ist_offset)
            return dt_ist.strftime("%d-%b-%Y %I:%M %p")
        except Exception:
            return row["updated_at"]
    finally:
        conn.close()


def insert_run_log(log: dict) -> int:
    conn = get_connection()
    try:
        cur = conn.execute(
            """INSERT INTO run_logs
               (run_time, ca_fetched, announcements_fetched, events_created,
                events_updated, rows_written, errors, execution_time_s)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                log.get("run_time", datetime.now().isoformat()),
                log.get("ca_fetched", 0),
                log.get("announcements_fetched", 0),
                log.get("events_created", 0),
                log.get("events_updated", 0),
                log.get("rows_written", 0),
                log.get("errors", 0),
                log.get("execution_time_s", 0),
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def upsert_price_history(rows: list[dict]) -> int:
    conn = get_connection()
    count = 0
    try:
        for r in rows:
            conn.execute(
                """INSERT OR REPLACE INTO price_history (symbol, date, close_price)
                   VALUES (?,?,?)""",
                (r["symbol"], r["date"], r["close_price"]),
            )
            count += 1
        conn.commit()
    finally:
        conn.close()
    return count


def get_price_history(symbol: str, limit: int = 60) -> list[dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM price_history WHERE symbol = ? ORDER BY date DESC LIMIT ?",
            (symbol, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_all_active_symbols() -> list[str]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """SELECT DISTINCT c.symbol
               FROM dividend_events de
               JOIN companies c ON de.company_id = c.id
               WHERE de.status = 'Active'
               AND c.symbol IS NOT NULL
               AND c.symbol != ''"""
        ).fetchall()
        symbols = [r["symbol"] for r in rows]

        # Add symbols for announcement-only companies
        from app.processor import _parse_date, _today_ist
        cutoff = _today_ist() - timedelta(days=14)
        ann_rows = conn.execute(
            """
            SELECT DISTINCT c.symbol, a.timestamp as announcement_date
            FROM announcements a
            JOIN companies c ON a.company_id = c.id
            LEFT JOIN dividend_events de ON de.company_id = a.company_id
                AND de.status = 'Active'
                AND (de.dividend_amount IS NOT NULL OR de.ex_date IS NOT NULL AND de.ex_date != '')
            WHERE de.id IS NULL
            """
        ).fetchall()
        for r in ann_rows:
            ts = _parse_date(str(r["announcement_date"]).split(" ")[0])
            if ts and ts >= cutoff:
                sym = r["symbol"]
                if sym and sym not in symbols:
                    symbols.append(sym)
        return symbols
    finally:
        conn.close()


def get_latest_prices(symbols: list[str]) -> dict[str, float]:
    if not symbols:
        return {}
    conn = get_connection()
    try:
        placeholders = ",".join("?" for _ in symbols)
        rows = conn.execute(
            f"""SELECT symbol, close_price FROM price_history
                WHERE symbol IN ({placeholders})
                AND date = (SELECT MAX(date) FROM price_history WHERE symbol = price_history.symbol)""",
            symbols,
        ).fetchall()
        return {r["symbol"]: r["close_price"] for r in rows}
    finally:
        conn.close()


def save_fo_symbols(symbols: set[str]) -> None:
    conn = get_connection()
    try:
        conn.execute("DELETE FROM fo_symbols")
        for sym in symbols:
            if sym:
                conn.execute("INSERT OR IGNORE INTO fo_symbols (symbol) VALUES (?)", (sym.upper(),))
        conn.commit()
    finally:
        conn.close()


def get_fo_symbols() -> set[str]:
    conn = get_connection()
    try:
        rows = conn.execute("SELECT symbol FROM fo_symbols").fetchall()
        return {r["symbol"] for r in rows}
    finally:
        conn.close()
