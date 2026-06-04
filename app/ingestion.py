"""
app/ingestion.py
================
POST /events/ingest

Accepts batches of up to 500 events.
  • Validates each event against the StoreEvent Pydantic schema.
  • Deduplicates by event_id  — safe to POST the same batch twice.
  • Returns a structured response: accepted / duplicates / rejected / errors.
  • Partial success — good events are saved even when some are malformed.
"""

from __future__ import annotations
from typing import List
from pydantic import ValidationError

from app.db     import db
from app.models import StoreEvent, IngestResponse, IngestError

MAX_BATCH_SIZE = 500


def ingest_events(raw_events: List[dict]) -> IngestResponse:
    """
    Core ingestion logic (called by the FastAPI route in main.py).

    Parameters
    ----------
    raw_events : list of raw dicts from the request body

    Returns
    -------
    IngestResponse with accepted / duplicates / rejected counts
    """
    if len(raw_events) > MAX_BATCH_SIZE:
        raw_events = raw_events[:MAX_BATCH_SIZE]  # silently truncate to limit

    accepted   = 0
    duplicates = 0
    rejected   = 0
    errors: List[IngestError] = []

    # Validate all events first so we can report on every row
    valid_events: List[StoreEvent] = []
    for idx, raw in enumerate(raw_events):
        try:
            ev = StoreEvent.model_validate(raw)
            valid_events.append(ev)
        except ValidationError as exc:
            rejected += 1
            errors.append(IngestError(
                index    = idx,
                event_id = raw.get("event_id"),
                reason   = "; ".join(
                    f"{'.'.join(str(l) for l in e['loc'])}: {e['msg']}"
                    for e in exc.errors()
                ),
            ))

    # Bulk-insert valid events; ignore duplicates (INSERT OR IGNORE)
    if valid_events:
        from datetime import datetime, timezone
        now_utc = datetime.now(timezone.utc).isoformat()

        rows = [
            (
                ev.event_id,
                ev.store_id,
                ev.camera_id,
                ev.visitor_id,
                ev.event_type,
                ev.timestamp,
                ev.zone_id,
                ev.dwell_ms,
                1 if ev.is_staff else 0,
                ev.confidence,
                ev.metadata.queue_depth,
                ev.metadata.sku_zone,
                ev.session_seq,
                now_utc,
            )
            for ev in valid_events
        ]

        with db() as conn:
            # Fetch which event_ids already exist (for dedup count)
            ids         = [ev.event_id for ev in valid_events]
            placeholders = ",".join("?" * len(ids))
            existing = {
                r[0]
                for r in conn.execute(
                    f"SELECT event_id FROM events WHERE event_id IN ({placeholders})",
                    ids,
                ).fetchall()
            }

            conn.executemany(
                """
                INSERT OR IGNORE INTO events
                  (event_id, store_id, camera_id, visitor_id, event_type,
                   timestamp, zone_id, dwell_ms, is_staff, confidence,
                   queue_depth, sku_zone, session_seq, ingested_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )

        duplicates = len(existing)
        accepted   = len(valid_events) - duplicates

    return IngestResponse(
        accepted   = accepted,
        duplicates = duplicates,
        rejected   = rejected,
        errors     = errors,
    )