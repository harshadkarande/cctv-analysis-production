"""
app/main.py
===========
FastAPI entrypoint.

Routes:
  POST /events/ingest
  GET  /stores/{store_id}/metrics
  GET  /stores/{store_id}/funnel
  GET  /stores/{store_id}/heatmap
  GET  /stores/{store_id}/anomalies
  GET  /health

Middleware:
  • Structured JSON logging per request:
      trace_id, store_id, endpoint, latency_ms, event_count, status_code
  • Graceful error handler — no raw stack traces in responses.

HOW TO RUN (from project root, NOT from inside app/):
  python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

# ── Path fix: works whether run from project root OR from inside app/ ─
import sys, os
_here = os.path.dirname(os.path.abspath(__file__))          # .../app
_root = os.path.dirname(_here)                              # .../store-intelligence
if _root not in sys.path:
    sys.path.insert(0, _root)
# ─────────────────────────────────────────────────────────────────────

import json
import logging
import time
import traceback
import uuid
from datetime import datetime, timezone, timedelta
from typing import List, Optional

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse

from app.logger import logger

from app.db         import init_db
from app.models     import (
    StoreEvent, IngestResponse,
    MetricsResponse, FunnelResponse, HeatmapResponse,
    AnomaliesResponse, HealthResponse, ZoneHeat,
)
from app.ingestion  import ingest_events, MAX_BATCH_SIZE
from app.metrics    import get_metrics
from app.funnel     import get_funnel
from app.anomalies  import get_anomalies
from app.health     import get_health


# ──────────────────────────────────────────────────────────────────────
# Structured logger  (outputs JSON lines to stdout, Docker-friendly)
# ──────────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("store-intelligence")


def log(record: dict):
    logger.info(json.dumps(record))


# ──────────────────────────────────────────────────────────────────────
# App
# ──────────────────────────────────────────────────────────────────────
app = FastAPI(
    title       = "Store Intelligence API",
    description = "Real-time retail analytics from CCTV event stream.",
    version     = "1.0.0",
)

@app.on_event("startup")
def startup():
    init_db()
    log({"event": "startup", "message": "Store Intelligence API ready"})


# ══════════════════════════════════════════════════════════════════════
# REQUEST LOGGING MIDDLEWARE
# ══════════════════════════════════════════════════════════════════════

@app.middleware("http")
async def log_requests(request: Request, call_next):
    trace_id   = str(uuid.uuid4())
    start_time = time.perf_counter()

    # Inject trace_id into request state so routes can access it
    request.state.trace_id = trace_id

    # Best-effort store_id extraction from path
    store_id = _extract_store_id(request.url.path)

    try:
        response   = await call_next(request)
        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)

        log({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "trace_id":   trace_id,
            "store_id":   store_id,
            "method":     request.method,
            "endpoint":   request.url.path,
            "status_code": response.status_code,
            "latency_ms": latency_ms,
        })
        return response

    except Exception as exc:
        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        log({
            "trace_id":   trace_id,
            "store_id":   store_id,
            "endpoint":   request.url.path,
            "status_code": 500,
            "latency_ms": latency_ms,
            "error":      str(exc),
        })
        return JSONResponse(
            status_code = 500,
            content     = {
                "error":    "internal_server_error",
                "message":  "An unexpected error occurred.",
                "trace_id": trace_id,
            },
        )


def _extract_store_id(path: str) -> Optional[str]:
    """Extract store_id from /stores/{store_id}/... paths."""
    parts = path.strip("/").split("/")
    if len(parts) >= 2 and parts[0] == "stores":
        return parts[1]
    return None


# ══════════════════════════════════════════════════════════════════════
# GLOBAL ERROR HANDLER — no raw stack traces ever
# ══════════════════════════════════════════════════════════════════════

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    trace_id = getattr(request.state, "trace_id", str(uuid.uuid4()))
    log({
        "trace_id": trace_id,
        "endpoint": request.url.path,
        "error":    traceback.format_exc(),
    })
    return JSONResponse(
        status_code = 500,
        content     = {
            "error":    "internal_server_error",
            "message":  "An unexpected error occurred.",
            "trace_id": trace_id,
        },
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code = exc.status_code,
        content     = {"error": exc.detail},
    )


# ══════════════════════════════════════════════════════════════════════
# POST /events/ingest
# ══════════════════════════════════════════════════════════════════════

@app.post(
    "/events/ingest",
    response_model  = IngestResponse,
    summary         = "Ingest a batch of detection events",
    description     = (
        f"Accepts up to {MAX_BATCH_SIZE} events. "
        "Idempotent by event_id — safe to POST the same batch twice. "
        "Returns partial success: valid events are saved even when some are malformed."
    ),
)
async def ingest(request: Request, events: List[StoreEvent]):
    trace_id = getattr(request.state, "trace_id", "?")

    raw = [ev.model_dump() for ev in events]
    result = ingest_events(raw)

    log({
        "trace_id":    trace_id,
        "endpoint":    "/events/ingest",
        "event_count": len(events),
        "accepted":    result.accepted,
        "duplicates":  result.duplicates,
        "rejected":    result.rejected,
    })

    return result


# ══════════════════════════════════════════════════════════════════════
# GET /stores/{store_id}/metrics
# ══════════════════════════════════════════════════════════════════════

@app.get(
    "/stores/{store_id}/metrics",
    response_model = MetricsResponse,
    summary        = "Real-time store metrics for today",
)
async def metrics(store_id: str):
    return get_metrics(store_id)


# ══════════════════════════════════════════════════════════════════════
# GET /stores/{store_id}/funnel
# ══════════════════════════════════════════════════════════════════════

@app.get(
    "/stores/{store_id}/funnel",
    response_model = FunnelResponse,
    summary        = "Conversion funnel: Entry → Zone → Billing → Purchase",
)
async def funnel(store_id: str):
    return get_funnel(store_id)


# ══════════════════════════════════════════════════════════════════════
# GET /stores/{store_id}/heatmap
# ══════════════════════════════════════════════════════════════════════

@app.get(
    "/stores/{store_id}/heatmap",
    response_model = HeatmapResponse,
    summary        = "Zone visit frequency + avg dwell, normalised 0–100",
)
async def heatmap(store_id: str):
    from app.db import db as get_db
    now        = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    today_end   = (now.replace(hour=0, minute=0, second=0, microsecond=0)
                   + timedelta(days=1)).isoformat()

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT   zone_id,
                     COUNT(*)       AS visit_count,
                     AVG(dwell_ms)  AS avg_dwell,
                     MAX(sku_zone)  AS sku_zone
            FROM     events
            WHERE    store_id   = ?
              AND    event_type = 'ZONE_EXIT'
              AND    is_staff   = 0
              AND    zone_id    IS NOT NULL
              AND    timestamp >= ?
              AND    timestamp <  ?
            GROUP BY zone_id
            ORDER BY visit_count DESC
            """,
            (store_id, today_start, today_end),
        ).fetchall()

        # Count unique sessions in window
        session_count = conn.execute(
            """
            SELECT COUNT(DISTINCT visitor_id) AS cnt
            FROM   events
            WHERE  store_id   = ?
              AND  event_type = 'ZONE_ENTER'
              AND  is_staff   = 0
              AND  timestamp >= ?
              AND  timestamp <  ?
            """,
            (store_id, today_start, today_end),
        ).fetchone()["cnt"] or 0

    if not rows:
        return HeatmapResponse(
            store_id        = store_id,
            as_of           = now.isoformat(),
            window          = "today",
            data_confidence = session_count >= 20,
            zones           = [],
        )

    # Normalise visit_count to 0–100
    max_visits = max(r["visit_count"] for r in rows)
    zones = [
        ZoneHeat(
            zone_id           = r["zone_id"],
            visit_count       = r["visit_count"],
            avg_dwell_ms      = round(r["avg_dwell"] or 0, 1),
            normalised_score  = round(r["visit_count"] / max_visits * 100, 1),
            sku_zone          = r["sku_zone"],
        )
        for r in rows
    ]

    return HeatmapResponse(
        store_id        = store_id,
        as_of           = now.isoformat(),
        window          = "today",
        data_confidence = session_count >= 20,
        zones           = zones,
    )


# ══════════════════════════════════════════════════════════════════════
# GET /stores/{store_id}/anomalies
# ══════════════════════════════════════════════════════════════════════

@app.get(
    "/stores/{store_id}/anomalies",
    response_model = AnomaliesResponse,
    summary        = "Active anomalies: queue spike, conversion drop, dead zones",
)
async def anomalies(store_id: str):
    return get_anomalies(store_id)


# ══════════════════════════════════════════════════════════════════════
# GET /health
# ══════════════════════════════════════════════════════════════════════

@app.get(
    "/health",
    response_model = HealthResponse,
    summary        = "Service health + per-store feed status",
)
async def health():
    return get_health()


# ══════════════════════════════════════════════════════════════════════
# LOCAL DEV ENTRYPOINT
# ══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)