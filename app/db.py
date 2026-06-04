"""
app/db.py
=========
SQLite database setup, connection helper, and schema initialisation.

Single source of truth for all DB access.
Uses WAL mode for concurrent readers + one writer (pipeline ingestion
and API reads at the same time).
"""

import sqlite3
import os
from pathlib import Path
from contextlib import contextmanager

DB_PATH = Path(os.getenv("DB_PATH", "data/store_intelligence.db"))


def get_conn() -> sqlite3.Connection:
    """Return a new connection with row_factory set to sqlite3.Row."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db():
    """Context manager: yields a connection and commits / rolls back."""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    """Create all tables and indexes if they do not exist."""
    with db() as conn:
        conn.executescript("""
            -- ── Main events table ──────────────────────────────────
            CREATE TABLE IF NOT EXISTS events (
                event_id    TEXT PRIMARY KEY,
                store_id    TEXT NOT NULL,
                camera_id   TEXT NOT NULL,
                visitor_id  TEXT NOT NULL,
                event_type  TEXT NOT NULL,
                timestamp   TEXT NOT NULL,
                zone_id     TEXT,
                dwell_ms    INTEGER DEFAULT 0,
                is_staff    INTEGER DEFAULT 0,
                confidence  REAL    DEFAULT 0.0,
                queue_depth INTEGER,
                sku_zone    TEXT,
                session_seq INTEGER DEFAULT 0,
                ingested_at TEXT    NOT NULL
            );

            -- Fast per-store time-range scans (used by every metric query)
            CREATE INDEX IF NOT EXISTS idx_ev_store_ts
                ON events(store_id, timestamp);

            -- Fast event-type filter per store
            CREATE INDEX IF NOT EXISTS idx_ev_store_type_ts
                ON events(store_id, event_type, timestamp);

            -- Fast visitor lookup (funnel, re-entry dedup)
            CREATE INDEX IF NOT EXISTS idx_ev_visitor
                ON events(visitor_id, store_id);

            -- Fast zone filter (heatmap, dead-zone anomaly)
            CREATE INDEX IF NOT EXISTS idx_ev_store_zone_ts
                ON events(store_id, zone_id, timestamp);

            -- ── POS transactions ───────────────────────────────────
            CREATE TABLE IF NOT EXISTS pos_transactions (
                transaction_id TEXT PRIMARY KEY,
                store_id       TEXT NOT NULL,
                timestamp      TEXT NOT NULL,
                basket_value   REAL DEFAULT 0.0
            );

            CREATE INDEX IF NOT EXISTS idx_pos_store_ts
                ON pos_transactions(store_id, timestamp);
        """)
    print("[DB] Schema initialised →", DB_PATH)