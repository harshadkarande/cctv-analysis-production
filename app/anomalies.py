"""
app/anomalies.py
================
GET /stores/{store_id}/anomalies

Detects and returns ACTIVE anomalies with severity INFO / WARN / CRITICAL.

Three detectors:
  1. BILLING_QUEUE_SPIKE   — live queue is growing too deep
  2. CONVERSION_DROP       — today's rate dropped vs 7-day rolling average
  3. DEAD_ZONE             — no ZONE_ENTER events in last 30 minutes for
                             a zone that was active yesterday

Each anomaly includes:
  • anomaly_type, severity, description, suggested_action, detected_at, metadata
"""

from __future__ import annotations
from datetime import datetime, timezone, timedelta
from typing import List

from app.db     import db
from app.models import Anomaly, AnomaliesResponse

# ── Thresholds ────────────────────────────────────────────────────────
QUEUE_WARN_DEPTH     = 5    # people
QUEUE_CRITICAL_DEPTH = 10

CONVERSION_DROP_WARN     = 0.20   # 20% below 7-day avg → WARN
CONVERSION_DROP_CRITICAL = 0.40   # 40% below 7-day avg → CRITICAL

DEAD_ZONE_MINUTES = 30            # no visits in this window → dead zone


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ══════════════════════════════════════════════════════════════════════
# DETECTOR 1 — Billing Queue Spike
# ══════════════════════════════════════════════════════════════════════

def _detect_queue_spike(conn, store_id: str, now: datetime) -> List[Anomaly]:
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    today_end   = (now.replace(hour=0, minute=0, second=0, microsecond=0)
                   + timedelta(days=1)).isoformat()

    joins = conn.execute(
        """
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM   events
        WHERE  store_id   = ? AND event_type = 'BILLING_QUEUE_JOIN'
          AND  is_staff   = 0
          AND  timestamp >= ? AND timestamp < ?
        """,
        (store_id, today_start, today_end),
    ).fetchone()["cnt"] or 0

    leaves = conn.execute(
        """
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM   events
        WHERE  store_id   = ? AND event_type = 'BILLING_QUEUE_ABANDON'
          AND  is_staff   = 0
          AND  timestamp >= ? AND timestamp < ?
        """,
        (store_id, today_start, today_end),
    ).fetchone()["cnt"] or 0

    queue_depth = max(0, joins - leaves)

    if queue_depth >= QUEUE_CRITICAL_DEPTH:
        severity = "CRITICAL"
        desc     = f"Billing queue has {queue_depth} people — critically deep."
        action   = "Open additional billing counter immediately. Page floor manager."
    elif queue_depth >= QUEUE_WARN_DEPTH:
        severity = "WARN"
        desc     = f"Billing queue has {queue_depth} people and growing."
        action   = "Alert billing staff. Consider opening a second counter."
    else:
        return []

    return [Anomaly(
        anomaly_type     = "BILLING_QUEUE_SPIKE",
        severity         = severity,
        description      = desc,
        suggested_action = action,
        detected_at      = now.isoformat(),
        metadata         = {"queue_depth": queue_depth},
    )]


# ══════════════════════════════════════════════════════════════════════
# DETECTOR 2 — Conversion Drop vs 7-day Average
# ══════════════════════════════════════════════════════════════════════

def _daily_conversion(conn, store_id: str, day_start: datetime) -> float:
    """Return conversion rate for a single UTC day."""
    start_iso = day_start.isoformat()
    end_iso   = (day_start + timedelta(days=1)).isoformat()

    unique = conn.execute(
        """
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM   events
        WHERE  store_id = ? AND event_type IN ('ENTRY','REENTRY')
          AND  is_staff = 0 AND timestamp >= ? AND timestamp < ?
        """,
        (store_id, start_iso, end_iso),
    ).fetchone()["cnt"] or 0

    if unique == 0:
        return 0.0

    # Proxy: joined billing and did not abandon
    joined = {
        r["visitor_id"]
        for r in conn.execute(
            """
            SELECT DISTINCT visitor_id FROM events
            WHERE store_id=? AND event_type='BILLING_QUEUE_JOIN'
              AND is_staff=0 AND timestamp>=? AND timestamp<?
            """,
            (store_id, start_iso, end_iso),
        ).fetchall()
    }
    abandoned = {
        r["visitor_id"]
        for r in conn.execute(
            """
            SELECT DISTINCT visitor_id FROM events
            WHERE store_id=? AND event_type='BILLING_QUEUE_ABANDON'
              AND is_staff=0 AND timestamp>=? AND timestamp<?
            """,
            (store_id, start_iso, end_iso),
        ).fetchall()
    }

    converted = len(joined - abandoned)
    return round(converted / unique, 4)


def _detect_conversion_drop(conn, store_id: str, now: datetime) -> List[Anomaly]:
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    today_rate = _daily_conversion(conn, store_id, today_start)

    # Collect last 7 days excluding today
    past_rates = []
    for days_ago in range(1, 8):
        day = today_start - timedelta(days=days_ago)
        r   = _daily_conversion(conn, store_id, day)
        if r > 0:   # skip empty days (store closed / no data)
            past_rates.append(r)

    if not past_rates:
        return []  # no historical baseline — nothing to compare against

    avg_7d = sum(past_rates) / len(past_rates)

    if avg_7d == 0:
        return []

    drop_pct = (avg_7d - today_rate) / avg_7d

    if drop_pct >= CONVERSION_DROP_CRITICAL:
        severity = "CRITICAL"
        desc     = (f"Conversion rate {today_rate:.1%} is "
                    f"{drop_pct:.0%} below 7-day avg ({avg_7d:.1%}).")
        action   = "Investigate immediately: check staff presence, pricing, promotions."
    elif drop_pct >= CONVERSION_DROP_WARN:
        severity = "WARN"
        desc     = (f"Conversion rate {today_rate:.1%} is "
                    f"{drop_pct:.0%} below 7-day avg ({avg_7d:.1%}).")
        action   = "Review floor layout and billing queue length."
    else:
        return []

    return [Anomaly(
        anomaly_type     = "CONVERSION_DROP",
        severity         = severity,
        description      = desc,
        suggested_action = action,
        detected_at      = now.isoformat(),
        metadata         = {
            "today_rate": today_rate,
            "avg_7d":     round(avg_7d, 4),
            "drop_pct":   round(drop_pct, 4),
        },
    )]


# ══════════════════════════════════════════════════════════════════════
# DETECTOR 3 — Dead Zone (no visits in 30 minutes)
# ══════════════════════════════════════════════════════════════════════

def _detect_dead_zones(conn, store_id: str, now: datetime) -> List[Anomaly]:
    """
    A zone is "dead" if it had visits yesterday but has had zero
    ZONE_ENTER events in the last DEAD_ZONE_MINUTES minutes today.
    """
    window_start = (now - timedelta(minutes=DEAD_ZONE_MINUTES)).isoformat()
    today_start  = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()

    # Zones that were active yesterday (so we know they should be getting traffic)
    yesterday_start = (
        now.replace(hour=0, minute=0, second=0, microsecond=0)
        - timedelta(days=1)
    ).isoformat()

    active_yesterday = {
        r["zone_id"]
        for r in conn.execute(
            """
            SELECT DISTINCT zone_id FROM events
            WHERE  store_id  = ?
              AND  event_type = 'ZONE_ENTER'
              AND  zone_id   IS NOT NULL
              AND  timestamp >= ?
              AND  timestamp <  ?
            """,
            (store_id, yesterday_start, today_start),
        ).fetchall()
    }

    if not active_yesterday:
        return []

    # Of those, which have had NO entries in the last 30 min?
    recent_active = {
        r["zone_id"]
        for r in conn.execute(
            """
            SELECT DISTINCT zone_id FROM events
            WHERE  store_id  = ?
              AND  event_type = 'ZONE_ENTER'
              AND  zone_id   IS NOT NULL
              AND  timestamp >= ?
            """,
            (store_id, window_start),
        ).fetchall()
    }

    dead_zones = sorted(active_yesterday - recent_active)

    anomalies = []
    for zone in dead_zones:
        anomalies.append(Anomaly(
            anomaly_type     = "DEAD_ZONE",
            severity         = "INFO",
            description      = (
                f"Zone '{zone}' had no visitor entries in the last "
                f"{DEAD_ZONE_MINUTES} minutes despite being active yesterday."
            ),
            suggested_action = (
                f"Check if '{zone}' display is visible and well-stocked. "
                "Verify camera is not obstructed."
            ),
            detected_at      = now.isoformat(),
            metadata         = {
                "zone_id":      zone,
                "window_mins":  DEAD_ZONE_MINUTES,
            },
        ))

    return anomalies


# ══════════════════════════════════════════════════════════════════════
# PUBLIC ENTRY POINT
# ══════════════════════════════════════════════════════════════════════

def get_anomalies(store_id: str) -> AnomaliesResponse:
    now = _now()
    anomalies: List[Anomaly] = []

    with db() as conn:
        anomalies += _detect_queue_spike(conn, store_id, now)
        anomalies += _detect_conversion_drop(conn, store_id, now)
        anomalies += _detect_dead_zones(conn, store_id, now)

    # Sort: CRITICAL first, then WARN, then INFO
    severity_order = {"CRITICAL": 0, "WARN": 1, "INFO": 2}
    anomalies.sort(key=lambda a: severity_order.get(a.severity, 9))

    return AnomaliesResponse(
        store_id  = store_id,
        as_of     = now.isoformat(),
        anomalies = anomalies,
    )