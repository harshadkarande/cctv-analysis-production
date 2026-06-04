"""
pipeline/detect.py
==================
Unified detection script for all camera types.

Run ONE camera at a time with --mode:

  Entry/Exit threshold (CAM 1):
    python pipeline/detect.py --mode entry \\
        --video cctv/CAM1.mp4 --camera-id CAM_ENTRY_01 --store-id STORE_BLR_002

  Zone floor coverage (CAM 2 or CAM 3):
    python pipeline/detect.py --mode zone \\
        --video cctv/CAM2.mp4 --camera-id CAM_ZONE_02 --store-id STORE_BLR_002

    python pipeline/detect.py --mode zone \\
        --video cctv/CAM3.mp4 --camera-id CAM_ZONE_03 --store-id STORE_BLR_002

  Billing counter (CAM 4):
    python pipeline/detect.py --mode billing \\
        --video cctv/CAM4.mp4 --camera-id CAM_BILLING_04 --store-id STORE_BLR_002

Output:
  events/events_<camera_id>.jsonl   ← one file per camera, schema-compliant
  output_<camera_id>.avi            ← annotated video (optional, skip with --no-video)

To skip the GUI window:
  python pipeline/detect.py ... --no-display

─────────────────────────────────────────────────────────────────────────
COORDINATE PICKER — run this once per camera to get real pixel coords:

  python - << 'EOF'
  import cv2
  cap = cv2.VideoCapture("cctv/CAM1.mp4")
  ret, frame = cap.read(); cap.release()
  def click(e,x,y,f,p):
      if e==cv2.EVENT_LBUTTONDOWN: print(f"({x},{y})")
  cv2.imshow("Pick", frame)
  cv2.setMouseCallback("Pick", click)
  cv2.waitKey(0); cv2.destroyAllWindows()
  EOF

Then paste coordinates into the config sections below.
─────────────────────────────────────────────────────────────────────────
"""

import argparse
import sys
import os

# Allow running from project root: python pipeline/detect.py
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np
from collections import defaultdict

from pipeline.tracker import Tracker
from pipeline.emit    import Emitter


# ═══════════════════════════════════════════════════════════════════════
# GLOBAL CONFIG
# ═══════════════════════════════════════════════════════════════════════

MIN_BOX_AREA    = 12000
DISPLAY_WIDTH   = 960
DISPLAY_HEIGHT  = 540
STAFF_THRESHOLD = 15        # crossings before auto-staff
STAFF_RADIUS    = 120       # px — same-person cluster radius


# ═══════════════════════════════════════════════════════════════════════
# ENTRY / EXIT  — line-crossing detection
# ═══════════════════════════════════════════════════════════════════════

# ─────────────────────────────────────────────────────
# UPDATE THESE WITH YOUR CAMERA'S ACTUAL PIXEL COORDS
# Use the coordinate picker script above.
# ─────────────────────────────────────────────────────
ENTRY_LINE_START = np.array([306, 674])    # top of entry threshold line
ENTRY_LINE_END   = np.array([669, 627])    # bottom of entry threshold line

HISTORY_LEN    = 8
CONFIRM_FRAMES = 5

def get_side(point: tuple, line_start, line_end) -> int:
    """
    Returns +1 if point is on the "inside" side of the line,
    -1 if on the "outside" side.
    Sign convention: inside = store interior, outside = pavement.
    """
    dx = int(line_end[0])   - int(line_start[0])
    dy = int(line_end[1])   - int(line_start[1])
    px = point[0]           - int(line_start[0])
    py = point[1]           - int(line_start[1])
    cross = dx * py - dy * px
    return 1 if cross >= 0 else -1


def smooth_side(history: list) -> int | None:
    """Return side only when the last CONFIRM_FRAMES readings all agree."""
    if len(history) < CONFIRM_FRAMES:
        return None
    recent = history[-CONFIRM_FRAMES:]
    if all(s == recent[0] for s in recent):
        return recent[0]
    return None


def run_entry(cap, tracker: Tracker, emitter: Emitter, fps: int,
              output_path: str, no_display: bool, no_video: bool):
    """Entry / exit line-crossing mode (CAM 1)."""

    width  = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    out = None
    if not no_video:
        fourcc = cv2.VideoWriter_fourcc(*'XVID')
        out    = cv2.VideoWriter(output_path, fourcc, fps, (width, height))

    entry_count = 0
    exit_count  = 0

    # Per-track state (same logic as store_counter_v3.py)
    track_side_history:   dict[int, list] = defaultdict(list)
    track_confirmed_side: dict[int, int]  = {}
    track_state:          dict[int, str]  = {}
    track_labels:         dict[int, str]  = {}

    # Re-entry tracking: track_ids that previously got an EXIT event
    exited_ids: set[int] = set()

    # Cooldown: last frame a crossing was confirmed per track
    last_cross_frame: dict[int, int] = {}

    frame_num = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        frame_num += 1

        detections = tracker.update(frame)

        # Draw crossing line
        cv2.line(frame, tuple(ENTRY_LINE_START), tuple(ENTRY_LINE_END),
                 (0, 0, 255), 3)
        mid_x = (int(ENTRY_LINE_START[0]) + int(ENTRY_LINE_END[0])) // 2
        mid_y = (int(ENTRY_LINE_START[1]) + int(ENTRY_LINE_END[1])) // 2
        cv2.putText(frame, "ENTRY", (mid_x - 100, mid_y - 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        cv2.putText(frame, "EXIT",  (mid_x + 40,  mid_y + 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 100, 255), 2)

        labels = []

        if detections.tracker_id is not None:
            for i, track_id in enumerate(detections.tracker_id):
                track_id = int(track_id)
                fx, fy   = tracker.foot_point(detections.xyxy[i])
                conf     = float(detections.confidence[i]) \
                           if detections.confidence is not None else 0.9

                current_side = get_side((fx, fy), ENTRY_LINE_START, ENTRY_LINE_END)

                history = track_side_history[track_id]
                history.append(current_side)
                if len(history) > HISTORY_LEN:
                    history.pop(0)

                stable_side = smooth_side(history)

                # Already confirmed staff — draw orange, skip counting
                if tracker.is_staff(track_id):
                    x1, y1, x2, y2 = detections.xyxy[i]
                    cv2.rectangle(frame,
                                  (int(x1), int(y1)), (int(x2), int(y2)),
                                  (0, 165, 255), 3)
                    cv2.putText(frame, f"STAFF {track_id}",
                                (int(x1), int(y1) - 10),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 165, 255), 2)
                    labels.append(f"STAFF {track_id}")
                    if stable_side is not None:
                        track_confirmed_side[track_id] = stable_side
                    continue

                # Initialise confirmed side on first stable reading
                if track_id not in track_confirmed_side:
                    if stable_side is not None:
                        track_confirmed_side[track_id] = stable_side
                        track_state[track_id] = (
                            "inside" if stable_side == 1 else "outside"
                        )
                else:
                    prev_side  = track_confirmed_side[track_id]

                    if stable_side is not None and stable_side != prev_side:

                        # Cooldown: reject crossing if last one was < 25 frames ago
                        last_cross = last_cross_frame.get(track_id, -999)
                        if frame_num - last_cross <= 25:
                            track_confirmed_side[track_id] = stable_side
                            continue

                        # Record crossing for staff auto-detection
                        just_staff = tracker.record_crossing(track_id, fx, fy)

                        if just_staff or tracker.is_staff(track_id):
                            print(f"[Frame {frame_num}] AUTO_STAFF ID:{track_id}")

                        else:
                            # outside(-1) → inside(+1) = ENTRY
                            if prev_side == -1 and stable_side == 1:
                                if track_state.get(track_id) != "inside":
                                    entry_count += 1
                                    track_state[track_id] = "inside"
                                    last_cross_frame[track_id] = frame_num
                                    track_labels[track_id] = f"ID {track_id} [ENTRY]"

                                    # Check for REENTRY
                                    if track_id in exited_ids:
                                        emitter.emit_reentry(track_id, conf, frame_num)
                                        print(f"[Frame {frame_num}] REENTRY   ID:{track_id}")
                                    else:
                                        emitter.emit_entry(track_id, conf, frame_num)
                                        print(f"[Frame {frame_num}] ENTRY     ID:{track_id} | Total:{entry_count}")

                            # inside(+1) → outside(-1) = EXIT
                            elif prev_side == 1 and stable_side == -1:
                                if track_state.get(track_id) != "outside":
                                    exit_count += 1
                                    exited_ids.add(track_id)
                                    track_state[track_id] = "outside"
                                    last_cross_frame[track_id] = frame_num
                                    track_labels[track_id] = f"ID {track_id} [EXIT]"
                                    emitter.emit_exit(track_id, conf, frame_num)
                                    print(f"[Frame {frame_num}] EXIT      ID:{track_id} | Total:{exit_count}")

                        track_confirmed_side[track_id] = stable_side

                label = track_labels.get(track_id, f"ID {track_id}")
                labels.append(label)

                cv2.circle(frame, (fx, fy), 5, (0, 255, 0), -1)

        # Annotate
        frame = tracker.annotate(frame, detections, labels)

        # Staff progress arcs
        tracker.draw_staff_progress(frame, STAFF_THRESHOLD)

        # HUD
        _draw_hud(frame, [
            (f"Occupancy : {max(entry_count - exit_count, 0)}", (0, 255, 0)),
            (f"Entries   : {entry_count}",                       (0, 255, 100)),
            (f"Exits     : {exit_count}",                        (0, 150, 255)),
            (f"Staff IDs : {len(tracker.staff_ids)}",            (0, 165, 255)),
            (f"Staff prog: {tracker.max_cluster_count}/{STAFF_THRESHOLD}",
             (200, 200, 0)),
        ])

        if out:
            out.write(frame)
        if not no_display:
            display = cv2.resize(frame, (DISPLAY_WIDTH, DISPLAY_HEIGHT))
            cv2.imshow("Entry/Exit Detection", display)
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break

    _finish(cap, out, emitter)

    print(f"\n── Entry/Exit Summary ──")
    print(f"Entries  : {entry_count}")
    print(f"Exits    : {exit_count}")
    print(f"Occupancy: {max(entry_count - exit_count, 0)}")
    print(f"Staff IDs: {sorted(tracker.staff_ids)}")


# ═══════════════════════════════════════════════════════════════════════
# ZONE DETECTION — polygon-based zone enter/exit/dwell
# ═══════════════════════════════════════════════════════════════════════

DWELL_EMIT_INTERVAL_SEC = 30   # emit ZONE_DWELL every 30s of continuous stay

# ─────────────────────────────────────────────────────
# ZONE DEFINITIONS — real pixel coordinates collected from CAM 2/3 frames.
#
# Format: "ZONE_NAME": np.array([(x1,y1),(x2,y2),(x3,y3),(x4,y4)], dtype=np.int32)
# To add CENTER_DISPLAY: uncomment the block below and fill in coordinates.
# ─────────────────────────────────────────────────────
ZONES = {
    # ── CAM2 / CAM3 shelf zones — real pixel coordinates ─────────────────
    "LEFT_SHELF": np.array([
        ( 62, 1072),
        (461, 704),
        (378, 133),
        (9,  392),
    ], dtype=np.int32),

    "RIGHT_SHELF": np.array([
        (404,   634),
        (861, 1073),
        (861,1034),
        (959,448),
        (501,46),
    ], dtype=np.int32),

    # Optional — uncomment and add coordinates once CENTER_DISPLAY
    # is confirmed visible in CAM2:
    # "CENTER_DISPLAY": np.array([
    #     (x1, y1), (x2, y2), (x3, y3), (x4, y4),
    # ], dtype=np.int32),
}

ZONE_COLORS = {
    "LEFT_SHELF":     (100, 200, 100),   # green
    "RIGHT_SHELF":    (100, 100, 200),   # blue
    "CENTER_DISPLAY": (200, 200, 100),   # yellow — reserved for when it's added
}

SKU_ZONE_MAP = {
    "LEFT_SHELF":     "SHELF",
    "RIGHT_SHELF":    "SHELF",
    "CENTER_DISPLAY": "DISPLAY",
}


def run_zone(cap, tracker: Tracker, emitter: Emitter, fps: int,
             output_path: str, no_display: bool, no_video: bool):
    """Zone enter / exit / dwell mode (CAM 2 & CAM 3)."""

    width  = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    out = None
    if not no_video:
        fourcc = cv2.VideoWriter_fourcc(*'XVID')
        out    = cv2.VideoWriter(output_path, fourcc, fps, (width, height))

    # Per-track zone state
    track_zones:           dict[int, set]  = defaultdict(set)
    track_zone_entry_frame:dict[int, dict] = defaultdict(dict)
    track_dwell_last_emit: dict[int, dict] = defaultdict(dict)

    DWELL_FRAMES = int(DWELL_EMIT_INTERVAL_SEC * fps)
    frame_num = 0

    def f2ms(frames): return int(frames / fps * 1000)

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        frame_num += 1

        detections = tracker.update(frame)

        # Draw all zone overlays
        for zone_name, poly in ZONES.items():
            color   = ZONE_COLORS.get(zone_name, (200, 200, 200))
            overlay = frame.copy()
            cv2.fillPoly(overlay, [poly], color)
            frame = cv2.addWeighted(overlay, 0.15, frame, 0.85, 0)
            cv2.polylines(frame, [poly], True, color, 2)
            cx = int(poly[:, 0].mean())
            cy = int(poly[:, 1].mean())
            cv2.putText(frame, zone_name, (cx - 30, cy),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)

        labels = []

        if detections.tracker_id is not None:
            for i, track_id in enumerate(detections.tracker_id):
                track_id = int(track_id)
                fx, fy   = tracker.foot_point(detections.xyxy[i])
                conf     = float(detections.confidence[i]) \
                           if detections.confidence is not None else 0.9

                if tracker.is_staff(track_id):
                    x1, y1, x2, y2 = detections.xyxy[i]
                    cv2.rectangle(frame,
                                  (int(x1), int(y1)), (int(x2), int(y2)),
                                  (0, 165, 255), 3)
                    cv2.putText(frame, f"STAFF {track_id}",
                                (int(x1), int(y1) - 10),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 165, 255), 2)
                    labels.append(f"STAFF {track_id}")
                    continue

                current_zones = {
                    z for z, poly in ZONES.items()
                    if tracker.inside_zone((fx, fy), poly)
                }
                prev_zones = track_zones[track_id]

                # ZONE ENTER
                for z in current_zones - prev_zones:
                    track_zone_entry_frame[track_id][z] = frame_num
                    track_dwell_last_emit[track_id][z]  = frame_num
                    tracker.record_crossing(track_id, fx, fy)
                    if not tracker.is_staff(track_id):
                        emitter.emit_zone_enter(
                            track_id, z, conf, frame_num,
                            sku_zone=SKU_ZONE_MAP.get(z)
                        )
                        print(f"[Frame {frame_num}] ZONE_ENTER  ID:{track_id} → {z}")

                # ZONE EXIT
                for z in prev_zones - current_zones:
                    entry_f  = track_zone_entry_frame[track_id].pop(z, frame_num)
                    dwell_ms = f2ms(frame_num - entry_f)
                    track_dwell_last_emit[track_id].pop(z, None)
                    if not tracker.is_staff(track_id):
                        emitter.emit_zone_exit(
                            track_id, z, conf, frame_num,
                            dwell_ms=dwell_ms,
                            sku_zone=SKU_ZONE_MAP.get(z)
                        )
                        print(f"[Frame {frame_num}] ZONE_EXIT   ID:{track_id} ← {z}  dwell:{dwell_ms}ms")

                # ZONE DWELL (every 30s)
                for z in current_zones:
                    last = track_dwell_last_emit[track_id].get(z, frame_num)
                    if frame_num - last >= DWELL_FRAMES:
                        entry_f  = track_zone_entry_frame[track_id].get(z, frame_num)
                        dwell_ms = f2ms(frame_num - entry_f)
                        if not tracker.is_staff(track_id):
                            emitter.emit_zone_dwell(
                                track_id, z, conf, frame_num,
                                dwell_ms=dwell_ms,
                                sku_zone=SKU_ZONE_MAP.get(z)
                            )
                            print(f"[Frame {frame_num}] ZONE_DWELL  ID:{track_id} in {z}  dwell:{dwell_ms}ms")
                        track_dwell_last_emit[track_id][z] = frame_num

                track_zones[track_id] = current_zones
                cv2.circle(frame, (fx, fy), 5, (0, 255, 0), -1)
                zone_label = ",".join(current_zones) if current_zones else "–"
                labels.append(f"ID {track_id} [{zone_label}]")

        frame = tracker.annotate(frame, detections, labels)

        _draw_hud(frame, [
            (f"Tracked: {len(detections.tracker_id) if detections.tracker_id is not None else 0}",
             (200, 0, 255)),
            (f"Staff  : {len(tracker.staff_ids)}", (0, 165, 255)),
        ])

        if out:
            out.write(frame)
        if not no_display:
            display = cv2.resize(frame, (DISPLAY_WIDTH, DISPLAY_HEIGHT))
            cv2.imshow("Zone Detection", display)
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break

    _finish(cap, out, emitter)
    print("\nZone detection complete.")


# ═══════════════════════════════════════════════════════════════════════
# BILLING QUEUE DETECTION
# ═══════════════════════════════════════════════════════════════════════

MIN_BILLING_STAY_SEC = 30      # < this → ABANDON
BILLING_DWELL_SEC    = 30      # ZONE_DWELL every 30s

# ─────────────────────────────────────────────────────
# CAM4 real pixel coordinates — collected from coordinate picker
# ─────────────────────────────────────────────────────
BILLING_ZONE = np.array([
    (351, 411),
    (638, 406),
    (701, 782),
    (330, 781),
], dtype=np.int32)

QUEUE_WAIT_ZONE = np.array([
    (348, 406),
    (644, 389),
    (633, 273),
    (353, 284),
], dtype=np.int32)


def run_billing(cap, tracker: Tracker, emitter: Emitter, fps: int,
                output_path: str, no_display: bool, no_video: bool):
    """Billing queue join / abandon / dwell mode (CAM 4)."""

    width  = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    out = None
    if not no_video:
        fourcc = cv2.VideoWriter_fourcc(*'XVID')
        out    = cv2.VideoWriter(output_path, fourcc, fps, (width, height))

    MIN_STAY_FRAMES   = int(MIN_BILLING_STAY_SEC * fps)
    DWELL_FRAMES      = int(BILLING_DWELL_SEC    * fps)

    billing_entry_frame: dict[int, int] = {}
    billing_dwell_last:  dict[int, int] = {}
    in_billing: set[int] = set()

    def f2ms(f): return int(f / fps * 1000)

    frame_num = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        frame_num += 1

        detections = tracker.update(frame)

        # Draw billing zone overlay
        ov = frame.copy()
        cv2.fillPoly(ov, [BILLING_ZONE], (200, 100, 50))
        frame = cv2.addWeighted(ov, 0.2, frame, 0.8, 0)
        cv2.polylines(frame, [BILLING_ZONE], True, (200, 100, 50), 3)
        cv2.putText(frame, "BILLING ZONE",
                    (BILLING_ZONE[0][0] + 10, BILLING_ZONE[0][1] + 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (200, 100, 50), 2)

        ov2 = frame.copy()
        cv2.fillPoly(ov2, [QUEUE_WAIT_ZONE], (0, 220, 220))
        frame = cv2.addWeighted(ov2, 0.15, frame, 0.85, 0)
        cv2.polylines(frame, [QUEUE_WAIT_ZONE], True, (0, 220, 220), 2)
        cv2.putText(frame, "QUEUE",
                    (QUEUE_WAIT_ZONE[0][0] + 10, QUEUE_WAIT_ZONE[0][1] + 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 220, 220), 2)

        labels       = []
        now_billing: set[int] = set()
        queue_depth  = 0

        if detections.tracker_id is not None:
            for i, track_id in enumerate(detections.tracker_id):
                track_id = int(track_id)
                fx, fy   = tracker.foot_point(detections.xyxy[i])
                conf     = float(detections.confidence[i]) \
                           if detections.confidence is not None else 0.9

                if tracker.is_staff(track_id):
                    x1, y1, x2, y2 = detections.xyxy[i]
                    cv2.rectangle(frame,
                                  (int(x1), int(y1)), (int(x2), int(y2)),
                                  (0, 165, 255), 3)
                    cv2.putText(frame, f"STAFF {track_id}",
                                (int(x1), int(y1) - 10),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 165, 255), 2)
                    labels.append(f"STAFF {track_id}")
                    continue

                if tracker.inside_zone((fx, fy), BILLING_ZONE):
                    now_billing.add(track_id)

                labels.append(f"ID {track_id}")
                cv2.circle(frame, (fx, fy), 5, (0, 255, 0), -1)

        # Live queue depth = non-staff people in billing zone
        queue_depth = len(now_billing)

        # Newly entered billing zone
        for tid in now_billing - in_billing:
            billing_entry_frame[tid] = frame_num
            billing_dwell_last[tid]  = frame_num
            tracker.record_crossing(tid, *_safe_foot(detections, tid, tracker))
            if not tracker.is_staff(tid):
                emitter.emit_billing_join(tid, 0.9, frame_num,
                                          queue_depth=queue_depth)
                print(f"[Frame {frame_num}] BILLING_JOIN    ID:{tid}  queue_depth:{queue_depth}")

        # Left billing zone
        for tid in in_billing - now_billing:
            entry_f  = billing_entry_frame.pop(tid, frame_num)
            dwell_ms = f2ms(frame_num - entry_f)
            billing_dwell_last.pop(tid, None)
            if tracker.is_staff(tid):
                continue
            if (frame_num - entry_f) < MIN_STAY_FRAMES:
                emitter.emit_billing_abandon(tid, 0.9, frame_num,
                                             queue_depth=queue_depth,
                                             dwell_ms=dwell_ms)
                print(f"[Frame {frame_num}] BILLING_ABANDON ID:{tid}  dwell:{dwell_ms}ms")
            else:
                print(f"[Frame {frame_num}] BILLING_COMPLETE ID:{tid}  dwell:{dwell_ms}ms ✓")

        # Dwell for people still in billing zone
        for tid in now_billing:
            if tracker.is_staff(tid):
                continue
            last = billing_dwell_last.get(tid, frame_num)
            if frame_num - last >= DWELL_FRAMES:
                entry_f  = billing_entry_frame.get(tid, frame_num)
                dwell_ms = f2ms(frame_num - entry_f)
                emitter.emit_zone_dwell(tid, "BILLING", 0.9, frame_num,
                                        dwell_ms=dwell_ms)
                billing_dwell_last[tid] = frame_num
                print(f"[Frame {frame_num}] ZONE_DWELL      ID:{tid}  dwell:{dwell_ms}ms")

        in_billing = now_billing

        frame = tracker.annotate(frame, detections, labels)

        _draw_hud(frame, [
            (f"Queue Depth : {queue_depth}",            (0, 220, 220)),
            (f"In Billing  : {len(now_billing)}",       (200, 100, 50)),
            (f"Staff IDs   : {len(tracker.staff_ids)}", (0, 165, 255)),
        ])

        if out:
            out.write(frame)
        if not no_display:
            display = cv2.resize(frame, (DISPLAY_WIDTH, DISPLAY_HEIGHT))
            cv2.imshow("Billing Detection", display)
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break

    _finish(cap, out, emitter)
    print("\nBilling detection complete.")


# ═══════════════════════════════════════════════════════════════════════
# SHARED UTILITIES
# ═══════════════════════════════════════════════════════════════════════

def _draw_hud(frame, lines: list):
    """Draw a semi-transparent black panel with text lines."""
    line_h = 35
    panel_h = 20 + line_h * len(lines)
    overlay = frame.copy()
    cv2.rectangle(overlay, (10, 10), (340, panel_h), (0, 0, 0), -1)
    frame[:] = cv2.addWeighted(overlay, 0.5, frame, 0.5, 0)
    for idx, (text, color) in enumerate(lines):
        cv2.putText(frame, text,
                    (20, 40 + idx * line_h),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.75, color, 2)


def _safe_foot(detections, tid, tracker) -> tuple:
    """Return foot point for track_id, or (0,0) if not in current frame."""
    if detections.tracker_id is None:
        return (0, 0)
    ids = list(detections.tracker_id)
    if tid in ids:
        idx = ids.index(tid)
        return tracker.foot_point(detections.xyxy[idx])
    return (0, 0)


def _finish(cap, out, emitter):
    cap.release()
    if out:
        out.release()
    emitter.close()
    cv2.destroyAllWindows()


# ═══════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="Purplle Store Intelligence — Detection Pipeline"
    )
    parser.add_argument("--mode",       required=True,
                        choices=["entry", "zone", "billing"],
                        help="Camera detection mode")
    parser.add_argument("--video",      required=True,
                        help="Path to input video clip")
    parser.add_argument("--camera-id",  required=True,
                        help="Camera identifier, e.g. CAM_ENTRY_01")
    parser.add_argument("--store-id",   default="STORE_BLR_002",
                        help="Store identifier from store_layout.json")
    parser.add_argument("--output-dir", default="events",
                        help="Folder for output JSONL files (default: events/)")
    parser.add_argument("--clip-start", default=None,
                        help="ISO-8601 datetime for clip start, e.g. 2026-03-03T14:00:00")
    parser.add_argument("--no-display", action="store_true",
                        help="Suppress OpenCV window (headless mode)")
    parser.add_argument("--no-video",   action="store_true",
                        help="Skip writing annotated output video")
    args = parser.parse_args()

    # ── Open video ────────────────────────────────────
    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        print(f"ERROR: Cannot open video: {args.video}")
        sys.exit(1)

    fps    = int(cap.get(cv2.CAP_PROP_FPS)) or 25
    width  = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    print(f"Video: {args.video}  [{width}x{height} @ {fps}fps]")

    # ── Build shared objects ──────────────────────────
    tracker = Tracker(
        min_box_area    = MIN_BOX_AREA,
        staff_threshold = STAFF_THRESHOLD,
        staff_radius    = STAFF_RADIUS,
    )
    emitter = Emitter(
        store_id    = args.store_id,
        camera_id   = args.camera_id,
        output_dir  = args.output_dir,
        clip_start  = args.clip_start,
        fps         = fps,
    )

    output_video = f"output_{args.camera_id}.avi"

    # ── Dispatch to mode handler ──────────────────────
    if args.mode == "entry":
        run_entry(cap, tracker, emitter, fps,
                  output_video, args.no_display, args.no_video)

    elif args.mode == "zone":
        run_zone(cap, tracker, emitter, fps,
                 output_video, args.no_display, args.no_video)

    elif args.mode == "billing":
        run_billing(cap, tracker, emitter, fps,
                    output_video, args.no_display, args.no_video)


if __name__ == "__main__":
     main()