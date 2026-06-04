"""
app/metrics.py
==============
GET /stores/{store_id}/metrics

Returns real-time store metrics for today (UTC):
  • unique_visitors     — ENTRY + REENTRY events, is_staff excluded
  • conversion_rate     — POS correlation if available, billing proxy otherwise
  • avg_dwell_per_zone  — from ZONE_EXIT dwell_ms, grouped by zone_id
  • queue_depth         — current live billing queue depth
  • abandonment_rate    — BILLING_QUEUE_ABANDON / BILLING_QUEUE_JOIN
"""

from __future__ import annotations
from datetime import datetime, timezone, timedelta
from typing import List

from app.db     import db
from app.models import MetricsResponse, ZoneDwell


def _today_window() -> tuple[str, str]:
    """Return (start_iso, end_iso) for today in UTC."""
    now   = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end   = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def get_metrics(store_id: str) -> MetricsResponse:
    ts_start, ts_end = _today_window()
    now_iso = datetime.now(timezone.utc).isoformat()

    with db() as conn:

        # ── 1. Unique visitors ─────────────────────────────────────
        row = conn.execute(
            """
            SELECT COUNT(DISTINCT visitor_id) AS cnt
            FROM   events
            WHERE  store_id   = ?
              AND event_type IN ('ENTRY', 'REENTRY')
              AND  is_staff   = 0
              AND  timestamp >= ?
              AND  timestamp <  ?
            """,
            (store_id, ts_start, ts_end),
        ).fetchone()
        unique_visitors = row["cnt"] if row else 0

        # ── 2. Avg dwell per zone ──────────────────────────────────
        zone_rows = conn.execute(
            """
            SELECT   zone_id,
                     AVG(dwell_ms)  AS avg_dwell,
                     COUNT(*)       AS visit_count
            FROM     events
            WHERE    store_id   = ?
              AND    event_type = 'ZONE_EXIT'
              AND    is_staff   = 0
              AND    zone_id    IS NOT NULL
              AND    timestamp >= ?
              AND    timestamp <  ?
            GROUP BY zone_id
            ORDER BY avg_dwell DESC
            """,
            (store_id, ts_start, ts_end),
        ).fetchall()
        avg_dwell_per_zone: List[ZoneDwell] = [
            ZoneDwell(
                zone_id      = r["zone_id"],
                avg_dwell_ms = round(r["avg_dwell"] or 0, 1),
                visit_count  = r["visit_count"],
            )
            for r in zone_rows
        ]

        # ── 3. Queue depth (live) ──────────────────────────────────
        joins = conn.execute(
            """
            SELECT COUNT(DISTINCT visitor_id) AS cnt
            FROM   events
            WHERE  store_id   = ?
              AND  event_type = 'BILLING_QUEUE_JOIN'
              AND  is_staff   = 0
              AND  timestamp >= ?
              AND  timestamp <  ?
            """,
            (store_id, ts_start, ts_end),
        ).fetchone()["cnt"] or 0

        leaves = conn.execute(
            """
            SELECT COUNT(DISTINCT visitor_id) AS cnt
            FROM   events
            WHERE  store_id   = ?
              AND  event_type IN ('BILLING_QUEUE_ABANDON')
              AND  is_staff   = 0
              AND  timestamp >= ?
              AND  timestamp <  ?
            """,
            (store_id, ts_start, ts_end),
        ).fetchone()["cnt"] or 0

        queue_depth = max(0, joins - leaves)

        # ── 4. Abandonment rate ────────────────────────────────────
        abandonment_rate = round(leaves / joins, 4) if joins > 0 else 0.0

        # ── 5. Conversion rate ─────────────────────────────────────
        # Priority: POS correlation → billing proxy

        # 5a. Check if POS data exists for today
        pos_count = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM pos_transactions
            WHERE store_id = ? AND timestamp >= ? AND timestamp < ?
            """,
            (store_id, ts_start, ts_end),
        ).fetchone()["cnt"] or 0

        if pos_count > 0:
            # POS correlation: visitor in billing zone within 5 min before txn
            converted_visitors = conn.execute(
                """
                SELECT COUNT(DISTINCT e.visitor_id) AS cnt
                FROM   events e
                JOIN   pos_transactions p
                       ON  p.store_id = e.store_id
                       AND datetime(p.timestamp) BETWEEN
                             datetime(e.timestamp)
                             AND datetime(e.timestamp, '+5 minutes')
                WHERE  e.store_id   = ?
                  AND  e.event_type IN ('BILLING_QUEUE_JOIN','ZONE_ENTER')
                  AND  e.zone_id    IN ('BILLING','CASH_COUNTER')
                  AND  e.is_staff   = 0
                  AND  e.timestamp >= ?
                  AND  e.timestamp <  ?
                """,
                (store_id, ts_start, ts_end),
            ).fetchone()["cnt"] or 0
            conversion_source = "pos_correlation"
        else:
            # Proxy: visitors who JOINED billing and did NOT abandon
            joined_visitors = conn.execute(
                """
                SELECT DISTINCT visitor_id FROM events
                WHERE  store_id   = ?
                  AND  event_type = 'BILLING_QUEUE_JOIN'
                  AND  is_staff   = 0
                  AND  timestamp >= ?
                  AND  timestamp <  ?
                """,
                (store_id, ts_start, ts_end),
            ).fetchall()
            joined_set = {r["visitor_id"] for r in joined_visitors}

            abandoned_visitors = conn.execute(
                """
                SELECT DISTINCT visitor_id FROM events
                WHERE  store_id   = ?
                  AND  event_type = 'BILLING_QUEUE_ABANDON'
                  AND  is_staff   = 0
                  AND  timestamp >= ?
                  AND  timestamp <  ?
                """,
                (store_id, ts_start, ts_end),
            ).fetchall()
            abandoned_set = {r["visitor_id"] for r in abandoned_visitors}

            converted_visitors = len(joined_set - abandoned_set)
            conversion_source  = "billing_proxy"

        conversion_rate = (
            round(converted_visitors / unique_visitors, 4)
            if unique_visitors > 0 else 0.0
        )

    return MetricsResponse(
        store_id           = store_id,
        as_of              = now_iso,
        window             = "today",
        unique_visitors    = unique_visitors,
        conversion_rate    = conversion_rate,
        conversion_source  = conversion_source,
        avg_dwell_per_zone = avg_dwell_per_zone,
        queue_depth        = queue_depth,
        abandonment_rate   = abandonment_rate,
    )