# CHOICES.md — Engineering Decisions

This document records the key architectural and implementation decisions made
during the build of the Store Intelligence System, the options considered for
each, and the reasoning behind the final choice.

---

## 1. Detection Model: YOLOv8n + ByteTrack

**Options considered**
- YOLOv8n (chosen)
- YOLOv9 / RT-DETR
- MediaPipe Pose

**Decision**
Use YOLOv8n with ByteTrack for person detection and multi-person tracking.

**Reasoning**
YOLOv8n is the lightest model in the YOLO family that still delivers reliable
person detection at retail crowd densities. ByteTrack assigns stable track IDs
across frames using motion prediction, which is the foundation everything else
— zone detection, dwell timing, entry/exit counting — depends on.

YOLOv9 and RT-DETR offer marginally better accuracy but are significantly
heavier. For a CPU-based pipeline processing 20-minute clips, YOLOv8n
completes in reasonable time without requiring a GPU. RT-DETR would have been
the right choice for a production GPU-backed deployment.

MediaPipe was ruled out because its person detection is optimised for
close-range single-person use cases, not wide-angle retail CCTV.

**Supported by** `pipeline/detect.py`

---

## 2. Event-Driven Architecture

**Options considered**
- Compute metrics directly inside the detection pipeline
- Emit structured events, ingest separately (chosen)

**Decision**
Emit structured events from the detection layer and ingest them into a
separate API layer for analytics.

**Reasoning**
Keeping the CV pipeline and the analytics layer decoupled means each can
evolve independently. Adding a new metric (e.g. dwell variance by time of
day) requires only a new query against the events table — no changes to
detection code. It also makes the system testable in isolation: the API can
be fully tested with synthetic events without needing any video.

The alternative — computing metrics inside the pipeline — would tightly couple
the business logic to the computer-vision code and make both harder to change
and test.

**Supported by** `pipeline/emit.py`, `app/routers/ingestion.py`

---

## 3. Storage: FastAPI + SQLite

**Options considered**
- FastAPI + SQLite (chosen)
- FastAPI + PostgreSQL
- FastAPI + Redis (for session state)

**Decision**
Use FastAPI with SQLite via SQLAlchemy Core.

**Reasoning**
SQLite requires no separate process, no connection credentials, and works
identically inside Docker as it does locally. For a single-store challenge
workload (thousands of events per session, not millions), SQLite is more than
sufficient.

PostgreSQL would be the right choice if this scaled to 40 live stores with
concurrent writers. Redis was considered for session state but adds
operational overhead with no benefit at this scale — session-based
persistence using SQLite handles idempotency cleanly without an additional
service.

SQLAlchemy Core was chosen over the ORM to keep queries explicit and
readable during code review.

**Supported by** `app/database.py`, `app/routers/`

---

## 4. Dashboard: Streamlit

**Options considered**
- Streamlit (chosen)
- React + Recharts
- Terminal dashboard (rich/curses)

**Decision**
Use Streamlit for the live dashboard.

**Reasoning**
Streamlit delivers a working web UI in a single Python file, deploys
trivially in Docker, and has built-in charting. A React frontend would take
significantly longer to build and containerise, with no meaningful
improvement in the metrics it can display for this use case.

A terminal dashboard (rich/curses) was considered as the fastest option but
scores lower in the evaluation rubric, which explicitly rewards a web UI.
Streamlit gives the best score-to-effort ratio.

**Supported by** `dashboard/app.py`

---

## 5. Re-entry Tracking: State-Based Approach

**Options considered**
- Appearance embedding (OSNet / torchreid)
- BGR histogram similarity
- State-based re-entry via entry/exit state transitions (chosen)

**Decision**
Use entry/exit state transitions and prior exit history to identify re-entry
events within a single camera stream, rather than appearance-based matching.

**Reasoning**
The challenge clips are short (20 minutes) and single-camera focused. Track
state transitions — detecting when a track crosses the entry threshold after
a prior exit has been recorded — provide a simpler and more explainable
solution than appearance embeddings while still supporting all required
re-entry analytics.

Appearance-based re-ID (OSNet, BGR histograms) was considered but introduces
a dependency on image similarity thresholds that are hard to tune without
labelled data. For the challenge scope, state-based tracking is robust,
requires no training data, and is straightforward to explain during follow-up
questions.

**Supported by** `pipeline/tracker.py`

---

## 6. Staff Detection: Spatial Clustering on Traversal Patterns

**Options considered**
- Uniform colour classifier (trained)
- Duration threshold (> 1 hour)
- Spatial clustering on repeated traversal patterns (chosen)

**Decision**
Detect staff by identifying tracks that repeatedly traverse the same
operational areas — a pattern that distinguishes staff movement from customer
browsing behaviour.

**Reasoning**
Staff frequently move between fixed operational zones (stockroom, billing
counter, entrance) in repetitive patterns. A clustering approach on traversal
paths is robust to tracker ID changes between sessions and does not require
labelled training data, which is unavailable.

A trained uniform colour classifier would require annotated staff images we
do not have. A simple duration threshold (> 1 hour) was rejected because
clips are only 20 minutes — no track would exceed that threshold regardless
of whether they are staff or customer.

**Supported by** `pipeline/tracker.py` (staff classification logic)

---

## 7. Entry/Exit Confirmation: Stable Side Confirmation

**Options considered**
- Single-frame threshold crossing
- Multi-frame consecutive side confirmation (chosen)

**Decision**
Require multiple consecutive frames where a track is observed on the same
side of the entry line before confirming a crossing event.

**Reasoning**
Tracks near the entry threshold oscillate slightly due to bounding-box
jitter, pedestrians pausing at the door, and partial occlusion. A
single-frame crossing check would emit spurious ENTRY and EXIT events for
anyone standing near the door.

Requiring several consecutive frames on the new side before emitting the
event eliminates this noise at the cost of a small latency — a fraction of a
second at 15fps — which is acceptable for retail analytics.

**Supported by** `pipeline/tracker.py`

---

## 8. Entry/Exit: Cooldown After Crossing

**Options considered**
- No cooldown (emit on every confirmed crossing)
- Frame-based cooldown after each confirmed crossing (chosen)

**Decision**
Apply a cooldown window after each confirmed crossing before the same track
can trigger another crossing event.

**Reasoning**
Even with stable-side confirmation, a track that oscillates across the
threshold in quick succession (e.g. someone stepping in and immediately back
out) can generate multiple ENTRY/EXIT pairs for a single physical action.
A per-track cooldown prevents these duplicate events without discarding
genuine re-entries, which happen minutes later and fall well outside the
cooldown window.

**Supported by** `pipeline/tracker.py`

---

## 9. Zone Detection: Polygon-Based Zones

**Options considered**
- Rectangular bounding boxes
- Polygon zones loaded from store_layout.json (chosen)

**Decision**
Use polygon-based zone definitions rather than axis-aligned rectangles.

**Reasoning**
Retail store fixtures — gondolas, display islands, promotional stands —
rarely align with rectangular grid boundaries. Polygon zones allow the
store_layout.json to model the actual physical footprint of each zone
accurately, reducing false ZONE_ENTER events for customers passing near
but not entering a zone.

The implementation uses a standard ray-casting point-in-polygon test applied
to the centroid of each bounding box, which is both efficient and
well-understood.

**Supported by** `pipeline/tracker.py`

---

## 10. Dwell Measurement: Periodic Dwell Events

**Options considered**
- Emit dwell only on zone exit (single event per visit)
- Emit periodic dwell events every N seconds (chosen)

**Decision**
Emit a `ZONE_DWELL` event every 30 seconds of continuous zone presence,
in addition to the `ZONE_EXIT` event.

**Reasoning**
A single dwell measurement on zone exit is lost if a customer is still in a
zone when the clip ends — common at the billing counter. Periodic events
provide a running record of engagement that survives clip boundaries and
give the analytics layer richer signal: a customer who dwells for 3 minutes
in skincare shows different intent than one who dwells for 30 seconds.

A 30-second interval was selected as a balance between event volume and
behavioural fidelity.

**Supported by** `pipeline/tracker.py` → `DWELL_EMIT_INTERVAL_SEC = 30`

---

## 11. Checkout Measurement: Billing Zone Modelling

**Options considered**
- Infer purchase intent from general floor proximity to checkout
- Model billing as a dedicated zone with explicit event types (chosen)

**Decision**
Model billing activity as a named zone with dedicated event types:
`BILLING_QUEUE_JOIN`, `BILLING_QUEUE_ABANDON`, and `queue_depth` metadata.

**Reasoning**
Queue joins, abandons, and wait time near checkout are the most direct
observable signals for purchase intent and conversion rate. By giving billing
its own event types rather than treating it as another zone visit, the API
layer can compute conversion rate, abandonment rate, and queue depth
independently without cross-referencing unrelated zone events.

`queue_depth` is populated in the event metadata from the count of
simultaneous tracks in the billing polygon at the time of the join event,
giving the anomaly detector a concrete signal for queue spike detection.

**Supported by** `pipeline/tracker.py`

---

## 12. Cross-Camera Re-identification: Deferred

**Decision**
Cross-camera visitor deduplication was not implemented in this version.

**Reasoning**
Accurate cross-camera identity resolution requires a dedicated Re-ID pipeline
— typically a deep embedding model trained to match appearances across
different camera perspectives. Implementing this correctly within a 48-hour
window would risk producing a system that silently mis-identifies visitors and
corrupts the conversion rate metric, which is worse than not implementing it
at all.

The current implementation treats each camera independently.
`deduplicate_cross_camera()` suppresses exact duplicate events — same
visitor_id, same event type, same 1-minute window — that arise from camera
overlap at the entry threshold. This is sufficient for the challenge dataset
where camera overlap is limited to the entry area.

If this system were extended to production, cross-camera Re-ID would be the
highest-priority improvement.

**Supported by** `pipeline/run_pipeline.py` → `deduplicate_cross_camera()`

---

## 13. Event Identity: UUID per Event

**Decision**
Assign a UUIDv4 to every emitted event as its `event_id`.

**Reasoning**
A globally unique event ID enables idempotent ingestion: the same event can
be submitted multiple times (e.g. on pipeline retry or clip replay) without
creating duplicates. The ingest endpoint uses `INSERT OR IGNORE` keyed on
`event_id`, so replaying a full JSONL file is always safe.

Without stable event IDs, any retry or replay would require the API to guess
whether an incoming event is a duplicate — which is fragile and untestable.

**Supported by** `pipeline/emit.py`, `app/routers/ingestion.py`

---

## 14. Known Limitations

| Limitation | Impact | Mitigation |
|---|---|---|
| No deep appearance Re-ID | Re-entry accuracy degrades if tracker ID changes between sessions | State-based tracking handles the common case |
| Staff detection requires repetitive traversal patterns | New staff on their first shift may not be detected | Acceptable for steady-state store operation |
| POS correlation is time-window only | Conversion rate is an estimate, not exact | Inherent data limitation — no customer ID in POS data |
| Single-store SQLite | Would not scale beyond ~5 concurrent stores | Documented upgrade path to PostgreSQL |
| Cross-camera deduplication is shallow | Visitors in camera overlap zones may be double-counted | Entry camera is the authoritative count source |
