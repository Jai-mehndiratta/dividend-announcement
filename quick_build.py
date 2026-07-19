"""One-time database builder — processes all dividend announcements."""
import sys
import time
import os

sys.path.insert(0, ".")
from dotenv import load_dotenv

load_dotenv()

from app.database import init_db
from app.fetcher import fetch_all
from app.processor import process_corporate_actions, process_announcements


def main():
    init_db()
    fetch_cycles = int(os.getenv("FETCH_CYCLES", "1"))
    print(f"Fetching from NSE... (cycles={fetch_cycles})")
    start = time.time()
    data = fetch_all(fetch_cycles=fetch_cycles)
    ca_stats = process_corporate_actions(data.get("ca"), data.get("board_meetings"), data.get("fo_symbols"))
    ann_stats = process_announcements(data.get("announcements"))
    from app.database import auto_complete_events, insert_run_log, market_date_ist
    completed = auto_complete_events(market_date_ist())
    stats = {
        "ca_fetched": ca_stats.get("ca_fetched", 0),
        "events_created": ca_stats.get("events_created", 0),
        "events_updated": ca_stats.get("events_updated", 0),
        "announcements_fetched": ann_stats.get("announcements_fetched", 0),
        "announcements_created": ann_stats.get("announcements_created", 0),
        "errors": 0,
        "execution_time_s": round(time.time() - start, 1),
    }
    insert_run_log(stats)
    print(f"Done. CA events created: {stats['events_created']}, updated: {stats['events_updated']}.")
    print(f"Announcements created: {stats['announcements_created']}")
    print(f"Time: {stats['execution_time_s']}s")


if __name__ == "__main__":
    main()
