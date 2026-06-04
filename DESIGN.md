# DESIGN.md — Store Intelligence System

## Overview

The Store Intelligence System converts raw CCTV footage into structured
behavioural analytics for retail stores. The primary objective is to provide
visibility into customer movement, zone engagement, checkout behaviour, and
conversion trends without requiring manual observation of video feeds.

The system processes video from multiple cameras, generates standardised
behavioural events, stores them in a central repository, and exposes business
metrics through a REST API and live dashboard.

The architecture is designed around an event-driven model where computer
vision and analytics remain independent components. This allows business
metrics to evolve without requiring changes to the detection pipeline.

---

## North Star Metric

The primary business objective of the system is to estimate offline store
conversion rate.

```
Conversion Rate = Purchasing Visitors / Total Unique Visitors
```

Every major system component contributes directly to this metric:

| Component | Contribution |
|---|---|
| Entry/Exit detection | Estimates total unique visitors |
| Zone analytics | Measures customer engagement and browsing intent |
| Billing analytics | Measures purchase intent and queue behaviour |
| POS correlation | Improves purchase attribution via time-window matching |

This metric is the primary KPI exposed through `/stores/{id}/metrics`,
surfaced in the conversion funnel at `/stores/{id}/funnel`, and displayed
prominently on the live dashboard.

All edge case handling — re-entry deduplication, staff exclusion, group entry
counting — exists specifically to keep this number accurate.

---

## System Architecture

```
CCTV Video (3 angles per store)
         │
         ▼
  YOLOv8n Detection
         │
         ▼
  ByteTrack Tracking
         │
         ▼
  StoreTracker Logic
  (entry/exit · zones · dwell · staff · billing)
         │
         ▼
  Structured Events  →  events.jsonl
         │
         ▼
  POST /events/ingest
         │
         ▼
  SQLite Database
  (events · sessions · pos_transactions)
         │
         ▼
  Analytics API
  (/metrics · /funnel · /heatmap · /anomalies · /health)
         │
         ▼
  Streamlit Dashboard
  (live KPIs · funnel · heatmap · anomaly alerts)
```

The platform consists of five major layers:

1. Detection Layer
2. Tracking & Event Generation Layer
3. Event Ingestion Layer
4. Analytics API Layer
5. Dashboard Layer

---

## Detection Layer

**Implemented in** `pipeline/detect.py`

YOLOv8n is used for person detection within CCTV frames. The model was
selected because it provides a strong balance between detection quality and
processing speed while remaining lightweight enough for CPU-based execution.

The detector identifies all visible persons and produces bounding boxes which
are forwarded to the tracking layer. The system focuses on person detection
because customer movement and behaviour are the primary signals required for
store analytics.

---

## Tracking & Event Generation Layer

**Implemented in** `pipeline/tracker.py`

Each detected person receives a track identifier maintained across frames via
ByteTrack. The tracker converts low-level bounding-box movement into
meaningful behavioural events.

### Entry and Exit Detection

A virtual threshold line is placed at the store entrance. For each tracked
visitor:

- Side-of-line position is calculated per frame.
- Multiple consecutive observations are required before confirming a crossing,
  preventing spurious events from bounding-box jitter near the doorway.
- A cooldown window after each confirmed crossing prevents duplicate triggers
  caused by oscillation at the threshold.

| Crossing direction | Event emitted |
|---|---|
| Inward | `ENTRY` |
| Outward | `EXIT` |
| Inward after prior EXIT | `REENTRY` |

### Zone Detection

Store zones are represented using polygon coordinates loaded from
`store_layout.json`. A ray-casting point-in-polygon test is applied to the
centroid of each bounding box to determine zone membership.

Polygon zones are used in preference to rectangles because retail fixtures —
gondolas, display islands, promotional stands — rarely align with axis-aligned
grid boundaries.

| Event | Trigger |
|---|---|
| `ZONE_ENTER` | Centroid enters zone polygon |
| `ZONE_EXIT` | Centroid leaves zone polygon |
| `ZONE_DWELL` | Continuous presence for 30+ seconds (periodic) |

### Dwell Measurement

Dwell updates are emitted every 30 seconds of continuous zone presence rather
than only on zone exit. This preserves engagement information for customers
still in a zone when a clip ends — a common occurrence at the billing counter.

### Billing Analytics

The billing area is modelled as a dedicated zone with its own event types.
Queue depth is recorded in event metadata and is used downstream for anomaly
detection and operational alerts.

| Event | Trigger |
|---|---|
| `BILLING_QUEUE_JOIN` | Visitor enters billing polygon |
| `BILLING_QUEUE_ABANDON` | Visitor leaves billing polygon with no subsequent POS match |

### Staff Detection

The system contains a heuristic staff-identification layer based on repeated
traversal patterns. Staff members move repeatedly through operational regions
in patterns that differ from customer browsing. The implementation uses
spatial clustering of movement paths rather than appearance classification or
supervised learning. This requires no labelled training data and remains
robust when tracker IDs change across sessions.

---

## Event Generation Layer

**Implemented in** `pipeline/emit.py`

All behavioural observations are converted into structured events with the
following fields:

```json
{
  "event_id":   "uuid-v4",
  "store_id":   "ST1008",
  "camera_id":  "CAM_ENTRY_01",
  "visitor_id": "VIS_a1b2c3",
  "event_type": "ZONE_DWELL",
  "timestamp":  "2026-04-10T10:22:10Z",
  "zone_id":    "SKINCARE",
  "dwell_ms":   30000,
  "is_staff":   false,
  "confidence": 0.91,
  "metadata":   { "queue_depth": null, "sku_zone": "SKINCARE", "session_seq": 5 }
}
```

Each event is assigned a UUIDv4 identifier to guarantee global uniqueness.
This enables idempotent ingestion: replaying the same JSONL file is always
safe and never creates duplicate records. The event schema provides a stable
contract between the computer vision layer and the analytics layer.

---

## Event Ingestion Layer

**Implemented in** `app/routers/ingestion.py`

Events are submitted via:

```
POST /events/ingest
```

The ingestion layer performs:

- Schema validation (Pydantic)
- Duplicate prevention (keyed on `event_id` via `INSERT OR IGNORE`)
- Event persistence to the `events` table
- Session state updates to the `sessions` table

Because every event carries a stable UUID, replaying the same event file on
retry or pipeline restart is safe. The endpoint returns a partial-success
response: valid events in a batch are accepted even if others are malformed.

---

## Analytics API Layer

**Implemented in** `app/routers/`

The analytics service exposes business metrics derived from stored events and
sessions. Staff events (`is_staff = true`) are excluded from all customer
metrics.

### `/stores/{store_id}/metrics`

Returns today's unique visitor count, conversion rate, average dwell time,
current queue depth, and abandonment rate.

Conversion rate is computed by correlating `BILLING_QUEUE_JOIN` timestamps
with POS transaction timestamps within a 5-minute window. This is the only
correlation available given that POS data carries no customer identifier.

### `/stores/{store_id}/funnel`

Computes the session-based conversion funnel:

```
Entry  →  Zone Visit  →  Billing Queue  →  Purchase
```

The unit of measurement is the visitor session, not raw event counts. Re-entry
events do not create a second session for the same visitor, preventing
artificial inflation of the entry stage.

### `/stores/{store_id}/heatmap`

Zone visit frequency and average dwell, normalised 0–100. Includes a
`data_confidence` flag when fewer than 20 sessions are in the window.

### `/stores/{store_id}/anomalies`

Detects and reports:

| Anomaly | Severity | Trigger |
|---|---|---|
| `BILLING_QUEUE_SPIKE` | WARN | Queue depth > 2× rolling average |
| `CONVERSION_DROP` | CRITICAL | Today's rate < 70% of 7-day average |
| `DEAD_ZONE` | INFO | No zone visits in last 30 minutes |
| `STALE_CAMERA_FEED` | WARN | No events from a camera in last 10 minutes |

### `/health`

Reports database connectivity and last event timestamp per camera.
Returns `STALE_FEED` status for any camera with no events in the last
10 minutes — the first thing an on-call engineer checks.

---

## Dashboard Layer

**Implemented in** `dashboard/app.py`

The dashboard is built with Streamlit and auto-refreshes every 5 seconds by
polling the API. It displays:

- KPI cards: visitors, conversion rate, dwell, queue depth, abandonment
- Conversion funnel table and bar chart
- Zone heatmap bar chart
- Active anomaly list with severity and suggested actions
- System health sidebar with per-camera status

The dashboard consumes only API endpoints and does not access video data or
the database directly. This keeps the presentation layer fully independent
from the analytics engine.

---

## Event-Driven Design Rationale

A key architectural decision was to store raw behavioural events rather than
pre-computed metrics. Benefits include:

- **Reproducibility** — metrics can be recalculated from events at any time
- **Replay support** — reprocessing a clip re-ingests events safely
- **Decoupling** — new business metrics require only a new query, not changes
  to the CV pipeline
- **Testability** — the full API can be tested with synthetic events without
  any video

---

## Deployment Architecture

The system is fully containerised using Docker.

| Service | Port | Description |
|---|---|---|
| `store-api` | 8000 | FastAPI analytics service + SQLite |
| `store-dashboard` | 8501 | Streamlit live dashboard |

Start the full platform with:

```bash
docker compose up --build
```

The dashboard service depends on the API health check passing before it starts,
ensuring the API is ready to serve requests before the dashboard attempts to
connect.

---

## AI-Assisted Decisions

### 1. Re-ID approach

I asked Claude: *"For retail store re-entry detection without GPU-accelerated
Re-ID models, what's a pragmatic approach that works for 20-minute clips?"*

Claude presented three options: bounding-box trajectory continuity, BGR colour
similarity, and OSNet deep embeddings. It recommended OSNet for production
but agreed that state-based tracking — tracking exit state and detecting
threshold re-crossings — was the right trade-off for the challenge timeline.
I agreed and implemented state-based re-entry.

### 2. Staff detection heuristic

Claude initially suggested a uniform colour classifier. I pushed back: we have
no labelled training data and clips are only 20 minutes, so a trained
classifier would be unreliable. Claude agreed and suggested spatial clustering
on repeated traversal patterns instead. I implemented that approach and
documented the limitation (new staff on first shift may not be detected).

### 3. SQLite vs PostgreSQL

Claude's first suggestion was PostgreSQL with connection pooling. I overrode
it in favour of SQLite because the challenge is single-store and the
operational overhead of a separate database process outweighs the benefits.
Claude agreed the trade-off was reasonable for this scope and suggested
documenting the upgrade path, which I have done in CHOICES.md.

---

## Known Limitations

| Limitation | Impact | Path to Production Fix |
|---|---|---|
| No appearance-based cross-camera Re-ID | Visitors in camera overlap zones may be counted twice | Add OSNet embedding layer for cross-camera matching |
| Staff detection is heuristic | New staff on first shift may not be flagged | Add badge/uniform detection with labelled data |
| POS correlation uses time-window only | Conversion rate is an estimate | Integrate customer loyalty ID if available |
| SQLite single-writer | Would not scale beyond ~5 concurrent stores | Replace with PostgreSQL |
| Clips processed offline | No true real-time detection | Add RTSP stream ingestion |
