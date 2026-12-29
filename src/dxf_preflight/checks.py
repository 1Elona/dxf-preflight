"""Deterministic manufacturing preflight checks for 2D laser/CNC DXF drawings."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from .metrics import measure
from .parser import (
    INSUNITS_NAMES,
    ArcEntity,
    CircleEntity,
    DxfDocument,
    DxfEntity,
    InsertEntity,
    LineEntity,
    LwPolylineEntity,
    Point3D,
    PolylineEntity,
    PolylineVertex,
    SplineEntity,
    TextEntity,
)

SEVERITY_ORDER = {"ERROR": 0, "WARN": 1}
DEFAULT_NORMAL_TOL = 1e-9


@dataclass(frozen=True)
class CheckConfig:
    gap_tol: float = 0.5
    snap_tol: float = 1e-4
    z_tol: float = 1e-4
    normal_tol: float = DEFAULT_NORMAL_TOL
    ignore_layers: FrozenSet[str] = frozenset()
    strict: bool = False

    def is_layer_ignored(self, layer: str) -> bool:
        if not self.ignore_layers:
            return False
        low = layer.lower()
        return any(item.lower() == low for item in self.ignore_layers)


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str
    layer: str
    entity_type: str
    handle: str
    x: Optional[float]
    y: Optional[float]
    z: Optional[float]
    message: str
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "details": _normalize_details(self.details),
            "entity_type": self.entity_type,
            "handle": self.handle,
            "layer": self.layer,
            "message": self.message,
            "rule_id": self.rule_id,
            "severity": self.severity,
            "x": None if self.x is None else round(self.x, 6),
            "y": None if self.y is None else round(self.y, 6),
            "z": None if self.z is None else round(self.z, 6),
        }


@dataclass(frozen=True)
class FileReport:
    path: str
    acadver: Optional[str]
    insunits: Optional[int]
    insunits_name: str
    encoding: str
    entity_count: int
    entity_counts: Dict[str, int]
    layers: Tuple[str, ...]
    ignored_layers: Tuple[str, ...]
    findings: Tuple[Finding, ...]
    metrics: Dict[str, Any] = field(default_factory=dict)

    @property
    def error_count(self) -> int:
        return sum(1 for item in self.findings if item.severity == "ERROR")

    @property
    def warn_count(self) -> int:
        return sum(1 for item in self.findings if item.severity == "WARN")

    def passed(self, strict: bool = False) -> bool:
        if strict:
            return self.error_count == 0 and self.warn_count == 0
        return self.error_count == 0


def _normalize_details(details: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in sorted(details.keys()):
        val = details[key]
        if isinstance(val, float):
            out[key] = round(val, 6)
        elif isinstance(val, list):
            out[key] = [round(v, 6) if isinstance(v, float) else v for v in val]
        elif isinstance(val, tuple):
            out[key] = [round(v, 6) if isinstance(v, float) else v for v in val]
        else:
            out[key] = val
    return out


def _dist2d(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _dist3d(a: Point3D, b: Point3D) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _check_units(doc: DxfDocument) -> List[Finding]:
    if doc.insunits is None:
        return [
            Finding(
                rule_id="UNITS_UNSPECIFIED",
                severity="WARN",
                layer="<HEADER>",
                entity_type="HEADER",
                handle="HEADER",
                x=None,
                y=None,
                z=None,
                message="HEADER omits $INSUNITS; CAM importers may guess mm vs inches.",
                details={"insunits": None},
            )
        ]
    if doc.insunits == 0:
        return [
            Finding(
                rule_id="UNITS_UNSPECIFIED",
                severity="WARN",
                layer="<HEADER>",
                entity_type="HEADER",
                handle="HEADER",
                x=None,
                y=None,
                z=None,
                message="$INSUNITS is 0 (Unitless); set explicit drawing units (4=mm, 1=inches) before CAM import.",
                details={"insunits": 0},
            )
        ]
    return []


def _check_non_planar(
    entities: Sequence[DxfEntity], z_tol: float, normal_tol: float
) -> List[Finding]:
    findings: List[Finding] = []
    for ent in entities:
        points: List[Point3D] = []
        if isinstance(ent, LineEntity):
            points = [ent.start, ent.end]
        elif isinstance(ent, LwPolylineEntity):
            points = [(v.x, v.y, v.z) for v in ent.vertices]
            if abs(ent.elevation) > z_tol:
                anchor = points[0] if points else (0.0, 0.0, ent.elevation)
                points.append((anchor[0], anchor[1], ent.elevation))
        elif isinstance(ent, PolylineEntity):
            points = [(v.x, v.y, v.z) for v in ent.vertices]
            if not ent.is_3d and abs(ent.elevation) > z_tol:
                anchor = points[0] if points else (0.0, 0.0, ent.elevation)
                points.append((anchor[0], anchor[1], ent.elevation))
        elif isinstance(ent, ArcEntity):
            points = [ent.center, ent.start_point(), ent.end_point(), ent.mid_point()]
        elif isinstance(ent, CircleEntity):
            points = [ent.center]
        elif isinstance(ent, SplineEntity):
            points = list(ent.control_points) + list(ent.fit_points)
        elif isinstance(ent, (InsertEntity, TextEntity)):
            points = [ent.position]

        worst_pt: Optional[Point3D] = None
        worst_abs_z = 0.0
        for pt in points:
            az = abs(pt[2])
            if az > z_tol and az > worst_abs_z:
                worst_abs_z = az
                worst_pt = pt

        nx, ny, nz = ent.extrusion
        norm_len = math.hypot(nx, ny, nz)
        if norm_len > 0.0:
            ux, uy, uz = nx / norm_len, ny / norm_len, nz / norm_len
        else:
            ux, uy, uz = 0.0, 0.0, 1.0
        tilt = math.hypot(ux, uy)
        tilted = tilt > normal_tol

        if worst_pt is not None:
            findings.append(
                Finding(
                    rule_id="NON_PLANAR_Z",
                    severity="ERROR",
                    layer=ent.layer,
                    entity_type=ent.entity_type,
                    handle=ent.handle,
                    x=worst_pt[0],
                    y=worst_pt[1],
                    z=worst_pt[2],
                    message=(
                        f"{ent.entity_type} {ent.handle} has non-zero Z coordinate "
                        f"({worst_pt[2]:.4f}, |z| > z-tol {z_tol:g})."
                    ),
                    details={"z_tol": z_tol, "z_value": worst_pt[2]},
                )
            )
        elif tilted:
            anchor = points[0] if points else (0.0, 0.0, 0.0)
            findings.append(
                Finding(
                    rule_id="NON_PLANAR_Z",
                    severity="ERROR",
                    layer=ent.layer,
                    entity_type=ent.entity_type,
                    handle=ent.handle,
                    x=anchor[0],
                    y=anchor[1],
                    z=anchor[2],
                    message=(
                        f"{ent.entity_type} {ent.handle} has tilted extrusion vector "
                        f"({ux:.6g}, {uy:.6g}, {uz:.6g}; transverse tilt {tilt:.6g} > normal-tol {normal_tol:g}); "
                        f"flatten to XY plane."
                    ),
                    details={
                        "extrusion": [ux, uy, uz],
                        "normal_tol": normal_tol,
                        "transverse_tilt": tilt,
                    },
                )
            )
    return findings


def _check_inserts(entities: Sequence[DxfEntity]) -> List[Finding]:
    findings: List[Finding] = []
    for ent in entities:
        if isinstance(ent, InsertEntity):
            bname = ent.block_name or "<unnamed>"
            findings.append(
                Finding(
                    rule_id="UNEXPLODED_INSERT",
                    severity="ERROR",
                    layer=ent.layer,
                    entity_type="INSERT",
                    handle=ent.handle,
                    x=ent.position[0],
                    y=ent.position[1],
                    z=ent.position[2],
                    message=(
                        f"Unexploded INSERT block {bname!r} at "
                        f"({ent.position[0]:.4f}, {ent.position[1]:.4f}); explode blocks before CAM nesting."
                    ),
                    details={
                        "block_name": bname,
                        "rotation_deg": ent.rotation_deg,
                        "scale": list(ent.scale),
                    },
                )
            )
    return findings


def _polyline_segments(
    vertices: Sequence[PolylineVertex], closed: bool, snap_tol: float
) -> List[Tuple[PolylineVertex, PolylineVertex, bool]]:
    """Return list of (v_start, v_end, is_closing_segment)."""
    n = len(vertices)
    if n < 2:
        return []
    segs: List[Tuple[PolylineVertex, PolylineVertex, bool]] = []
    for i in range(n - 1):
        segs.append((vertices[i], vertices[i + 1], False))
    if closed and n >= 2:
        if (
            _dist2d((vertices[-1].x, vertices[-1].y), (vertices[0].x, vertices[0].y)) > snap_tol
            or abs(vertices[-1].bulge) > 1e-9
        ):
            segs.append((vertices[-1], vertices[0], True))
    return segs


def _check_zero_length(
    entities: Sequence[DxfEntity], snap_tol: float
) -> Tuple[List[Finding], FrozenSet[int]]:
    """Return zero-length findings and entity indices that are completely degenerate."""
    findings: List[Finding] = []
    degenerate_indices: set = set()

    for ent in entities:
        if isinstance(ent, LineEntity):
            length = _dist3d(ent.start, ent.end)
            if length <= snap_tol:
                degenerate_indices.add(ent.index)
                findings.append(
                    Finding(
                        rule_id="ZERO_LENGTH_ENTITY",
                        severity="ERROR",
                        layer=ent.layer,
                        entity_type="LINE",
                        handle=ent.handle,
                        x=ent.start[0],
                        y=ent.start[1],
                        z=ent.start[2],
                        message=(
                            f"Degenerate LINE {ent.handle} has length {length:.6f} "
                            f"(<= snap-tol {snap_tol:g})."
                        ),
                        details={"length": length, "snap_tol": snap_tol},
                    )
                )
        elif isinstance(ent, CircleEntity):
            if ent.radius <= snap_tol:
                degenerate_indices.add(ent.index)
                findings.append(
                    Finding(
                        rule_id="ZERO_LENGTH_ENTITY",
                        severity="ERROR",
                        layer=ent.layer,
                        entity_type="CIRCLE",
                        handle=ent.handle,
                        x=ent.center[0],
                        y=ent.center[1],
                        z=ent.center[2],
                        message=(
                            f"Degenerate CIRCLE {ent.handle} has radius {ent.radius:.6f} "
                            f"(<= snap-tol {snap_tol:g})."
                        ),
                        details={"radius": ent.radius, "snap_tol": snap_tol},
                    )
                )
        elif isinstance(ent, ArcEntity):
            sweep = ent.sweep_deg()
            arc_len = ent.radius * math.radians(sweep) if ent.radius > 0 else 0.0
            if ent.radius <= snap_tol or sweep <= 1e-7 or arc_len <= snap_tol:
                degenerate_indices.add(ent.index)
                findings.append(
                    Finding(
                        rule_id="ZERO_LENGTH_ENTITY",
                        severity="ERROR",
                        layer=ent.layer,
                        entity_type="ARC",
                        handle=ent.handle,
                        x=ent.center[0],
                        y=ent.center[1],
                        z=ent.center[2],
                        message=(
                            f"Degenerate ARC {ent.handle} (radius={ent.radius:.6f}, "
                            f"sweep={sweep:.4f} deg, arc_length={arc_len:.6f})."
                        ),
                        details={
                            "arc_length": arc_len,
                            "radius": ent.radius,
                            "snap_tol": snap_tol,
                            "sweep_deg": sweep,
                        },
                    )
                )
        elif isinstance(ent, (LwPolylineEntity, PolylineEntity)):
            if len(ent.vertices) < 2:
                degenerate_indices.add(ent.index)
                vx = ent.vertices[0].x if ent.vertices else 0.0
                vy = ent.vertices[0].y if ent.vertices else 0.0
                vz = ent.vertices[0].z if ent.vertices else ent.elevation
                findings.append(
                    Finding(
                        rule_id="ZERO_LENGTH_ENTITY",
                        severity="ERROR",
                        layer=ent.layer,
                        entity_type=ent.entity_type,
                        handle=ent.handle,
                        x=vx,
                        y=vy,
                        z=vz,
                        message=(
                            f"Degenerate {ent.entity_type} {ent.handle} has "
                            f"{len(ent.vertices)} vertex; at least 2 are required."
                        ),
                        details={"vertex_count": len(ent.vertices)},
                    )
                )
                continue

            valid_seg_count = 0
            for seg_idx, (v1, v2, _is_close) in enumerate(
                _polyline_segments(ent.vertices, ent.closed, snap_tol), start=1
            ):
                seg_len = _dist2d((v1.x, v1.y), (v2.x, v2.y))
                if seg_len <= snap_tol and abs(v1.bulge) <= 1e-9:
                    findings.append(
                        Finding(
                            rule_id="ZERO_LENGTH_ENTITY",
                            severity="ERROR",
                            layer=ent.layer,
                            entity_type=ent.entity_type,
                            handle=ent.handle,
                            x=v1.x,
                            y=v1.y,
                            z=v1.z,
                            message=(
                                f"{ent.entity_type} {ent.handle} segment #{seg_idx} has "
                                f"zero length ({seg_len:.6f} <= snap-tol {snap_tol:g})."
                            ),
                            details={
                                "length": seg_len,
                                "segment_index": seg_idx,
                                "snap_tol": snap_tol,
                            },
                        )
                    )
                else:
                    valid_seg_count += 1
            if valid_seg_count == 0:
                degenerate_indices.add(ent.index)
        elif isinstance(ent, SplineEntity):
            pts = ent.control_points if ent.control_points else ent.fit_points
            if len(pts) < 2:
                degenerate_indices.add(ent.index)
                p0 = pts[0] if pts else (0.0, 0.0, 0.0)
                findings.append(
                    Finding(
                        rule_id="ZERO_LENGTH_ENTITY",
                        severity="ERROR",
                        layer=ent.layer,
                        entity_type="SPLINE",
                        handle=ent.handle,
                        x=p0[0],
                        y=p0[1],
                        z=p0[2],
                        message=f"Degenerate SPLINE {ent.handle} has fewer than 2 points.",
                        details={"point_count": len(pts)},
                    )
                )
            else:
                span = sum(
                    _dist3d(pts[i], pts[i + 1]) for i in range(len(pts) - 1)
                )
                if span <= snap_tol:
                    degenerate_indices.add(ent.index)
                    findings.append(
                        Finding(
                            rule_id="ZERO_LENGTH_ENTITY",
                            severity="ERROR",
                            layer=ent.layer,
                            entity_type="SPLINE",
                            handle=ent.handle,
                            x=pts[0][0],
                            y=pts[0][1],
                            z=pts[0][2],
                            message=(
                                f"Degenerate SPLINE {ent.handle} has collapsed control polygon "
                                f"(length {span:.6f} <= snap-tol {snap_tol:g})."
                            ),
                            details={"length": span, "snap_tol": snap_tol},
                        )
                    )

    return findings, frozenset(degenerate_indices)


@dataclass(frozen=True)
class _LineSegRec:
    entity_index: int
    entity_type: str
    handle: str
    layer: str
    p1: Tuple[float, float]
    p2: Tuple[float, float]
    z: float
    mid: Tuple[float, float]
    length: float


def _check_duplicates(
    entities: Sequence[DxfEntity],
    degenerate_indices: FrozenSet[int],
    snap_tol: float,
) -> List[Finding]:
    findings: List[Finding] = []
    cell = max(snap_tol * 2.0, 1e-4)

    seg_buckets: Dict[Tuple[int, int], List[_LineSegRec]] = {}
    line_records: List[_LineSegRec] = []

    for ent in entities:
        if ent.index in degenerate_indices:
            continue
        if isinstance(ent, LineEntity):
            p1 = (ent.start[0], ent.start[1])
            p2 = (ent.end[0], ent.end[1])
            length = _dist2d(p1, p2)
            if length > snap_tol:
                line_records.append(
                    _LineSegRec(
                        entity_index=ent.index,
                        entity_type="LINE",
                        handle=ent.handle,
                        layer=ent.layer,
                        p1=p1,
                        p2=p2,
                        z=ent.start[2],
                        mid=(p1[0] * 0.5 + p2[0] * 0.5, p1[1] * 0.5 + p2[1] * 0.5),
                        length=length,
                    )
                )
        elif isinstance(ent, (LwPolylineEntity, PolylineEntity)):
            for v1, v2, _is_close in _polyline_segments(ent.vertices, ent.closed, snap_tol):
                if abs(v1.bulge) > 1e-9:
                    continue
                p1 = (v1.x, v1.y)
                p2 = (v2.x, v2.y)
                length = _dist2d(p1, p2)
                if length > snap_tol:
                    line_records.append(
                        _LineSegRec(
                            entity_index=ent.index,
                            entity_type=ent.entity_type,
                            handle=ent.handle,
                            layer=ent.layer,
                            p1=p1,
                            p2=p2,
                            z=v1.z,
                            mid=(p1[0] * 0.5 + p2[0] * 0.5, p1[1] * 0.5 + p2[1] * 0.5),
                            length=length,
                        )
                    )

    for rec in line_records:
        bx = int(math.floor(rec.mid[0] / cell))
        by = int(math.floor(rec.mid[1] / cell))
        matched: Optional[Tuple[_LineSegRec, bool]] = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for prev in seg_buckets.get((bx + dx, by + dy), ()):
                    if abs(prev.length - rec.length) > snap_tol * 2.0:
                        continue
                    forward = (
                        _dist2d(prev.p1, rec.p1) <= snap_tol
                        and _dist2d(prev.p2, rec.p2) <= snap_tol
                    )
                    reversed_match = (
                        _dist2d(prev.p1, rec.p2) <= snap_tol
                        and _dist2d(prev.p2, rec.p1) <= snap_tol
                    )
                    if forward or reversed_match:
                        matched = (prev, reversed_match and not forward)
                        break
                if matched is not None:
                    break
            if matched is not None:
                break

        if matched is not None:
            prev, is_reversed = matched
            orientation = "reversed" if is_reversed else "identical"
            layer_note = (
                f" on layer {prev.layer!r}" if prev.layer != rec.layer else ""
            )
            findings.append(
                Finding(
                    rule_id="DUPLICATE_SEGMENT",
                    severity="ERROR",
                    layer=rec.layer,
                    entity_type=rec.entity_type,
                    handle=rec.handle,
                    x=rec.p1[0],
                    y=rec.p1[1],
                    z=rec.z,
                    message=(
                        f"{rec.entity_type} {rec.handle} duplicates {orientation} segment "
                        f"from {prev.entity_type} {prev.handle}{layer_note} "
                        f"({rec.p1[0]:.4f}, {rec.p1[1]:.4f}) -> ({rec.p2[0]:.4f}, {rec.p2[1]:.4f})."
                    ),
                    details={
                        "orientation": orientation,
                        "other_entity_type": prev.entity_type,
                        "other_handle": prev.handle,
                        "other_layer": prev.layer,
                        "segment_length": rec.length,
                        "end_x": rec.p2[0], "end_y": rec.p2[1],
                    },
                )
            )
        else:
            seg_buckets.setdefault((bx, by), []).append(rec)

    circle_buckets: Dict[Tuple[int, int], List[CircleEntity]] = {}
    for ent in entities:
        if ent.index in degenerate_indices or not isinstance(ent, CircleEntity):
            continue
        bx = int(math.floor(ent.center[0] / cell))
        by = int(math.floor(ent.center[1] / cell))
        matched_circle: Optional[CircleEntity] = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for prev in circle_buckets.get((bx + dx, by + dy), ()):
                    if (
                        _dist2d((prev.center[0], prev.center[1]), (ent.center[0], ent.center[1]))
                        <= snap_tol
                        and abs(prev.radius - ent.radius) <= snap_tol
                    ):
                        matched_circle = prev
                        break
                if matched_circle is not None:
                    break
            if matched_circle is not None:
                break
        if matched_circle is not None:
            findings.append(
                Finding(
                    rule_id="DUPLICATE_SEGMENT",
                    severity="ERROR",
                    layer=ent.layer,
                    entity_type="CIRCLE",
                    handle=ent.handle,
                    x=ent.center[0],
                    y=ent.center[1],
                    z=ent.center[2],
                    message=(
                        f"CIRCLE {ent.handle} duplicates CIRCLE {matched_circle.handle} "
                        f"at ({ent.center[0]:.4f}, {ent.center[1]:.4f}), r={ent.radius:.4f}."
                    ),
                    details={
                        "other_entity_type": "CIRCLE",
                        "other_handle": matched_circle.handle,
                        "other_layer": matched_circle.layer,
                        "radius": ent.radius,
                    },
                )
            )
        else:
            circle_buckets.setdefault((bx, by), []).append(ent)

    arc_buckets: Dict[
        Tuple[int, int],
        List[Tuple[ArcEntity, Tuple[float, float], Tuple[float, float], Tuple[float, float]]],
    ] = {}
    for ent in entities:
        if ent.index in degenerate_indices or not isinstance(ent, ArcEntity):
            continue
        sp = ent.start_point()
        ep = ent.end_point()
        mp = ent.mid_point()
        s2 = (sp[0], sp[1])
        e2 = (ep[0], ep[1])
        m2 = (mp[0], mp[1])
        bx = int(math.floor(ent.center[0] / cell))
        by = int(math.floor(ent.center[1] / cell))
        matched_arc: Optional[ArcEntity] = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for prev, ps, pe, pm in arc_buckets.get((bx + dx, by + dy), ()):
                    if (
                        _dist2d((prev.center[0], prev.center[1]), (ent.center[0], ent.center[1]))
                        <= snap_tol
                        and abs(prev.radius - ent.radius) <= snap_tol
                        and _dist2d(pm, m2) <= snap_tol
                        and (
                            (_dist2d(ps, s2) <= snap_tol and _dist2d(pe, e2) <= snap_tol)
                            or (_dist2d(ps, e2) <= snap_tol and _dist2d(pe, s2) <= snap_tol)
                        )
                    ):
                        matched_arc = prev
                        break
                if matched_arc is not None:
                    break
            if matched_arc is not None:
                break
        if matched_arc is not None:
            findings.append(
                Finding(
                    rule_id="DUPLICATE_SEGMENT",
                    severity="ERROR",
                    layer=ent.layer,
                    entity_type="ARC",
                    handle=ent.handle,
                    x=ent.center[0],
                    y=ent.center[1],
                    z=ent.center[2],
                    message=(
                        f"ARC {ent.handle} duplicates ARC {matched_arc.handle} "
                        f"at center ({ent.center[0]:.4f}, {ent.center[1]:.4f}), r={ent.radius:.4f}."
                    ),
                    details={
                        "other_entity_type": "ARC",
                        "other_handle": matched_arc.handle,
                        "other_layer": matched_arc.layer,
                        "radius": ent.radius,
                    },
                )
            )
        else:
            arc_buckets.setdefault((bx, by), []).append((ent, s2, e2, m2))

    return findings


@dataclass(frozen=True)
class _EndpointRef:
    point: Point3D
    entity_type: str
    handle: str
    layer: str


def _check_open_contours_and_gaps(
    entities: Sequence[DxfEntity],
    degenerate_indices: FrozenSet[int],
    snap_tol: float,
    gap_tol: float,
) -> List[Finding]:
    """Build endpoint adjacency graph across open-path entities (in WCS) and detect gaps."""
    edges: List[Tuple[_EndpointRef, _EndpointRef]] = []

    for ent in entities:
        if ent.index in degenerate_indices:
            continue
        if isinstance(ent, LineEntity):
            edges.append(
                (
                    _EndpointRef(ent.start, "LINE", ent.handle, ent.layer),
                    _EndpointRef(ent.end, "LINE", ent.handle, ent.layer),
                )
            )
        elif isinstance(ent, ArcEntity):
            sp = ent.start_point()
            ep = ent.end_point()
            if _dist2d((sp[0], sp[1]), (ep[0], ep[1])) > snap_tol:
                edges.append(
                    (
                        _EndpointRef(sp, "ARC", ent.handle, ent.layer),
                        _EndpointRef(ep, "ARC", ent.handle, ent.layer),
                    )
                )
        elif isinstance(ent, (LwPolylineEntity, PolylineEntity)):
            if ent.closed or len(ent.vertices) < 2:
                continue
            v_start = ent.vertices[0]
            v_end = ent.vertices[-1]
            p_start = (v_start.x, v_start.y, v_start.z)
            p_end = (v_end.x, v_end.y, v_end.z)
            if _dist2d((p_start[0], p_start[1]), (p_end[0], p_end[1])) > snap_tol:
                edges.append(
                    (
                        _EndpointRef(p_start, ent.entity_type, ent.handle, ent.layer),
                        _EndpointRef(p_end, ent.entity_type, ent.handle, ent.layer),
                    )
                )
        elif isinstance(ent, SplineEntity):
            if ent.closed:
                continue
            ends = ent.endpoints()
            if ends is None:
                continue
            p_start, p_end = ends
            if _dist2d((p_start[0], p_start[1]), (p_end[0], p_end[1])) > snap_tol:
                edges.append(
                    (
                        _EndpointRef(p_start, "SPLINE", ent.handle, ent.layer),
                        _EndpointRef(p_end, "SPLINE", ent.handle, ent.layer),
                    )
                )

    if not edges:
        return []

    refs: List[_EndpointRef] = []
    for a, b in edges:
        refs.append(a)
        refs.append(b)

    n_refs = len(refs)
    parent = list(range(n_refs))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            if ri < rj:
                parent[rj] = ri
            else:
                parent[ri] = rj

    cell = max(snap_tol, 1e-6)
    grid: Dict[Tuple[int, int], List[int]] = {}
    for idx, ref in enumerate(refs):
        bx = int(math.floor(ref.point[0] / cell))
        by = int(math.floor(ref.point[1] / cell))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other_idx in grid.get((bx + dx, by + dy), ()):
                    other = refs[other_idx]
                    if (
                        _dist2d(
                            (ref.point[0], ref.point[1]),
                            (other.point[0], other.point[1]),
                        )
                        <= snap_tol
                    ):
                        union(idx, other_idx)
        grid.setdefault((bx, by), []).append(idx)

    degree: Dict[int, int] = {}
    node_refs: Dict[int, List[_EndpointRef]] = {}
    for edge_idx in range(len(edges)):
        r_a = find(edge_idx * 2)
        r_b = find(edge_idx * 2 + 1)
        degree[r_a] = degree.get(r_a, 0) + 1
        degree[r_b] = degree.get(r_b, 0) + 1
        node_refs.setdefault(r_a, []).append(refs[edge_idx * 2])
        node_refs.setdefault(r_b, []).append(refs[edge_idx * 2 + 1])

    dangling_nodes: List[Tuple[int, _EndpointRef]] = []
    for root, deg in sorted(degree.items()):
        if deg == 1:
            dangling_nodes.append((root, node_refs[root][0]))

    if not dangling_nodes:
        return []

    findings: List[Finding] = []
    matched_roots: set = set()

    if gap_tol > snap_tol and len(dangling_nodes) >= 2:
        candidate_pairs: List[Tuple[float, int, _EndpointRef, int, _EndpointRef]] = []
        for i in range(len(dangling_nodes)):
            root_i, ref_i = dangling_nodes[i]
            for j in range(i + 1, len(dangling_nodes)):
                root_j, ref_j = dangling_nodes[j]
                dist = _dist2d(
                    (ref_i.point[0], ref_i.point[1]),
                    (ref_j.point[0], ref_j.point[1]),
                )
                if snap_tol < dist <= gap_tol:
                    if (ref_i.handle, ref_i.point) <= (ref_j.handle, ref_j.point):
                        candidate_pairs.append((dist, root_i, ref_i, root_j, ref_j))
                    else:
                        candidate_pairs.append((dist, root_j, ref_j, root_i, ref_i))

        candidate_pairs.sort(
            key=lambda item: (item[0], item[2].handle, item[4].handle)
        )
        for dist, root_a, ref_a, root_b, ref_b in candidate_pairs:
            if root_a in matched_roots or root_b in matched_roots:
                continue
            matched_roots.add(root_a)
            matched_roots.add(root_b)
            findings.append(
                Finding(
                    rule_id="MICRO_GAP",
                    severity="ERROR",
                    layer=ref_a.layer,
                    entity_type=ref_a.entity_type,
                    handle=ref_a.handle,
                    x=ref_a.point[0],
                    y=ref_a.point[1],
                    z=ref_a.point[2],
                    message=(
                        f"Micro-gap of {dist:.4f} units between open endpoints "
                        f"({ref_a.point[0]:.4f}, {ref_a.point[1]:.4f}) [{ref_a.entity_type} {ref_a.handle}] "
                        f"and ({ref_b.point[0]:.4f}, {ref_b.point[1]:.4f}) [{ref_b.entity_type} {ref_b.handle}] "
                        f"(<= gap-tol {gap_tol:g})."
                    ),
                    details={
                        "gap_distance": dist,
                        "gap_tol": gap_tol,
                        "other_entity_type": ref_b.entity_type,
                        "other_handle": ref_b.handle,
                        "other_layer": ref_b.layer,
                        "other_x": ref_b.point[0],
                        "other_y": ref_b.point[1],
                        "other_z": ref_b.point[2],
                    },
                )
            )

    for root, ref in dangling_nodes:
        if root in matched_roots:
            continue
        findings.append(
            Finding(
                rule_id="OPEN_CONTOUR",
                severity="ERROR",
                layer=ref.layer,
                entity_type=ref.entity_type,
                handle=ref.handle,
                x=ref.point[0],
                y=ref.point[1],
                z=ref.point[2],
                message=(
                    f"Dangling endpoint at ({ref.point[0]:.4f}, {ref.point[1]:.4f}) "
                    f"on {ref.entity_type} {ref.handle} has no connected segment within "
                    f"snap-tol {snap_tol:g}."
                ),
                details={"degree": 1, "snap_tol": snap_tol},
            )
        )

    return findings


def run_checks(doc: DxfDocument, config: Optional[CheckConfig] = None) -> FileReport:
    """Execute all 5 manufacturing preflight checks on a parsed DxfDocument."""
    cfg = config if config is not None else CheckConfig()

    ignored_layers = tuple(sorted(layer for layer in doc.layers if cfg.is_layer_ignored(layer)))
    active_entities = [ent for ent in doc.entities if not cfg.is_layer_ignored(ent.layer)]

    findings: List[Finding] = []
    findings.extend(_check_units(doc))
    findings.extend(_check_non_planar(active_entities, cfg.z_tol, cfg.normal_tol))
    findings.extend(_check_inserts(active_entities))

    zero_findings, degenerate_indices = _check_zero_length(active_entities, cfg.snap_tol)
    findings.extend(zero_findings)
    findings.extend(_check_duplicates(active_entities, degenerate_indices, cfg.snap_tol))
    findings.extend(
        _check_open_contours_and_gaps(
            active_entities, degenerate_indices, cfg.snap_tol, cfg.gap_tol
        )
    )

    findings.sort(
        key=lambda f: (
            SEVERITY_ORDER.get(f.severity, 9),
            f.rule_id,
            f.layer,
            f.handle,
            -1e18 if f.x is None else round(f.x, 6),
            -1e18 if f.y is None else round(f.y, 6),
            -1e18 if f.z is None else round(f.z, 6),
            f.message,
        )
    )

    insunits_name = (
        "Unspecified"
        if doc.insunits is None
        else INSUNITS_NAMES.get(doc.insunits, f"Unknown ({doc.insunits})")
    )

    return FileReport(
        path=doc.source,
        acadver=doc.acadver,
        insunits=doc.insunits,
        insunits_name=insunits_name,
        encoding=doc.encoding,
        entity_count=len(doc.entities),
        entity_counts=doc.entity_counts,
        layers=doc.layers,
        ignored_layers=ignored_layers,
        findings=tuple(findings),
        metrics=measure(active_entities, cfg.snap_tol),
    )
