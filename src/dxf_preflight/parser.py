"""Pure-stdlib ASCII DXF parser supporting HEADER, ENTITIES, and OCS->WCS transforms."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple, Union

DEFAULT_MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_ABS_COORD = 1e100
BINARY_DXF_SENTINEL = b"AutoCAD Binary DXF"
_ARBITRARY_AXIS_THRESHOLD = 1.0 / 64.0

Point3D = Tuple[float, float, float]

INSUNITS_NAMES: Dict[int, str] = {
    0: "Unitless",
    1: "Inches",
    2: "Feet",
    3: "Miles",
    4: "Millimeters",
    5: "Centimeters",
    6: "Meters",
    7: "Kilometers",
    8: "Microinches",
    9: "Mils",
    10: "Yards",
    11: "Angstroms",
    12: "Nanometers",
    13: "Microns",
    14: "Decimeters",
    15: "Decameters",
    16: "Hectometers",
    17: "Gigameters",
    18: "Astronomical units",
    19: "Light years",
    20: "Parsecs",
    21: "US Survey Feet",
    22: "US Survey Inch",
    23: "US Survey Yard",
    24: "US Survey Mile",
}


class DxfParseError(ValueError):
    """Raised when a DXF input cannot be parsed as a valid ASCII DXF file."""

    def __init__(self, message: str, code: str = "MALFORMED_DXF") -> None:
        super().__init__(message)
        self.code = code


def _cross(a: Point3D, b: Point3D) -> Point3D:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _normalize_vec(v: Point3D, context: str) -> Point3D:
    length = math.hypot(v[0], v[1], v[2])
    if not math.isfinite(length) or length == 0.0:
        raise DxfParseError(
            f"Zero or non-finite extrusion vector {v!r} on {context}.",
            code="MALFORMED_DXF",
        )
    return (v[0] / length, v[1] / length, v[2] / length)


def ocs_to_wcs(point: Point3D, extrusion: Point3D) -> Point3D:
    """Transform a 3D point from DXF OCS to WCS via the Arbitrary Axis Algorithm."""
    if extrusion == (0.0, 0.0, 1.0):
        return point
    az = _normalize_vec(extrusion, "OCS transform")
    if abs(az[0]) < _ARBITRARY_AXIS_THRESHOLD and abs(az[1]) < _ARBITRARY_AXIS_THRESHOLD:
        ax = _normalize_vec(_cross((0.0, 1.0, 0.0), az), "OCS X-axis")
    else:
        ax = _normalize_vec(_cross((0.0, 0.0, 1.0), az), "OCS X-axis")
    ay = _normalize_vec(_cross(az, ax), "OCS Y-axis")
    wx = point[0] * ax[0] + point[1] * ay[0] + point[2] * az[0]
    wy = point[0] * ax[1] + point[1] * ay[1] + point[2] * az[1]
    wz = point[0] * ax[2] + point[1] * ay[2] + point[2] * az[2]
    if not (math.isfinite(wx) and math.isfinite(wy) and math.isfinite(wz)):
        raise DxfParseError(
            "OCS-to-WCS coordinate transformation overflowed.",
            code="VALUE_OUT_OF_RANGE",
        )
    return (wx, wy, wz)


@dataclass(frozen=True)
class PolylineVertex:
    x: float
    y: float
    z: float = 0.0
    bulge: float = 0.0


@dataclass(frozen=True)
class LineEntity:
    index: int
    handle: str
    layer: str
    start: Point3D
    end: Point3D
    extrusion: Point3D = (0.0, 0.0, 1.0)
    entity_type: str = "LINE"


@dataclass(frozen=True)
class LwPolylineEntity:
    index: int
    handle: str
    layer: str
    vertices: Tuple[PolylineVertex, ...]
    elevation: float
    closed: bool
    flags: int
    extrusion: Point3D = (0.0, 0.0, 1.0)
    entity_type: str = "LWPOLYLINE"


@dataclass(frozen=True)
class PolylineEntity:
    index: int
    handle: str
    layer: str
    vertices: Tuple[PolylineVertex, ...]
    elevation: float
    closed: bool
    flags: int
    extrusion: Point3D = (0.0, 0.0, 1.0)
    entity_type: str = "POLYLINE"

    @property
    def is_3d(self) -> bool:
        return bool(self.flags & (8 | 16 | 64))


@dataclass(frozen=True)
class ArcEntity:
    index: int
    handle: str
    layer: str
    center: Point3D
    radius: float
    start_angle_deg: float
    end_angle_deg: float
    extrusion: Point3D = (0.0, 0.0, 1.0)
    ocs_center: Optional[Point3D] = None
    entity_type: str = "ARC"

    def _base_ocs_center(self) -> Point3D:
        return self.ocs_center if self.ocs_center is not None else self.center

    def sweep_deg(self) -> float:
        if abs(self.end_angle_deg - self.start_angle_deg) < 1e-9:
            return 0.0
        sweep = (self.end_angle_deg - self.start_angle_deg) % 360.0
        return 360.0 if sweep == 0.0 else sweep

    def start_point(self) -> Point3D:
        base = self._base_ocs_center()
        rad = math.radians(self.start_angle_deg)
        ocs_pt = (
            base[0] + self.radius * math.cos(rad),
            base[1] + self.radius * math.sin(rad),
            base[2],
        )
        return ocs_to_wcs(ocs_pt, self.extrusion)

    def end_point(self) -> Point3D:
        base = self._base_ocs_center()
        rad = math.radians(self.end_angle_deg)
        ocs_pt = (
            base[0] + self.radius * math.cos(rad),
            base[1] + self.radius * math.sin(rad),
            base[2],
        )
        return ocs_to_wcs(ocs_pt, self.extrusion)

    def mid_point(self) -> Point3D:
        base = self._base_ocs_center()
        mid_deg = self.start_angle_deg + self.sweep_deg() / 2.0
        rad = math.radians(mid_deg)
        ocs_pt = (
            base[0] + self.radius * math.cos(rad),
            base[1] + self.radius * math.sin(rad),
            base[2],
        )
        return ocs_to_wcs(ocs_pt, self.extrusion)


@dataclass(frozen=True)
class CircleEntity:
    index: int
    handle: str
    layer: str
    center: Point3D
    radius: float
    extrusion: Point3D = (0.0, 0.0, 1.0)
    entity_type: str = "CIRCLE"


@dataclass(frozen=True)
class SplineEntity:
    index: int
    handle: str
    layer: str
    flags: int
    closed: bool
    control_points: Tuple[Point3D, ...]
    fit_points: Tuple[Point3D, ...]
    extrusion: Point3D = (0.0, 0.0, 1.0)
    entity_type: str = "SPLINE"

    def endpoints(self) -> Optional[Tuple[Point3D, Point3D]]:
        pts = self.control_points if len(self.control_points) >= 2 else self.fit_points
        if len(pts) < 2:
            return None
        return (pts[0], pts[-1])


@dataclass(frozen=True)
class InsertEntity:
    index: int
    handle: str
    layer: str
    block_name: str
    position: Point3D
    scale: Tuple[float, float, float]
    rotation_deg: float
    extrusion: Point3D = (0.0, 0.0, 1.0)
    entity_type: str = "INSERT"


@dataclass(frozen=True)
class TextEntity:
    index: int
    handle: str
    layer: str
    entity_type: str
    position: Point3D
    text: str
    extrusion: Point3D = (0.0, 0.0, 1.0)


@dataclass(frozen=True)
class OtherEntity:
    index: int
    handle: str
    layer: str
    entity_type: str
    extrusion: Point3D = (0.0, 0.0, 1.0)


DxfEntity = Union[
    LineEntity,
    LwPolylineEntity,
    PolylineEntity,
    ArcEntity,
    CircleEntity,
    SplineEntity,
    InsertEntity,
    TextEntity,
    OtherEntity,
]


@dataclass(frozen=True)
class DxfDocument:
    source: str
    encoding: str
    acadver: Optional[str]
    insunits: Optional[int]
    has_header: bool
    has_entities: bool
    entities: Tuple[DxfEntity, ...]
    entity_counts: Dict[str, int]
    layers: Tuple[str, ...]


def _parse_float(value: str, context: str) -> float:
    try:
        parsed = float(value.strip())
    except ValueError as exc:
        raise DxfParseError(
            f"Malformed numeric value {value!r} while parsing {context}.",
            code="MALFORMED_DXF",
        ) from exc
    if not math.isfinite(parsed):
        raise DxfParseError(
            f"Non-finite numeric value {value!r} while parsing {context}.",
            code="MALFORMED_DXF",
        )
    if abs(parsed) > MAX_ABS_COORD:
        raise DxfParseError(
            f"Numeric value {value!r} exceeds supported range (|v| <= {MAX_ABS_COORD:g}) while parsing {context}.",
            code="VALUE_OUT_OF_RANGE",
        )
    return parsed


def _parse_int(value: str, context: str) -> int:
    try:
        return int(value.strip())
    except ValueError as exc:
        raise DxfParseError(
            f"Malformed integer value {value!r} while parsing {context}.",
            code="MALFORMED_DXF",
        ) from exc


def _require_fields(entity_label: str, fields: Dict[int, Optional[object]]) -> None:
    missing = [str(code) for code, val in sorted(fields.items()) if val is None]
    if missing:
        raise DxfParseError(
            f"Malformed {entity_label}: missing required group code(s) {', '.join(missing)}.",
            code="MALFORMED_DXF",
        )


def _iter_group_pairs(text: str) -> Iterator[Tuple[int, str, int]]:
    """Yield (group_code, raw_value, 1_based_line_number) pairs from ASCII DXF text."""
    lines = text.splitlines()
    if not lines:
        raise DxfParseError("DXF input is empty.", code="EMPTY_FILE")

    idx = 0
    total = len(lines)
    while idx < total:
        code_raw = lines[idx].strip()
        if idx + 1 >= total:
            if code_raw == "":
                break
            raise DxfParseError(
                f"Truncated DXF at line {idx + 1}: group code {code_raw!r} has no paired value.",
                code="TRUNCATED_DXF",
            )
        try:
            code = int(code_raw)
        except ValueError as exc:
            raise DxfParseError(
                f"Invalid DXF group code {code_raw!r} at line {idx + 1}.",
                code="MALFORMED_DXF",
            ) from exc
        value = lines[idx + 1]
        yield (code, value, idx + 1)
        idx += 2
        if code == 0 and value.strip().upper() == "EOF":
            break


def _extract_common(pairs: List[Tuple[int, str]], index: int) -> Tuple[str, str, Point3D]:
    handle = f"#{index}"
    layer = "0"
    nx, ny, nz = 0.0, 0.0, 1.0
    has_extrusion = False
    for code, raw_val in pairs:
        val = raw_val.strip()
        if code == 5 and val:
            handle = val
        elif code == 8 and val:
            layer = val
        elif code == 210:
            nx = _parse_float(val, f"entity #{index} extrusion X")
            has_extrusion = True
        elif code == 220:
            ny = _parse_float(val, f"entity #{index} extrusion Y")
            has_extrusion = True
        elif code == 230:
            nz = _parse_float(val, f"entity #{index} extrusion Z")
            has_extrusion = True
    extrusion = (
        _normalize_vec((nx, ny, nz), f"entity {handle}")
        if has_extrusion
        else (0.0, 0.0, 1.0)
    )
    return handle, layer, extrusion


def _build_entity(entity_type: str, pairs: List[Tuple[int, str]], index: int) -> DxfEntity:
    etype = entity_type.upper()
    handle, layer, extrusion = _extract_common(pairs, index)

    if etype == "LINE":
        x1: Optional[float] = None
        y1: Optional[float] = None
        z1 = 0.0
        x2: Optional[float] = None
        y2: Optional[float] = None
        z2 = 0.0
        for code, val in pairs:
            if code == 10:
                x1 = _parse_float(val, f"LINE {handle} X1")
            elif code == 20:
                y1 = _parse_float(val, f"LINE {handle} Y1")
            elif code == 30:
                z1 = _parse_float(val, f"LINE {handle} Z1")
            elif code == 11:
                x2 = _parse_float(val, f"LINE {handle} X2")
            elif code == 21:
                y2 = _parse_float(val, f"LINE {handle} Y2")
            elif code == 31:
                z2 = _parse_float(val, f"LINE {handle} Z2")
        _require_fields(f"LINE {handle}", {10: x1, 20: y1, 11: x2, 21: y2})
        assert x1 is not None and y1 is not None and x2 is not None and y2 is not None
        return LineEntity(
            index=index,
            handle=handle,
            layer=layer,
            start=(x1, y1, z1),
            end=(x2, y2, z2),
            extrusion=extrusion,
        )

    if etype == "LWPOLYLINE":
        flags = 0
        elevation = 0.0
        declared_count: Optional[int] = None
        raw_vertices: List[Tuple[float, float, float]] = []
        cur_x: Optional[float] = None
        cur_y: Optional[float] = None
        cur_bulge = 0.0

        def flush_lw_vertex() -> None:
            nonlocal cur_x, cur_y, cur_bulge
            if cur_x is None and cur_y is None:
                return
            _require_fields(f"LWPOLYLINE {handle} vertex", {10: cur_x, 20: cur_y})
            assert cur_x is not None and cur_y is not None
            raw_vertices.append((cur_x, cur_y, cur_bulge))
            cur_x = None
            cur_y = None
            cur_bulge = 0.0

        for code, val in pairs:
            if code == 70:
                flags = _parse_int(val, f"LWPOLYLINE {handle} flags")
            elif code == 90:
                parsed_count = _parse_int(val, f"LWPOLYLINE {handle} vertex count")
                if parsed_count < 0:
                    raise DxfParseError(
                        f"Malformed LWPOLYLINE {handle}: vertex count (group code 90) cannot be negative ({parsed_count}).",
                        code="MALFORMED_DXF",
                    )
                if declared_count is not None and declared_count != parsed_count:
                    raise DxfParseError(
                        f"Malformed LWPOLYLINE {handle}: conflicting group code 90 counts ({declared_count} vs {parsed_count}).",
                        code="MALFORMED_DXF",
                    )
                declared_count = parsed_count
            elif code == 38:
                elevation = _parse_float(val, f"LWPOLYLINE {handle} elevation")
            elif code == 10:
                if cur_x is not None or cur_y is not None:
                    flush_lw_vertex()
                cur_x = _parse_float(val, f"LWPOLYLINE {handle} vertex X")
            elif code == 20:
                if cur_y is not None:
                    flush_lw_vertex()
                cur_y = _parse_float(val, f"LWPOLYLINE {handle} vertex Y")
            elif code == 42:
                cur_bulge = _parse_float(val, f"LWPOLYLINE {handle} bulge")
        flush_lw_vertex()

        if declared_count is not None and len(raw_vertices) != declared_count:
            raise DxfParseError(
                f"Malformed LWPOLYLINE {handle}: group code 90 declares {declared_count} vertex(es), "
                f"but found {len(raw_vertices)}.",
                code="MALFORMED_DXF",
            )

        vertices: List[PolylineVertex] = []
        for vx, vy, bulge in raw_vertices:
            wx, wy, wz = ocs_to_wcs((vx, vy, elevation), extrusion)
            vertices.append(PolylineVertex(x=wx, y=wy, z=wz, bulge=bulge))
        return LwPolylineEntity(
            index=index,
            handle=handle,
            layer=layer,
            vertices=tuple(vertices),
            elevation=elevation,
            closed=bool(flags & 1),
            flags=flags,
            extrusion=extrusion,
        )

    if etype == "ARC":
        cx: Optional[float] = None
        cy: Optional[float] = None
        cz = 0.0
        radius: Optional[float] = None
        start_angle: Optional[float] = None
        end_angle: Optional[float] = None
        for code, val in pairs:
            if code == 10:
                cx = _parse_float(val, f"ARC {handle} center X")
            elif code == 20:
                cy = _parse_float(val, f"ARC {handle} center Y")
            elif code == 30:
                cz = _parse_float(val, f"ARC {handle} center Z")
            elif code == 40:
                radius = _parse_float(val, f"ARC {handle} radius")
            elif code == 50:
                start_angle = _parse_float(val, f"ARC {handle} start angle")
            elif code == 51:
                end_angle = _parse_float(val, f"ARC {handle} end angle")
        _require_fields(
            f"ARC {handle}",
            {10: cx, 20: cy, 40: radius, 50: start_angle, 51: end_angle},
        )
        assert (
            cx is not None
            and cy is not None
            and radius is not None
            and start_angle is not None
            and end_angle is not None
        )
        ocs_center = (cx, cy, cz)
        wcs_center = ocs_to_wcs(ocs_center, extrusion)
        return ArcEntity(
            index=index,
            handle=handle,
            layer=layer,
            center=wcs_center,
            ocs_center=ocs_center,
            radius=radius,
            start_angle_deg=start_angle,
            end_angle_deg=end_angle,
            extrusion=extrusion,
        )

    if etype == "CIRCLE":
        cx = None
        cy = None
        cz = 0.0
        radius = None
        for code, val in pairs:
            if code == 10:
                cx = _parse_float(val, f"CIRCLE {handle} center X")
            elif code == 20:
                cy = _parse_float(val, f"CIRCLE {handle} center Y")
            elif code == 30:
                cz = _parse_float(val, f"CIRCLE {handle} center Z")
            elif code == 40:
                radius = _parse_float(val, f"CIRCLE {handle} radius")
        _require_fields(f"CIRCLE {handle}", {10: cx, 20: cy, 40: radius})
        assert cx is not None and cy is not None and radius is not None
        wcs_center = ocs_to_wcs((cx, cy, cz), extrusion)
        return CircleEntity(
            index=index,
            handle=handle,
            layer=layer,
            center=wcs_center,
            radius=radius,
            extrusion=extrusion,
        )

    if etype == "SPLINE":
        flags = 0
        ctrl_pts: List[Point3D] = []
        fit_pts: List[Point3D] = []
        cx_s: Optional[float] = None
        cy_s: Optional[float] = None
        cz_s = 0.0
        fx_s: Optional[float] = None
        fy_s: Optional[float] = None
        fz_s = 0.0

        def flush_ctrl() -> None:
            nonlocal cx_s, cy_s, cz_s
            if cx_s is None and cy_s is None:
                return
            _require_fields(f"SPLINE {handle} control point", {10: cx_s, 20: cy_s})
            assert cx_s is not None and cy_s is not None
            ctrl_pts.append((cx_s, cy_s, cz_s))
            cx_s = None
            cy_s = None
            cz_s = 0.0

        def flush_fit() -> None:
            nonlocal fx_s, fy_s, fz_s
            if fx_s is None and fy_s is None:
                return
            _require_fields(f"SPLINE {handle} fit point", {11: fx_s, 21: fy_s})
            assert fx_s is not None and fy_s is not None
            fit_pts.append((fx_s, fy_s, fz_s))
            fx_s = None
            fy_s = None
            fz_s = 0.0

        for code, val in pairs:
            if code == 70:
                flags = _parse_int(val, f"SPLINE {handle} flags")
            elif code == 10:
                if cx_s is not None or cy_s is not None:
                    flush_ctrl()
                cx_s = _parse_float(val, f"SPLINE {handle} ctrl X")
            elif code == 20:
                if cy_s is not None:
                    flush_ctrl()
                cy_s = _parse_float(val, f"SPLINE {handle} ctrl Y")
            elif code == 30:
                cz_s = _parse_float(val, f"SPLINE {handle} ctrl Z")
            elif code == 11:
                if fx_s is not None or fy_s is not None:
                    flush_fit()
                fx_s = _parse_float(val, f"SPLINE {handle} fit X")
            elif code == 21:
                if fy_s is not None:
                    flush_fit()
                fy_s = _parse_float(val, f"SPLINE {handle} fit Y")
            elif code == 31:
                fz_s = _parse_float(val, f"SPLINE {handle} fit Z")
        flush_ctrl()
        flush_fit()
        return SplineEntity(
            index=index,
            handle=handle,
            layer=layer,
            flags=flags,
            closed=bool(flags & 1),
            control_points=tuple(ctrl_pts),
            fit_points=tuple(fit_pts),
            extrusion=extrusion,
        )

    if etype == "INSERT":
        block_name: Optional[str] = None
        px: Optional[float] = None
        py: Optional[float] = None
        pz = 0.0
        sx = sy = sz = 1.0
        rot = 0.0
        for code, val in pairs:
            if code == 2:
                block_name = val.strip()
            elif code == 10:
                px = _parse_float(val, f"INSERT {handle} X")
            elif code == 20:
                py = _parse_float(val, f"INSERT {handle} Y")
            elif code == 30:
                pz = _parse_float(val, f"INSERT {handle} Z")
            elif code == 41:
                sx = _parse_float(val, f"INSERT {handle} scale X")
            elif code == 42:
                sy = _parse_float(val, f"INSERT {handle} scale Y")
            elif code == 43:
                sz = _parse_float(val, f"INSERT {handle} scale Z")
            elif code == 50:
                rot = _parse_float(val, f"INSERT {handle} rotation")
        _require_fields(f"INSERT {handle}", {2: block_name, 10: px, 20: py})
        assert block_name is not None and px is not None and py is not None
        wcs_pos = ocs_to_wcs((px, py, pz), extrusion)
        return InsertEntity(
            index=index,
            handle=handle,
            layer=layer,
            block_name=block_name,
            position=wcs_pos,
            scale=(sx, sy, sz),
            rotation_deg=rot,
            extrusion=extrusion,
        )

    if etype in ("TEXT", "MTEXT"):
        px = None
        py = None
        pz = 0.0
        chunks: List[str] = []
        primary = ""
        for code, val in pairs:
            if code == 10:
                px = _parse_float(val, f"{etype} {handle} X")
            elif code == 20:
                py = _parse_float(val, f"{etype} {handle} Y")
            elif code == 30:
                pz = _parse_float(val, f"{etype} {handle} Z")
            elif code == 3:
                chunks.append(val)
            elif code == 1:
                primary = val
        _require_fields(f"{etype} {handle}", {10: px, 20: py})
        assert px is not None and py is not None
        pos = ocs_to_wcs((px, py, pz), extrusion) if etype == "TEXT" else (px, py, pz)
        chunks.append(primary)
        return TextEntity(
            index=index,
            handle=handle,
            layer=layer,
            entity_type=etype,
            position=pos,
            text="".join(chunks).strip(),
            extrusion=extrusion,
        )

    return OtherEntity(
        index=index,
        handle=handle,
        layer=layer,
        entity_type=etype,
        extrusion=extrusion,
    )


def _build_polyline(
    header_pairs: List[Tuple[int, str]],
    vertex_pair_lists: List[List[Tuple[int, str]]],
    index: int,
) -> PolylineEntity:
    handle, layer, extrusion = _extract_common(header_pairs, index)
    flags = 0
    elevation = 0.0
    for code, val in header_pairs:
        if code == 70:
            flags = _parse_int(val, f"POLYLINE {handle} flags")
        elif code == 30:
            elevation = _parse_float(val, f"POLYLINE {handle} elevation")

    is_3d = bool(flags & (8 | 16 | 64))
    vertices: List[PolylineVertex] = []
    for v_idx, v_pairs in enumerate(vertex_pair_lists, start=1):
        vx: Optional[float] = None
        vy: Optional[float] = None
        vz: Optional[float] = None
        bulge = 0.0
        for code, val in v_pairs:
            if code == 10:
                vx = _parse_float(val, f"POLYLINE {handle} vertex #{v_idx} X")
            elif code == 20:
                vy = _parse_float(val, f"POLYLINE {handle} vertex #{v_idx} Y")
            elif code == 30:
                vz = _parse_float(val, f"POLYLINE {handle} vertex #{v_idx} Z")
            elif code == 42:
                bulge = _parse_float(val, f"POLYLINE {handle} vertex #{v_idx} bulge")
        _require_fields(f"POLYLINE {handle} vertex #{v_idx}", {10: vx, 20: vy})
        assert vx is not None and vy is not None
        if is_3d:
            # 3D POLYLINE vertices are in WCS; default Z to header elevation if omitted.
            z_wcs = elevation if vz is None else vz
            vertices.append(PolylineVertex(x=vx, y=vy, z=z_wcs, bulge=bulge))
        else:
            # Per DXF spec, 2D POLYLINE vertices lie in the OCS plane Z = header elevation.
            wx, wy, wz = ocs_to_wcs((vx, vy, elevation), extrusion)
            vertices.append(PolylineVertex(x=wx, y=wy, z=wz, bulge=bulge))

    return PolylineEntity(
        index=index,
        handle=handle,
        layer=layer,
        vertices=tuple(vertices),
        elevation=elevation,
        closed=bool(flags & 1),
        flags=flags,
        extrusion=extrusion,
    )


def parse_dxf_text(text: str, source: str = "<memory>", encoding: str = "utf-8") -> DxfDocument:
    """Parse ASCII DXF text into a structured DxfDocument."""
    pairs = list(_iter_group_pairs(text))
    if not pairs:
        raise DxfParseError("DXF input contains no group-code pairs.", code="EMPTY_FILE")

    acadver: Optional[str] = None
    insunits: Optional[int] = None
    has_header = False
    has_entities = False
    entities: List[DxfEntity] = []
    entity_counts: Dict[str, int] = {}
    layers_seen = set()

    in_section = False
    expecting_section_name = False
    current_section: Optional[str] = None
    section_count = 0
    saw_eof = False

    current_var: Optional[str] = None

    entity_index = 0
    current_entity_type: Optional[str] = None
    current_entity_pairs: List[Tuple[int, str]] = []
    in_polyline = False
    polyline_header_pairs: List[Tuple[int, str]] = []
    polyline_vertices: List[List[Tuple[int, str]]] = []
    polyline_index = 0
    in_vertex = False
    current_vertex_pairs: List[Tuple[int, str]] = []

    def record_entity(ent: DxfEntity) -> None:
        entities.append(ent)
        entity_counts[ent.entity_type] = entity_counts.get(ent.entity_type, 0) + 1
        layers_seen.add(ent.layer)

    def flush_current_entity() -> None:
        nonlocal current_entity_type, current_entity_pairs
        if current_entity_type is not None:
            ent = _build_entity(current_entity_type, current_entity_pairs, entity_index)
            record_entity(ent)
            current_entity_type = None
            current_entity_pairs = []

    for code, raw_val, line_no in pairs:
        val = raw_val.strip()
        upper_val = val.upper()

        if code == 0 and upper_val == "EOF":
            saw_eof = True
            break

        if expecting_section_name:
            if code != 2:
                raise DxfParseError(
                    f"Expected section name (group code 2) at line {line_no}, got code {code}.",
                    code="MALFORMED_DXF",
                )
            current_section = upper_val
            expecting_section_name = False
            if current_section == "HEADER":
                has_header = True
                current_var = None
            elif current_section == "ENTITIES":
                has_entities = True
            continue

        if code == 0 and upper_val == "SECTION":
            if in_section:
                raise DxfParseError(
                    f"Nested SECTION encountered at line {line_no} before ENDSEC.",
                    code="MALFORMED_DXF",
                )
            in_section = True
            expecting_section_name = True
            current_section = None
            section_count += 1
            continue

        if code == 0 and upper_val == "ENDSEC":
            if not in_section:
                raise DxfParseError(
                    f"Unexpected ENDSEC at line {line_no} outside of any SECTION.",
                    code="MALFORMED_DXF",
                )
            if current_section == "ENTITIES":
                if in_polyline:
                    raise DxfParseError(
                        f"Truncated POLYLINE before ENDSEC at line {line_no} (missing SEQEND).",
                        code="TRUNCATED_DXF",
                    )
                flush_current_entity()
            in_section = False
            current_section = None
            current_var = None
            continue

        if not in_section:
            continue

        if current_section == "HEADER":
            if code == 9:
                current_var = upper_val
            elif current_var == "$ACADVER" and code == 1:
                acadver = val
            elif current_var == "$INSUNITS" and code == 70:
                insunits = _parse_int(val, "$INSUNITS")
            continue

        if current_section == "ENTITIES":
            if code == 0:
                if in_polyline:
                    if upper_val == "VERTEX":
                        if in_vertex:
                            polyline_vertices.append(current_vertex_pairs)
                        in_vertex = True
                        current_vertex_pairs = []
                    elif upper_val == "SEQEND":
                        if in_vertex:
                            polyline_vertices.append(current_vertex_pairs)
                            in_vertex = False
                            current_vertex_pairs = []
                        ent = _build_polyline(
                            polyline_header_pairs, polyline_vertices, polyline_index
                        )
                        record_entity(ent)
                        in_polyline = False
                        polyline_header_pairs = []
                        polyline_vertices = []
                    else:
                        raise DxfParseError(
                            f"Unexpected entity {upper_val!r} at line {line_no} inside POLYLINE before SEQEND.",
                            code="TRUNCATED_DXF",
                        )
                    continue

                flush_current_entity()
                entity_index += 1
                if upper_val == "POLYLINE":
                    in_polyline = True
                    polyline_index = entity_index
                    polyline_header_pairs = []
                    polyline_vertices = []
                    in_vertex = False
                    current_vertex_pairs = []
                else:
                    current_entity_type = upper_val
                    current_entity_pairs = []
            else:
                if in_polyline:
                    if in_vertex:
                        current_vertex_pairs.append((code, raw_val))
                    else:
                        polyline_header_pairs.append((code, raw_val))
                elif current_entity_type is not None:
                    current_entity_pairs.append((code, raw_val))

    if in_section or expecting_section_name:
        raise DxfParseError(
            "Truncated DXF: unclosed SECTION before end of file.",
            code="TRUNCATED_DXF",
        )
    if section_count == 0 and not saw_eof:
        raise DxfParseError(
            "Malformed DXF: file contains neither SECTION blocks nor an EOF marker.",
            code="MALFORMED_DXF",
        )

    return DxfDocument(
        source=source,
        encoding=encoding,
        acadver=acadver,
        insunits=insunits,
        has_header=has_header,
        has_entities=has_entities,
        entities=tuple(entities),
        entity_counts=dict(sorted(entity_counts.items())),
        layers=tuple(sorted(layers_seen)),
    )


def parse_dxf_bytes(
    raw: bytes,
    source: str = "<memory>",
    max_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> DxfDocument:
    """Decode raw bytes (detecting binary DXF and size limits) and parse ASCII DXF."""
    if not raw:
        raise DxfParseError(f"DXF file is empty: {source}", code="EMPTY_FILE")
    if max_bytes > 0 and len(raw) > max_bytes:
        raise DxfParseError(
            f"DXF file {source} ({len(raw)} bytes) exceeds limit of {max_bytes} bytes.",
            code="FILE_TOO_LARGE",
        )
    if raw.lstrip().startswith(BINARY_DXF_SENTINEL) or b"\x00" in raw[:1024]:
        raise DxfParseError(
            f"Binary DXF is not supported ({source}); export as ASCII DXF first.",
            code="BINARY_DXF",
        )

    try:
        text = raw.decode("utf-8-sig")
        encoding = "utf-8"
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
        encoding = "latin-1"

    return parse_dxf_text(text, source=source, encoding=encoding)


def parse_dxf_file(
    path: Union[str, Path],
    max_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> DxfDocument:
    """Read and parse an ASCII DXF file from disk."""
    file_path = Path(path)
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        raise DxfParseError(f"Cannot read {file_path}: {exc}", code="IO_ERROR") from exc

    if size == 0:
        raise DxfParseError(f"DXF file is empty: {file_path}", code="EMPTY_FILE")
    if max_bytes > 0 and size > max_bytes:
        raise DxfParseError(
            f"DXF file {file_path} ({size} bytes) exceeds limit of {max_bytes} bytes.",
            code="FILE_TOO_LARGE",
        )

    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        raise DxfParseError(f"Cannot read {file_path}: {exc}", code="IO_ERROR") from exc

    return parse_dxf_bytes(raw, source=str(file_path), max_bytes=max_bytes)
