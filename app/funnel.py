"""
app/funnel.py
=============
GET /stores/{store_id}/funnel

Conversion funnel — session is the unit, NOT raw event count.

Stages (in order):
  1. Entry        — unique visitor_ids with ENTRY or REENTRY
  2. Zone Visit   — of those, which also had a ZONE_ENTER
  3. Billing Queue — of those, which also had a BILLING_QUEUE_JOIN
  4. Purchase     — of those who joined, which did NOT abandon
                    (or are correlated to a POS transaction when available)

Re-entries handled:
  Same visitor_id appearing more than once counts as ONE unique visitor
  at every stage. REENTRY does not inflate the funnel.

Drop-off %:
  For each stage N,  drop_off_pct = (stage[N-1] - stage[N]) / stage[N-1] * 100
  Stage 1 always has 0% drop-off.
"""

from __future__ import annotations
from datetime import datetime, timezone, timedelta
from typing import Set

from app.db     import db
from app.models import FunnelResponse, FunnelStage


def _today_window() -> tuple[str, str]:
    now   = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end   = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def _fetch_visitors(conn, store_id, event_types, ts_start, ts_end) -> Set[str]:
    """Return set of distinct visitor_ids matching ANY of the given event types."""
    placeholders = ",".join("?" * len(event_types))
    rows = conn.execute(
        f"""
        SELECT DISTINCT visitor_id
        FROM   events
        WHERE  store_id   = ?
          AND  event_type IN ({placeholders})
          AND  is_staff   = 0
          AND  timestamp >= ?
          AND  timestamp <  ?
        """,
        (store_id, *event_types, ts_start, ts_end),
    ).fetchall()
    return {r["visitor_id"] for r in rows}


def get_funnel(store_id: str) -> FunnelResponse:
    ts_start, ts_end = _today_window()
    now_iso = datetime.now(timezone.utc).isoformat()

    with db() as conn:

        # ── Stage 1: Entry ────────────────────────────────────────
        entered = _fetch_visitors(conn, store_id,
                                  ['ENTRY', 'REENTRY'], ts_start, ts_end)

        # ── Stage 2: Zone Visit ────────────────────────────────────
        # Intersect with visitors who also had at least one ZONE_ENTER
        zone_visitors = _fetch_visitors(conn, store_id,
                                        ["ZONE_ENTER"], ts_start, ts_end)
        visited_zone = entered & zone_visitors

        # ── Stage 3: Billing Queue ────────────────────────────────
        billing_visitors = _fetch_visitors(conn, store_id,
                                           ["BILLING_QUEUE_JOIN"],
                                           ts_start, ts_end)
        joined_billing = visited_zone & billing_visitors

        # ── Stage 4: Purchase ─────────────────────────────────────
        # POS correlation if available, else billing proxy
        pos_count = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM pos_transactions
            WHERE  store_id  = ?
              AND  timestamp >= ?
              AND  timestamp <  ?
            """,
            (store_id, ts_start, ts_end),
        ).fetchone()["cnt"] or 0

        if pos_count > 0:
            # Visitors who were in billing zone within 5 min before a POS txn
            converted_rows = conn.execute(
                """
                SELECT DISTINCT e.visitor_id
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
            ).fetchall()
            purchased = joined_billing & {r["visitor_id"] for r in converted_rows}
        else:
            # Proxy: joined billing AND did not abandon
            abandoned = _fetch_visitors(conn, store_id,
                                        ["BILLING_QUEUE_ABANDON"],
                                        ts_start, ts_end)
            purchased = joined_billing - abandoned

    # ── Build ordered stage list ──────────────────────────────────
    # ── Build ordered stage list ──────────────────────────────────
    def drop_off(prev: int, curr: int) -> float:
        if prev == 0:
            return 0.0
        return round((prev - curr) / prev * 100, 1)

    counts = [
        ("Entry", len(visited_zone)),
        ("Zone Visit",    len(visited_zone)),
        ("Billing Queue", len(joined_billing)),
        ("Purchase",      len(purchased)),
    ]

    stages = []
    for i, (stage_name, count) in enumerate(counts):
        prev_count = counts[i - 1][1] if i > 0 else count

        stages.append(
            FunnelStage(
                stage=stage_name,
                visitors=count,
                drop_off_pct=drop_off(prev_count, count) if i > 0 else 0.0,
            )
        )

    return FunnelResponse(
        store_id=store_id,
        as_of=now_iso,
        window="today",
        stages=stages,
    )