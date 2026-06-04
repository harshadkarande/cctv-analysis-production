"""
pipeline/tracker.py
====================
Shared detection + tracking core used by all camera modes in detect.py.

Wraps:
  • YOLO (person detection)
  • ByteTrack (multi-object tracking across frames)
  • StaffClusterDetector (auto staff via repeated-crossing heuristic)

Usage:
    from pipeline.tracker import Tracker
    t = Tracker()
    detections = t.update(frame)
    t.record_crossing(track_id, fx, fy)
    t.is_staff(track_id)  → bool
"""

from ultralytics import YOLO
import supervision as sv
import numpy as np
import cv2


# ─────────────────────────────────────────────────────
# AUTO STAFF CLUSTER DETECTOR
# ─────────────────────────────────────────────────────

class StaffClusterDetector:
    """
    Every time a track_id crosses a line or enters/exits a zone, we
    record its foot-point position.  If the SAME screen area accumulates
    THRESHOLD crossings it's auto-labelled as a staff cluster.
    All track_ids absorbed into that cluster are marked staff.

    This survives ByteTrack ID re-assignment because we cluster by
    pixel position, not by ID.
    """

    def __init__(self, threshold: int = 15, radius: int = 120):
        self.threshold = threshold
        self.radius    = radius
        self.clusters: list[dict] = []
        self.staff_ids: set[int]  = set()

    def record(self, track_id: int, cx: int, cy: int) -> bool:
        """
        Record a crossing at (cx, cy).
        Returns True the moment a cluster tips over the threshold
        (i.e. a new batch of IDs just became staff).
        """
        best = None
        best_dist = float("inf")

        for c in self.clusters:
            dx = c["center"][0] - cx
            dy = c["center"][1] - cy
            d  = (dx * dx + dy * dy) ** 0.5
            if d < self.radius and d < best_dist:
                best      = c
                best_dist = d

        if best is None:
            best = {
                "center":    (cx, cy),
                "count":     0,
                "track_ids": set(),
                "is_staff":  False,
            }
            self.clusters.append(best)

        n = best["count"]
        best["center"] = (
            int((best["center"][0] * n + cx) / (n + 1)),
            int((best["center"][1] * n + cy) / (n + 1)),
        )
        best["count"]   += 1
        best["track_ids"].add(track_id)

        if not best["is_staff"] and best["count"] >= self.threshold:
            best["is_staff"] = True
            for tid in best["track_ids"]:
                self.staff_ids.add(tid)
                print(f"[AUTO-STAFF] ID {tid} auto-marked "
                      f"(cluster crossings: {best['count']})")
            return True

        if best["is_staff"]:
            self.staff_ids.add(track_id)

        return False

    def is_staff(self, track_id: int) -> bool:
        return track_id in self.staff_ids

    @property
    def max_cluster_count(self) -> int:
        return max((c["count"] for c in self.clusters), default=0)


# ─────────────────────────────────────────────────────
# MAIN TRACKER CLASS
# ─────────────────────────────────────────────────────

class Tracker:
    """
    Unified detection + tracking wrapper.

    Parameters
    ----------
    model_path      : YOLO weights (yolov8n.pt auto-downloads on first run)
    min_box_area    : minimum bounding-box area in pixels to keep
    staff_threshold : line/zone crossings before auto staff detection
    staff_radius    : pixel radius for clustering crossing positions
    """

    def __init__(
        self,
        model_path:      str  = "yolov8n.pt",
        min_box_area:    int  = 12000,
        staff_threshold: int  = 15,
        staff_radius:    int  = 120,
    ):
        self.model         = YOLO(model_path)
        self.byte_tracker  = sv.ByteTrack()
        self.box_ann       = sv.BoxAnnotator()
        self.label_ann     = sv.LabelAnnotator()
        self.min_box_area  = min_box_area
        self.staff_det     = StaffClusterDetector(staff_threshold, staff_radius)

    # ── PUBLIC API ────────────────────────────────────

    def update(self, frame) -> sv.Detections:
        """
        Run YOLO + ByteTrack on a single frame.
        Returns filtered sv.Detections (persons only, large boxes only).
        """
        result     = self.model(frame, verbose=False)[0]
        detections = sv.Detections.from_ultralytics(result)

        # persons only (class 0 in COCO)
        detections = detections[detections.class_id == 0]

        # drop tiny boxes (likely partial occlusion noise)
        keep = [
            i for i, box in enumerate(detections.xyxy)
            if (box[2] - box[0]) * (box[3] - box[1]) > self.min_box_area
        ]
        detections = detections[keep]

        return self.byte_tracker.update_with_detections(detections)

    def record_crossing(self, track_id: int, fx: int, fy: int) -> bool:
        """Record a line/zone crossing for staff auto-detection."""
        return self.staff_det.record(track_id, fx, fy)

    def is_staff(self, track_id: int) -> bool:
        return self.staff_det.is_staff(track_id)

    @property
    def staff_ids(self) -> set:
        return self.staff_det.staff_ids

    @property
    def clusters(self) -> list:
        return self.staff_det.clusters

    @property
    def max_cluster_count(self) -> int:
        return self.staff_det.max_cluster_count

    # ── ANNOTATION HELPERS ────────────────────────────

    def annotate(
        self,
        frame,
        detections: sv.Detections,
        labels:     list,
    ):
        """
        Draw bounding boxes + labels.
        Staff IDs get an orange box drawn manually; others use supervision.
        """
        if detections.tracker_id is None:
            return frame

        # Orange boxes for staff
        for i, tid in enumerate(detections.tracker_id):
            if int(tid) in self.staff_ids:
                x1, y1, x2, y2 = detections.xyxy[i]
                cv2.rectangle(frame,
                              (int(x1), int(y1)), (int(x2), int(y2)),
                              (0, 165, 255), 3)
                cv2.putText(frame, f"STAFF {int(tid)}",
                            (int(x1), int(y1) - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                            (0, 165, 255), 2)

        # Supervision boxes for non-staff
        mask = np.array(
            [int(t) not in self.staff_ids for t in detections.tracker_id],
            dtype=bool,
        )
        if mask.any():
            ns_det    = detections[mask]
            ns_labels = [l for l, m in zip(labels, mask) if m]
            frame = self.box_ann.annotate(scene=frame, detections=ns_det)
            frame = self.label_ann.annotate(scene=frame, detections=ns_det,
                                            labels=ns_labels)
        return frame

    def draw_staff_progress(self, frame, threshold: int):
        """Draw small arc progress indicators near each staff cluster."""
        for c in self.clusters:
            cx, cy   = c["center"]
            progress = min(c["count"] / threshold, 1.0)
            color    = (0, 165, 255) if c["is_staff"] else (200, 200, 0)
            cv2.circle(frame, (cx, cy), 18, (50, 50, 50), 2)
            cv2.ellipse(frame, (cx, cy), (18, 18), -90, 0,
                        int(360 * progress), color, 2)
            cv2.putText(frame, str(c["count"]),
                        (cx - 8, cy + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)

    # ── STATIC HELPERS ────────────────────────────────

    @staticmethod
    def foot_point(box) -> tuple:
        """Return bottom-centre of bounding box (best ground-contact proxy)."""
        x1, y1, x2, y2 = box
        return int((x1 + x2) / 2), int(y2)

    @staticmethod
    def inside_zone(point: tuple, polygon: "np.ndarray") -> bool:
        """Return True if point is inside polygon."""
        return cv2.pointPolygonTest(polygon, (float(point[0]), float(point[1])), False) >= 0
