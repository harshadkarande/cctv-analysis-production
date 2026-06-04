# Store Intelligence System

Convert raw CCTV footage into live retail analytics — visitor counts,
conversion rate, zone heatmaps, queue monitoring, and anomaly detection.

Built for **Purplle — Brigade Road, Bangalore (ST1008)**.

---

## What It Does

The system answers the core business question:

```
Conversion Rate = Purchasing Visitors / Total Unique Visitors
```

It does this end-to-end: from raw video to a live web dashboard, with no
manual labelling or pre-processed data.

| Business Question | Where the System Answers It |
|---|---|
| How many customers visited today? | `/stores/ST1008/metrics` → `unique_visitors` |
| How many bought something? | `/stores/ST1008/metrics` → `conversion_rate` |
| Where are customers spending time? | `/stores/ST1008/heatmap` |
| Where are we losing customers? | `/stores/ST1008/funnel` |
| Is the billing queue backing up? | `/stores/ST1008/anomalies` |
| Is any camera feed stale? | `/health` |

---

## Quick Start (5 commands)

```bash
# 1. Clone
git clone <repository-url>
cd store-intelligence

# 2. Add your POS CSV (optional — system works without it)
cp Brigade_Bangalore_10_April_26.csv data/

# 3. Build and start everything
docker compose up --build

# 4. Verify the API is running
curl http://localhost:8000/health

# 5. Open the dashboard
open http://localhost:8501
```

API docs available at **http://localhost:8000/docs**

---

## Running the Detection Pipeline

The pipeline processes CCTV clips and writes structured events to JSONL,
then feeds them into the API.

### Option A — Demo mode (no video required)

Generates synthetic events covering all event types. Useful for testing the
API and dashboard without real video clips.

```bash
python pipeline/run_pipeline.py \
    --store ST1008 \
    --layout data/store_layout.json \
    --demo \
    --out events/events_ST1008.jsonl \
    --ingest-url http://localhost:8000/events/ingest
```

### Option B — Real video clips

Place clips in `data/clips/ST1008/` named by camera ID:

```
data/clips/ST1008/
    CAM_ENTRY_01.mp4
    CAM_FLOOR_01.mp4
    CAM_BILLING_01.mp4
```

Then run:

```bash
python pipeline/run_pipeline.py \
    --store ST1008 \
    --layout data/store_layout.json \
    --clips data/clips/ST1008 \
    --clip-start 2026-04-10T10:00:00Z \
    --out events/events_ST1008.jsonl \
    --ingest-url http://localhost:8000/events/ingest
```

### Option C — Ingest pre-generated events manually

```bash
curl -X POST http://localhost:8000/events/ingest \
     -H "Content-Type: application/json" \
     -d "{\"events\": $(cat events/events_ST1008.jsonl | python3 -c \
         'import sys,json; print(json.dumps([json.loads(l) for l in sys.stdin]))')}"
```

---

## API Reference

All endpoints return JSON. Staff events (`is_staff: true`) are excluded from
all customer metrics automatically.

### `GET /health`

Service status and camera feed freshness.

```json
{
  "status": "healthy",
  "database": "ok",
  "cameras": [
    { "camera_id": "CAM_ENTRY_01", "status": "OK", "last_event_at": "2026-04-10T10:45:00Z" }
  ],
  "checked_at": "2026-04-10T10:45:10Z"
}
```

Returns `STALE_FEED` for any camera with no events in the last 10 minutes.

---

### `POST /events/ingest`

Ingest a batch of up to 500 events. Idempotent by `event_id`.

```bash
curl -X POST http://localhost:8000/events/ingest \
     -H "Content-Type: application/json" \
     -d '{"events": [...]}'
```

```json
{ "accepted": 48, "rejected": 0, "duplicates": 2, "errors": [] }
```

Partial success: valid events in a batch are accepted even if others fail
validation.

---

### `GET /stores/{store_id}/metrics`

Today's store KPIs.

```bash
curl http://localhost:8000/stores/ST1008/metrics
```

```json
{
  "store_id": "ST1008",
  "date": "2026-04-10",
  "unique_visitors": 87,
  "conversion_rate": 34.5,
  "avg_dwell_sec": 112.0,
  "queue_depth": 3,
  "abandonment_rate": 8.1,
  "zone_metrics": [
    { "zone_id": "SKINCARE", "avg_dwell_sec": 145.0, "visit_count": 42 }
  ]
}
```

---

### `GET /stores/{store_id}/funnel`

Session-based conversion funnel. Re-entries do not double-count a visitor.

```bash
curl http://localhost:8000/stores/ST1008/funnel
```

```json
{
  "store_id": "ST1008",
  "stages": [
    { "stage": "ENTRY",       "count": 87, "dropoff_pct": 0.0  },
    { "stage": "ZONE_VISIT",  "count": 71, "dropoff_pct": 18.4 },
    { "stage": "BILLING",     "count": 43, "dropoff_pct": 39.4 },
    { "stage": "PURCHASE",    "count": 30, "dropoff_pct": 30.2 }
  ]
}
```

---

### `GET /stores/{store_id}/heatmap`

Zone visit frequency and average dwell, normalised 0–100.

```bash
curl http://localhost:8000/stores/ST1008/heatmap
```

```json
{
  "zones": [
    { "zone_id": "SKINCARE",  "score": 100.0, "visit_count": 42, "avg_dwell_sec": 145.0, "data_confidence": true },
    { "zone_id": "MAKEUP",    "score": 74.0,  "visit_count": 31, "avg_dwell_sec": 98.0,  "data_confidence": true },
    { "zone_id": "HAIRCARE",  "score": 38.0,  "visit_count": 16, "avg_dwell_sec": 62.0,  "data_confidence": true }
  ]
}
```

`data_confidence: false` when fewer than 20 sessions are in the window.

---

### `GET /stores/{store_id}/anomalies`

Active operational anomalies with severity and suggested actions.

```bash
curl http://localhost:8000/stores/ST1008/anomalies
```

```json
{
  "anomalies": [
    {
      "anomaly_type": "BILLING_QUEUE_SPIKE",
      "severity": "WARN",
      "message": "Billing queue depth 9 exceeds 2x rolling average (3.2)",
      "suggested_action": "Open an additional billing counter",
      "detected_at": "2026-04-10T14:32:00Z"
    }
  ]
}
```

| Anomaly | Severity | Trigger |
|---|---|---|
| `BILLING_QUEUE_SPIKE` | WARN | Queue depth > 2× rolling average |
| `CONVERSION_DROP` | CRITICAL | Today's rate < 70% of 7-day average |
| `DEAD_ZONE` | INFO | No zone visits in last 30 minutes |
| `STALE_CAMERA_FEED` | WARN | No camera events in last 10 minutes |

---

## Repository Structure

```
store-intelligence/
│
├── pipeline/
│   ├── detect.py          # YOLOv8n + ByteTrack person detection
│   ├── tracker.py         # Entry/exit, zone, dwell, staff, re-entry logic
│   ├── emit.py            # Event schema + UUID assignment + JSONL output
│   ├── staff_classifier.py # Staff heuristic classification
│   └── run_pipeline.py    # Orchestrator — runs all cameras, posts to API
│
├── app/
│   ├── main.py            # FastAPI entrypoint + logging middleware
│   ├── database.py        # SQLite schema + connection management
│   ├── models.py          # Pydantic request/response schemas
│   ├── pos_loader.py      # Load POS CSV into DB
│   └── routers/
│       ├── ingestion.py   # POST /events/ingest
│       ├── metrics.py     # GET /stores/{id}/metrics
│       ├── funnel.py      # GET /stores/{id}/funnel
│       ├── heatmap.py     # GET /stores/{id}/heatmap
│       ├── anomalies.py   # GET /stores/{id}/anomalies
│       └── health.py      # GET /health
│
├── dashboard/
│   └── app.py             # Streamlit live dashboard (5s auto-refresh)
│
├── tests/
│   ├── test_ingestion.py  # Idempotency, partial success, staff exclusion
│   ├── test_metrics.py    # Conversion rate, funnel accuracy, heatmap
│   ├── test_anomalies.py  # Queue spike, dead zone, anomaly structure
│   └── test_pipeline.py   # Tracker unit tests, group entry, re-entry
│
├── data/
│   ├── store_layout.json  # Zone polygon definitions
│   └── sample_events.jsonl
│
├── docs/
│   ├── DESIGN.md
│   └── CHOICES.md
│
├── Dockerfile
├── Dockerfile.dashboard
├── docker-compose.yml
├── .dockerignore
└── requirements.txt
```

---

## Running Tests

```bash
# All tests
pytest

# With coverage report
pytest --cov=app --cov=pipeline --cov-report=term-missing

# Single file
pytest tests/test_metrics.py -v
```

Tests use an in-memory SQLite database — no setup required.

---

## Loading POS Data

If you have a POS CSV, load it before running the pipeline:

```bash
python app/pos_loader.py \
    --csv data/Brigade_Bangalore_10_April_26.csv \
    --store ST1008
```

Expected CSV columns: `invoice_number`, `order_date`, `order_time`,
`total_amount`

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/store_intelligence.db` | SQLite path |
| `YOLO_WEIGHTS` | `yolov8n.pt` | Model weights file |
| `CONF_THRESHOLD` | `0.25` | Detection confidence threshold |
| `PROCESS_EVERY_N` | `5` | Process every Nth frame |
| `CLIP_START_ISO` | `2026-04-10T10:00:00Z` | Clip start timestamp |

---

## Technology Stack

| Layer | Technology |
|---|---|
| Person detection | YOLOv8n |
| Multi-person tracking | ByteTrack (via supervision) |
| Video processing | OpenCV |
| API framework | FastAPI |
| Database | SQLite + SQLAlchemy Core |
| Dashboard | Streamlit |
| Containerisation | Docker + Docker Compose |
| Testing | pytest + pytest-cov |

---

## Assumptions

- CCTV clip timestamps are synchronised to UTC.
- Visitor IDs are local to a single camera stream.
- Zone polygon definitions are provided in `store_layout.json`.
- POS transactions contain store ID and timestamp (no customer identity).
- Conversion correlation uses a 5-minute window between billing zone entry
  and POS transaction timestamp.

---

## Known Limitations

- No appearance-based cross-camera re-identification — each camera is
  processed independently.
- Conversion rate is an estimate: the only available correlation signal is
  time-window + store (POS data has no customer ID).
- Staff detection uses heuristic traversal patterns, not a trained classifier.
- SQLite is suitable for single-store workloads; replace with PostgreSQL
  for multi-store production deployment.

---

## Documentation

- `docs/DESIGN.md` — system architecture, component descriptions, AI-assisted
  decisions
- `docs/CHOICES.md` — 13 engineering decisions with options considered,
  reasoning, and code references
