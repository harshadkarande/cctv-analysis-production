"""
pipeline/emit.py
================
Shared event emitter — produces JSON events matching the required
output schema exactly.  All camera scripts import this:

    from pipeline.emit import Emitter

Every event is written to events/<camera_id>.jsonl as newline-delimited JSON.
"""

import json
import uuid
import datetime
from pathlib import Path

# ─────────────────────────────────────────────────────
# EVENT TYPE CONSTANTS
# ─────────────────────────────────────────────────────
EVENT_ENTRY                  = "ENTRY"
EVENT_EXIT                   = "EXIT"
EVENT_REENTRY                = "REENTRY"
EVENT_ZONE_ENTER             = "ZONE_ENTER"
EVENT_ZONE_EXIT              = "ZONE_EXIT"
EVENT_ZONE_DWELL             = "ZONE_DWELL"
EVENT_BILLING_QUEUE_JOIN     = "BILLING_QUEUE_JOIN"
EVENT_BILLING_QUEUE_ABANDON  = "BILLING_QUEUE_ABANDON"


class Emitter:
    """
    One instance per camera script.

    Parameters
    ----------
    store_id    : e.g. "STORE_BLR_002"
    camera_id   : e.g. "CAM_ENTRY_01"
    output_dir  : folder where JSONL is written (default: "events/")
    clip_start  : ISO-8601 string for video start time; defaults to now
    fps         : video FPS used to convert frame_num → ISO timestamp
    """

    def __init__(
        self,
        store_id:   str,
        camera_id:  str,
        output_dir: str   = "events",
        clip_start: str   = None,
        fps:        float = 25.0,
    ):
        self.store_id  = store_id
        self.camera_id = camera_id
        self.fps       = fps

        self.clip_start = (
            datetime.datetime.fromisoformat(clip_start)
            if clip_start
            else datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        )

        # track_id → "VIS_xxxxxxxx"
        self._visitors:    dict[int, str] = {}
        # visitor_id → session sequence counter
        self._session_seq: dict[str, int] = {}

        Path(output_dir).mkdir(parents=True, exist_ok=True)
        out_path = Path(output_dir) / f"events_{camera_id}.jsonl"
        self._fh = open(out_path, "a", encoding="utf-8")
        print(f"[Emitter] {camera_id} → {out_path}")

    # ── VISITOR ID ────────────────────────────────────

    def get_visitor_id(self, track_id: int) -> str:
        if track_id not in self._visitors:
            self._visitors[track_id] = "VIS_" + uuid.uuid4().hex[:8].upper()
        return self._visitors[track_id]

    def reset_visitor_id(self, track_id: int) -> str:
        """Assign a fresh UUID to the track (used on REENTRY)."""
        vid = "VIS_" + uuid.uuid4().hex[:8].upper()
        self._visitors[track_id] = vid
        return vid

    def _next_seq(self, visitor_id: str) -> int:
        n = self._session_seq.get(visitor_id, 0) + 1
        self._session_seq[visitor_id] = n
        return n

    # ── TIMESTAMP ─────────────────────────────────────

    def _ts(self, frame_num: int) -> str:
        offset = frame_num / self.fps
        ts     = self.clip_start + datetime.timedelta(seconds=offset)
        return ts.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    # ── CORE BUILD + EMIT ─────────────────────────────

    def _build(
        self,
        track_id:    int,
        event_type:  str,
        frame_num:   int,
        confidence:  float,
        zone_id:     str  = None,
        dwell_ms:    int  = 0,
        is_staff:    bool = False,
        queue_depth: int  = None,
        sku_zone:    str  = None,
    ) -> dict:
        visitor_id = self.get_visitor_id(track_id)
        seq        = self._next_seq(visitor_id)
        return {
            "event_id":   str(uuid.uuid4()),
            "store_id":   self.store_id,
            "camera_id":  self.camera_id,
            "visitor_id": visitor_id,
            "event_type": event_type,
            "timestamp":  self._ts(frame_num),
            "zone_id":    zone_id,
            "dwell_ms":   dwell_ms,
            "is_staff":   is_staff,
            "confidence": round(float(confidence), 4),
            "metadata": {
                "queue_depth": queue_depth,
                "sku_zone":    sku_zone,
                "session_seq": seq,
            },
            "session_seq": seq,
        }

    def _emit(self, event: dict) -> dict:
        self._fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._fh.flush()
        return event

    # ── PUBLIC EMIT METHODS ───────────────────────────

    def emit_entry(self, track_id, confidence, frame_num, is_staff=False):
        return self._emit(self._build(track_id, EVENT_ENTRY, frame_num,
                                      confidence, is_staff=is_staff))

    def emit_exit(self, track_id, confidence, frame_num, is_staff=False):
        return self._emit(self._build(track_id, EVENT_EXIT, frame_num,
                                      confidence, is_staff=is_staff))

    def emit_reentry(self, track_id, confidence, frame_num):
        self.reset_visitor_id(track_id)   # fresh session
        return self._emit(self._build(track_id, EVENT_REENTRY, frame_num,
                                      confidence))

    def emit_zone_enter(self, track_id, zone_id, confidence, frame_num,
                        is_staff=False, sku_zone=None):
        return self._emit(self._build(track_id, EVENT_ZONE_ENTER, frame_num,
                                      confidence, zone_id=zone_id,
                                      is_staff=is_staff, sku_zone=sku_zone))

    def emit_zone_exit(self, track_id, zone_id, confidence, frame_num,
                       dwell_ms=0, is_staff=False, sku_zone=None):
        return self._emit(self._build(track_id, EVENT_ZONE_EXIT, frame_num,
                                      confidence, zone_id=zone_id,
                                      dwell_ms=dwell_ms, is_staff=is_staff,
                                      sku_zone=sku_zone))

    def emit_zone_dwell(self, track_id, zone_id, confidence, frame_num,
                        dwell_ms=0, is_staff=False, sku_zone=None):
        return self._emit(self._build(track_id, EVENT_ZONE_DWELL, frame_num,
                                      confidence, zone_id=zone_id,
                                      dwell_ms=dwell_ms, is_staff=is_staff,
                                      sku_zone=sku_zone))

    def emit_billing_join(self, track_id, confidence, frame_num, queue_depth=0):
        return self._emit(self._build(track_id, EVENT_BILLING_QUEUE_JOIN,
                                      frame_num, confidence,
                                      zone_id="BILLING",
                                      queue_depth=queue_depth))

    def emit_billing_abandon(self, track_id, confidence, frame_num,
                             queue_depth=0, dwell_ms=0):
        return self._emit(self._build(track_id, EVENT_BILLING_QUEUE_ABANDON,
                                      frame_num, confidence,
                                      zone_id="BILLING",
                                      queue_depth=queue_depth,
                                      dwell_ms=dwell_ms))

    def close(self):
        self._fh.close()
        print(f"[Emitter] {self.camera_id} closed.")