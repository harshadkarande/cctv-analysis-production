"""
app/health.py
=============
GET /health

Returns service status + per-store feed health.

  • last_event_at   — timestamp of the most recently ingested event per store
  • lag_seconds     — seconds since last event
  • status          — OK | STALE_FEED (> 10 min) | NO_DATA (never received)

Overall service status:
  • OK       — all stores have fresh feeds
  • DEGRADED — at least one store is STALE_FEED or NO_DATA
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import List

from app.db     import db
from app.models import HealthResponse, StoreHealth

STALE_THRESHOLD_SECONDS = 600   # 10 minutes


def get_health() -> HealthResponse:
    now = datetime.now(timezone.utc)

    with db() as conn:
        # Total event count across everything
        total = conn.execute(
            "SELECT COUNT(*) AS cnt FROM events"
        ).fetchone()["cnt"] or 0

        # Latest event per store
        store_rows = conn.execute(
            """
            SELECT   store_id,
                     MAX(timestamp) AS last_event_at
            FROM     events
            GROUP BY store_id
            ORDER BY store_id
            """
        ).fetchall()

    stores: List[StoreHealth] = []
    overall_ok = True

    for row in store_rows:
        last_ts  = row["last_event_at"]
        store_id = row["store_id"]

        if last_ts is None:
            status      = "NO_DATA"
            lag_seconds = None
            overall_ok  = False
        else:
            try:
                last_dt = datetime.fromisoformat(
                    last_ts.replace("Z", "+00:00")
                )
            except ValueError:
                last_dt = datetime.fromisoformat(last_ts)
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)

            lag_seconds = (now - last_dt).total_seconds()

            if lag_seconds > STALE_THRESHOLD_SECONDS:
                status     = "STALE_FEED"
                overall_ok = False
            else:
                status = "OK"

        stores.append(StoreHealth(
            store_id      = store_id,
            last_event_at = last_ts,
            lag_seconds   = round(lag_seconds, 1) if lag_seconds is not None else None,
            status        = status,
        ))

    return HealthResponse(
        status       = "OK" if overall_ok else "DEGRADED",
        checked_at   = now.isoformat(),
        total_events = total,
        stores       = stores,
    )