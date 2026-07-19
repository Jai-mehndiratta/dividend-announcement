"""Streamlit dashboard — NSE Dividend Tracker.

Displays upcoming dividends in a clean table with filters.
Auto-refreshes when new data is available.
"""

import os
import time
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

from app.database import (
    get_connection, init_db, get_active_events, get_dashboard_stats,
    get_last_updated, market_date_ist, auto_complete_events, insert_run_log,
)
from app.fetcher import fetch_all
from app.processor import process_corporate_actions, process_announcements


# ── Page config ──────────────────────────────────────────────────────────

st.set_page_config(
    page_title="NSE Dividend Tracker",
    page_icon="💹",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom CSS for cleaner look
st.markdown("""
<style>
    .stDataFrame { width: 100%; }
    .metric-card { background: #f8f9fa; padding: 12px; border-radius: 8px; }
    h1 { color: #1a1a2e; }
    .status-badge {
        display: inline-block; padding: 2px 8px; border-radius: 4px;
        font-size: 0.75rem; font-weight: 600; text-transform: uppercase;
    }
    .status-active { background: #d4edda; color: #155724; }
    .status-completed { background: #d1ecf1; color: #0c5460; }
    .status-updated { background: #fff3cd; color: #856404; }
</style>
""", unsafe_allow_html=True)


# ── Sidebar controls ──────────────────────────────────────────────────────

with st.sidebar:
    st.header("⚙️ Controls")
    if st.button("🔄 Fetch Latest Data", type="primary", use_container_width=True):
        with st.spinner("Fetching from NSE..."):
            _run_fetch()
        st.success("Done! Refreshing...")
        st.rerun()

    st.divider()
    st.markdown("**Auto-refresh**")
    auto_refresh = st.checkbox("Enable auto-refresh", value=False)
    refresh_interval = st.slider("Interval (minutes)", 5, 60, 15)

    st.divider()
    st.markdown("**Filters**")
    search = st.text_input("Search symbol / company")
    event_type_filter = st.multiselect(
        "Dividend Type",
        ["Interim", "Final", "Special", "Dividend"],
        default=["Interim", "Final", "Special", "Dividend"],
    )
    status_filter = st.multiselect(
        "Status",
        ["Active", "Completed"],
        default=["Active", "Completed"],
    )
    sort_by = st.selectbox(
        "Sort by",
        ["ex_date", "announcement_date", "dividend_amount", "company_name", "created_at"],
        index=0,
    )
    sort_order = st.radio("Order", ["ASC", "DESC"], horizontal=True, index=0)


# ── Data loading ──────────────────────────────────────────────────────────

@st.cache_data(ttl=60, show_spinner=False)
def load_events() -> pd.DataFrame:
    conn = get_connection()
    try:
        today = market_date_ist()
        where_clauses = []
        params = []

        where_clauses.append("(de.ex_date IS NULL OR de.ex_date = '' OR de.ex_date >= ?)")
        params.append(today)

        if event_type_filter:
            placeholders = ",".join("?" * len(event_type_filter))
            where_clauses.append(f"de.event_type IN ({placeholders})")
            params.extend(event_type_filter)

        if status_filter:
            placeholders = ",".join("?" * len(status_filter))
            where_clauses.append(f"de.status IN ({placeholders})")
            params.extend(status_filter)

        if search:
            where_clauses.append("(c.symbol LIKE ? OR c.name LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])

        where = "WHERE " + " AND ".join(where_clauses)
        order_dir = "DESC" if sort_order == "DESC" else "ASC"

        valid_sorts = {
            "ex_date": "de.ex_date", "announcement_date": "de.announcement_date",
            "dividend_amount": "de.dividend_amount", "company_name": "c.name",
            "created_at": "de.created_at",
        }
        db_sort = valid_sorts.get(sort_by, "de.ex_date")

        if sort_by == "ex_date":
            order_clause = (
                f"ORDER BY CASE WHEN de.ex_date IS NULL OR de.ex_date = '' THEN 1 ELSE 0 END, "
                f"de.ex_date {order_dir}"
            )
        else:
            order_clause = f"ORDER BY {db_sort} {order_dir}"

        query = f"""
            SELECT de.*, c.symbol, c.name as company_name,
                   (SELECT ph.close_price FROM price_history ph
                    WHERE ph.symbol = c.symbol ORDER BY ph.date DESC LIMIT 1) as stock_price
            FROM dividend_events de
            JOIN companies c ON de.company_id = c.id
            {where}
            {order_clause}
        """
        rows = conn.execute(query, params).fetchall()
        if not rows:
            return pd.DataFrame()

        event_ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in event_ids)

        anns = conn.execute(
            f"""SELECT * FROM (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY timestamp DESC) as rn
                FROM announcements WHERE event_id IN ({placeholders})
            ) WHERE rn <= 3 ORDER BY timestamp ASC""",
            event_ids,
        ).fetchall()

        timeline_map: dict[int, list] = {}
        for a in anns:
            eid = a["event_id"]
            if eid not in timeline_map:
                timeline_map[eid] = []
            timeline_map[eid].append(dict(a))

        result = []
        for r in rows:
            ev = dict(r)
            ev["timeline"] = timeline_map.get(ev["id"], [])
            result.append(ev)

        return pd.DataFrame(result)
    finally:
        conn.close()


def _run_fetch() -> dict:
    """Fetch and process data from NSE."""
    start = time.time()
    data = fetch_all()

    ca_stats = process_corporate_actions(data.get("ca"), data.get("board_meetings"))
    ann_stats = process_announcements(data.get("announcements"))

    completed = auto_complete_events(market_date_ist())

    stats = {
        **ca_stats,
        **ann_stats,
        "errors": 0,
        "execution_time_s": round(time.time() - start, 1),
    }
    insert_run_log(stats)
    return stats


# ── Auto-refresh logic ────────────────────────────────────────────────────

if auto_refresh:
    placeholder = st.empty()
    with placeholder.container():
        st.info(f"⏳ Auto-refresh enabled ({refresh_interval} min)")
    time.sleep(5)
    placeholder.empty()


# ── Main dashboard ────────────────────────────────────────────────────────

st.title("📊 NSE Dividend Tracker")

stats = get_dashboard_stats()
last_updated = get_last_updated()
market_date = market_date_ist()

col1, col2, col3, col4, col5 = st.columns(5)
with col1:
    st.metric("Total Events", stats["total"])
with col2:
    st.metric("Active", stats["active"])
with col3:
    st.metric("With Ex-Date", stats["with_ex"])
with col4:
    st.metric("New Today", stats["new_today"])
with col5:
    st.metric("Last Updated", last_updated[:16] if last_updated else "Never")

st.caption(f"Market date (IST): {market_date}")

df = load_events()

if df.empty:
    st.info("No dividend events found. Click 'Fetch Latest Data' to load from NSE.")
else:
    display_cols = ["symbol", "company_name", "event_type", "status",
                    "dividend_amount", "ex_date", "record_date", "payment_date",
                    "financial_year", "announcement_date"]

    rename_map = {
        "symbol": "Symbol",
        "company_name": "Company",
        "event_type": "Type",
        "status": "Status",
        "dividend_amount": "Amount (₹)",
        "ex_date": "Ex-Date",
        "record_date": "Record Date",
        "payment_date": "Payment Date",
        "financial_year": "FY",
        "announcement_date": "Announced",
    }

    display_df = df[display_cols].rename(columns=rename_map).copy()

    def _fmt_status(val: str) -> str:
        if val == "Active":
            return '<span class="status-badge status-active">Active</span>'
        if val == "Completed":
            return '<span class="status-badge status-completed">Completed</span>'
        return val

    display_df["Status"] = display_df["Status"].apply(_fmt_status)
    st.markdown(display_df.to_html(escape=False, index=False), unsafe_allow_html=True)

    # Detail view
    st.divider()
    st.subheader("🔍 Event Details")
    selected_symbol = st.selectbox("Select company to view details", ["-- Select --"] + sorted(df["symbol"].unique()))
    if selected_symbol and selected_symbol != "-- Select --":
        company_events = df[df["symbol"] == selected_symbol]
        for _, ev in company_events.iterrows():
            with st.expander(
                f"{ev['company_name']} — {ev['event_type'] or 'Dividend'} "
                f"| ₹{ev['dividend_amount'] or 'TBA'} | Ex: {ev['ex_date'] or 'TBA'}"
            ):
                col_a, col_b = st.columns(2)
                with col_a:
                    st.write(f"**Status:** {ev['status']}")
                    st.write(f"**Financial Year:** {ev['financial_year'] or '—'}")
                    st.write(f"**Dividend Amount:** ₹{ev['dividend_amount'] or 'TBA'}")
                    st.write(f"**Record Date:** {ev['record_date'] or '—'}")
                with col_b:
                    st.write(f"**Ex-Date:** {ev['ex_date'] or '—'}")
                    st.write(f"**Payment Date:** {ev['payment_date'] or '—'}")
                    st.write(f"**AGM Date:** {ev['agm_date'] or '—'}")
                    st.write(f"**Announced:** {ev['announcement_date'] or '—'}")

                if ev.get("timeline"):
                    st.write("**📰 Linked Announcements:**")
                    for ann in ev["timeline"]:
                        st.caption(f"- {ann.get('timestamp', '')} — {ann.get('headline', '')}")
