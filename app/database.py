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
                announcement_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                FOREIGN KEY (event_id) REFERENCES dividend_events(id) ON DELETE CASCADE,
                FOREIGN KEY (announcement_id) REFERENCES announcements(id) ON DELETE CASCADE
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

            CREATE INDEX IF NOT EXISTS idx_dividend_events_company ON dividend_events(company_id);
            CREATE INDEX IF NOT EXISTS idx_dividend_events_ex_date ON dividend_events(ex_date);
            CREATE INDEX IF NOT EXISTS idx_dividend_events_fy ON dividend_events(financial_year);
            CREATE INDEX IF NOT EXISTS idx_announcements_event ON announcements(event_id);
            CREATE INDEX IF NOT EXISTS idx_announcements_company ON announcements(company_id);
        """)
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
                financial_year, source, current_version, created_at, updated_at, first_seen)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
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


def update_event_fields(event_id: int, updates: dict, announcement_id: str) -> None:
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
            conn.execute(f"UPDATE dividend_events SET {set_clause}, updated_at = ? WHERE id = ?",
                         params[:-1] + [datetime.now().isoformat(), event_id])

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


def get_announcement(announcement_id: str) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM announcements WHERE id = ?", (announcement_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_active_events(company_id: int | None = None) -> list[dict]:
    conn = get_connection()
    try:
        today = market_date_ist()
        query = """
            SELECT de.*, c.symbol, c.name as company_name
            FROM dividend_events de
            JOIN companies c ON de.company_id = c.id
            WHERE de.status = 'Active' AND (de.ex_date IS NULL OR de.ex_date = '' OR de.ex_date >= ?)
        """
        params = [today]
        if company_id is not None:
            query += " AND de.company_id = ?"
            params.append(company_id)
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
        today = market_date_ist()
        new_today = conn.execute(
            "SELECT COUNT(*) FROM dividend_events WHERE first_seen = ?",
            (today,),
        ).fetchone()[0]
        return {
            "total": total,
            "active": active,
            "with_ex": with_ex,
            "new_today": new_today,
        }
    finally:
        conn.close()


def get_last_updated() -> str:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT updated_at FROM dividend_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["updated_at"] if row else ""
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
