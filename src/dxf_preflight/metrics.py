"""Shared planar primitives for shop estimates and SVG."""

import math
from dataclasses import dataclass

from .parser import (
    ArcEntity,
    CircleEntity,
    LineEntity,
    LwPolylineEntity,
    PolylineEntity,
    SplineEntity,
    ocs_to_wcs,
)

NOTE = "SPLINE and tilted curves are reference only. Duplicates included."


@dataclass(frozen=True)
class Span:
    start: tuple
    end: tuple
    center: tuple = ()
    radius: float = 0.0
    sweep: float = 0.0
    reference: bool = False

    def length(self):
        if self.reference:
            return 0.0
        return (
            self.radius * abs(self.sweep)
            if self.center
            else math.dist(self.start, self.end)
        )

    def extrema(self):
        yield self.start
        yield self.end
        if self.center:
            x, y = self.center
            angle = math.atan2(self.start[1] - y, self.start[0] - x)
            direction = 1 if self.sweep > 0 else -1
            for i, (dx, dy) in enumerate(((1, 0), (0, 1), (-1, 0), (0, -1))):
                if ((i * math.pi / 2 - angle) * direction) % math.tau <= abs(
                    self.sweep
                ):
                    yield x + dx * self.radius, y + dy * self.radius


def bulged(a, b, k):
    chord = math.dist(a, b)
    if not k or not chord:
        return Span(a, b)
    # A tiny sagitta can fall below coordinate precision. Keep an arc
    # command and chord-equivalent length without overflowing its center.
    if abs(k) < 1e-15:
        k = math.copysign(1e-15, k)
    offset = (1 / k - k) / 4
    x, y = a
    u, v = b
    center = ((x + u) / 2 - (v - y) * offset, (y + v) / 2 + (u - x) * offset)
    return Span(a, b, center, chord * (abs(k) + 1 / abs(k)) / 4, 4 * math.atan(k))


def spans(e):
    direction = -1 if e.extrusion[2] < 0 else 1
    tilted = math.hypot(*e.extrusion[:2]) > 1e-9 * math.hypot(*e.extrusion)
    if isinstance(e, LineEntity):
        yield Span(e.start[:2], e.end[:2])
    elif isinstance(e, (ArcEntity, CircleEntity)):
        arc = isinstance(e, ArcEntity)
        sweep = math.radians(e.sweep_deg()) if arc else math.tau
        if e.radius <= 0:
            return
        r = e.radius
        if tilted:
            initial = math.radians(e.start_angle_deg) if arc else 0

            def point(i):
                a = initial + sweep * i / 128
                dx, dy, _ = ocs_to_wcs(
                    (r * math.cos(a), r * math.sin(a), 0), e.extrusion
                )
                return e.center[0] + dx, e.center[1] + dy

            for i in range(128):
                yield Span(point(i), point(i + 1), reference=True)
        else:
            p = (e.center[0] + r, e.center[1])
            yield Span(
                e.start_point()[:2] if arc else p,
                e.end_point()[:2] if arc else p,
                e.center[:2],
                r,
                direction * sweep,
            )
    elif isinstance(e, (LwPolylineEntity, PolylineEntity)):
        vs = e.vertices
        for a, b in zip(vs, vs[1:] + (vs[:1] if e.closed else ())):
            p, q = (a.x, a.y), (b.x, b.y)
            if tilted and a.bulge:
                yield Span(p, q, reference=True)
            else:
                yield bulged(p, q, direction * a.bulge)
    elif isinstance(e, SplineEntity):
        pts = e.control_points if len(e.control_points) >= 2 else e.fit_points
        for a, b in zip(pts, pts[1:] + (pts[:1] if e.closed else ())):
            yield Span(a[:2], b[:2], reference=True)


def bounds(points):
    points = iter(points)
    left, bottom = right, top = next(points, (0.0, 0.0))
    for x, y in points:
        left, right = min(left, x), max(right, x)
        bottom, top = min(bottom, y), max(top, y)
    return {
        "min_x": left,
        "min_y": bottom,
        "max_x": right,
        "max_y": top,
        "width": right - left,
        "height": top - bottom,
    }


def components(edges, tol):
    """Join both ends of each edge and neighboring endpoints in XY."""
    parents = list(range(len(edges)))

    def root(i):
        while i != parents[i]:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    grid = {}
    cell = max(tol, 1e-6)
    for i, edge in enumerate(edges):
        for p in edge:
            x, y = (math.floor(v / cell) for v in p)
            for u in range(x - 1, x + 2):
                for v in range(y - 1, y + 2):
                    for q, j in grid.get((u, v), ()):
                        if math.dist(p, q) <= tol:
                            parents[root(j)] = root(i)
            grid.setdefault((x, y), []).append((p, i))
    return len({root(i) for i in range(len(edges))})


def measure(entities, tol):
    layers = {}
    edges = []
    loops = 0
    cuts = []
    for e in entities:
        layer = layers.setdefault(e.layer, {"entities": 0, "cut_length": 0.0})
        layer["entities"] += 1
        parts = [s for s in spans(e) if s.length() > 0]
        if not parts:
            continue
        cuts.extend(parts)
        layer["cut_length"] += math.fsum(s.length() for s in parts)
        if getattr(e, "closed", False) or abs(parts[0].sweep) == math.tau:
            loops += 1
        else:
            edges.append((parts[0].start, parts[-1].end))
    return {
        "total_cut_length": math.fsum(s.length() for s in cuts),
        "pierces": loops + components(edges, tol),
        "bbox": bounds(p for s in cuts for p in s.extrema()),
        "layers": dict(sorted(layers.items())),
        "note": NOTE,
    }
