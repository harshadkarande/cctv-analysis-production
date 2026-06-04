"""
app/models.py
=============
Pydantic models for:
  1. Inbound event validation  (StoreEvent)
  2. API response shapes       (MetricsResponse, FunnelResponse, etc.)
"""

from __future__ import annotations
from pydantic import BaseModel, Field, field_validator
from typing import Optional, Literal, List
import uuid


# ══════════════════════════════════════════════════════════════════════
# EVENT SCHEMA  (must match pipeline/emit.py exactly)
# ══════════════════════════════════════════════════════════════════════

EventType = Literal[
    "ENTRY",
    "EXIT",
    "REENTRY",
    "ZONE_ENTER",
    "ZONE_EXIT",
    "ZONE_DWELL",
    "BILLING_QUEUE_JOIN",
    "BILLING_QUEUE_ABANDON",
]


class EventMetadata(BaseModel):
    queue_depth: Optional[int]  = None
    sku_zone:    Optional[str]  = None
    session_seq: Optional[int]  = None


class StoreEvent(BaseModel):
    """Schema-compliant event emitted by the detection pipeline."""
    event_id:    str       = Field(default_factory=lambda: str(uuid.uuid4()))
    store_id:    str
    camera_id:   str
    visitor_id:  str
    event_type:  EventType
    timestamp:   str       # ISO-8601 UTC
    zone_id:     Optional[str]  = None
    dwell_ms:    int       = 0
    is_staff:    bool      = False
    confidence:  float
    metadata:    EventMetadata = Field(default_factory=EventMetadata)
    session_seq: int       = 0

    @field_validator("confidence")
    @classmethod
    def clamp_confidence(cls, v):
        return round(max(0.0, min(1.0, float(v))), 4)

    @field_validator("dwell_ms")
    @classmethod
    def non_negative_dwell(cls, v):
        return max(0, int(v))


# ══════════════════════════════════════════════════════════════════════
# INGESTION RESPONSE
# ══════════════════════════════════════════════════════════════════════

class IngestError(BaseModel):
    index:   int
    event_id: Optional[str] = None
    reason:  str


class IngestResponse(BaseModel):
    accepted:   int
    duplicates: int
    rejected:   int
    errors:     List[IngestError] = []


# ══════════════════════════════════════════════════════════════════════
# METRICS RESPONSE
# ══════════════════════════════════════════════════════════════════════

class ZoneDwell(BaseModel):
    zone_id:      str
    avg_dwell_ms: float
    visit_count:  int


class MetricsResponse(BaseModel):
    store_id:          str
    as_of:             str          # ISO-8601 UTC of computation
    window:            str          # e.g. "today"
    unique_visitors:   int
    conversion_rate:   float        # 0.0 – 1.0
    conversion_source: str          # "pos_correlation" | "billing_proxy"
    avg_dwell_per_zone: List[ZoneDwell]
    queue_depth:       int
    abandonment_rate:  float        # 0.0 – 1.0


# ══════════════════════════════════════════════════════════════════════
# FUNNEL RESPONSE
# ══════════════════════════════════════════════════════════════════════

class FunnelStage(BaseModel):
    stage:       str
    visitors:    int
    drop_off_pct: float   # % who dropped off before this stage


class FunnelResponse(BaseModel):
    store_id: str
    as_of:    str
    window:   str
    stages:   List[FunnelStage]


# ══════════════════════════════════════════════════════════════════════
# HEATMAP RESPONSE
# ══════════════════════════════════════════════════════════════════════

class ZoneHeat(BaseModel):
    zone_id:          str
    visit_count:      int
    avg_dwell_ms:     float
    normalised_score: float        # 0 – 100
    sku_zone:         Optional[str] = None


class HeatmapResponse(BaseModel):
    store_id:         str
    as_of:            str
    window:           str
    data_confidence:  bool         # False when < 20 sessions in window
    zones:            List[ZoneHeat]


# ══════════════════════════════════════════════════════════════════════
# ANOMALIES RESPONSE
# ══════════════════════════════════════════════════════════════════════

SeverityLevel = Literal["INFO", "WARN", "CRITICAL"]


class Anomaly(BaseModel):
    anomaly_type:     str
    severity:         SeverityLevel
    description:      str
    suggested_action: str
    detected_at:      str          # ISO-8601 UTC
    metadata:         dict = {}


class AnomaliesResponse(BaseModel):
    store_id:  str
    as_of:     str
    anomalies: List[Anomaly]


# ══════════════════════════════════════════════════════════════════════
# HEALTH RESPONSE
# ══════════════════════════════════════════════════════════════════════

class StoreHealth(BaseModel):
    store_id:      str
    last_event_at: Optional[str]   # ISO-8601 UTC of last ingested event
    lag_seconds:   Optional[float]
    status:        Literal["OK", "STALE_FEED", "NO_DATA"]


class HealthResponse(BaseModel):
    status:        Literal["OK", "DEGRADED"]
    checked_at:    str
    total_events:  int
    stores:        List[StoreHealth]