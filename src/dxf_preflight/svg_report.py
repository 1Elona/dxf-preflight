"""Standalone, script-free drawing sheet."""

import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from .metrics import bounds, spans

INK = "#1C1917"
PAPER = "#FAFAF7"
RULES = {
    "OPEN_CONTOUR": "#C62828",
    "MICRO_GAP": "#C62828",
    "DUPLICATE_SEGMENT": "#D97706",
    "NON_PLANAR_Z": "#0E7490",
    "UNEXPLODED_BLOCK": "#6D28D9",
    "ZERO_LENGTH": "#BE185D",
    "UNITS_UNSPECIFIED": "#78716C",
}
ALIASES = {"ZERO_LENGTH_ENTITY": "ZERO_LENGTH", "UNEXPLODED_INSERT": "UNEXPLODED_BLOCK"}


def node(parent, tag, **attrs):
    return ET.SubElement(
        parent, tag, {k.replace("_", "-"): str(v) for k, v in attrs.items()}
    )


def label(root, x, y, value, size=15, color=INK, anchor="start", weight=400):
    text = node(
        root,
        "text",
        x=x,
        y=y,
        fill=color,
        font_size=size,
        text_anchor=anchor,
        font_weight=weight,
    )
    text.text = re.sub(r"[^ -~\u00a0-\ud7ff\ue000-\ufffd]", "?", str(value))


def shorten(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


def render(doc, report, config):
    root = ET.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        viewBox="0 0 1200 760",
        attrib={"font-family": "monospace"},
    )
    node(root, "rect", width=1200, height=760, fill=PAPER)
    node(
        root,
        "path",
        d="M36 105 H1164 M841 105 V692 M36 692 H1164 M866 420 H1164",
        stroke="#BDBAB0",
    )
    label(root, 40, 43, "DXF PREFLIGHT   /   XY WORLD COORDINATES", 14)
    label(root, 40, 82, shorten(Path(report.path).name, 32), 24, weight=700)
    ok = report.passed(strict=config.strict)
    node(
        root,
        "rect",
        x=1056,
        y=32,
        width=108,
        height=48,
        fill="#166534" if ok else "#C62828",
    )
    label(root, 1110, 64, "PASS" if ok else "FAIL", 23, PAPER, "middle", 700)
    label(
        root,
        1030,
        62,
        f"{report.error_count} errors   {report.warn_count} warnings",
        16,
        anchor="end",
    )
    shapes = defaultdict(list)
    points = []
    for e in doc.entities:
        if config.is_layer_ignored(e.layer):
            continue
        for s in spans(e):
            shapes[e.handle].append(s)
            points.extend(s.extrema())
    empty = not points
    points.extend(
        (f.x, f.y) for f in report.findings if f.x is not None and f.y is not None
    )
    b = bounds(points)
    scale = min(
        [
            limit / max(span, 1e-290)
            for limit, span in [(714, b["width"]), (468, b["height"])]
            if span
        ]
        or [1.0]
    )
    left = 436 - scale * b["width"] / 2
    top = 385 - scale * b["height"] / 2

    def xy(p):
        return left + (p[0] - b["min_x"]) * scale, top + (b["max_y"] - p[1]) * scale

    def draw(group, s):
        x, y = xy(s.start)
        u, v = xy(s.end)
        r = s.radius * scale
        if abs(s.sweep) == math.tau:
            cx, cy = xy(s.center)
            return node(group, "circle", cx=cx, cy=cy, r=r)
        cmd = (
            f"A {r} {r} 0 {int(abs(s.sweep) > math.pi)} {int(s.sweep < 0)}"
            if s.center
            else "L"
        )
        return node(group, "path", d=f"M {x} {y} {cmd} {u} {v}")

    geo = node(
        root, "g", fill="none", stroke=INK, stroke_width=1.6, **{"class": "geometry"}
    )
    for parts in shapes.values():
        for s in parts:
            item = draw(geo, s)
            if s.reference:
                item.set("stroke-dasharray", "5 4")
    if empty:
        label(root, 436, 304, "No 2D geometry to plot", 19, anchor="middle")
    elif b["width"] or b["height"]:
        target = 130 / scale
        power = 10.0 ** math.floor(math.log10(target))
        # log10 can round up just below a decade boundary.
        if power > target:
            power /= 10
        length = power
        for factor in (2, 5):
            if factor * power <= target:
                length = factor * power
        node(
            root,
            "path",
            d=f"M52 653 v10 m0 -5 h{length * scale} m0 -5 v10",
            stroke=INK,
            stroke_width=2,
        )
        label(root, 68 + length * scale, 663, f"{length:g} {report.insunits_name}", 14)
    counts = Counter()
    for f in report.findings:
        rule = ALIASES.get(f.rule_id, f.rule_id)
        counts[rule] += 1
        if f.x is None or f.y is None:
            continue
        x, y = xy((f.x, f.y))
        color = RULES[rule]
        group = node(
            root, "g", stroke=color, fill="none", stroke_width=3, **{"class": rule}
        )
        node(group, "title").text = rule
        if rule in ("DUPLICATE_SEGMENT", "NON_PLANAR_Z"):
            for s in shapes[f.handle]:
                if "end_x" in f.details and (
                    s.start != (f.x, f.y)
                    or s.end != (f.details["end_x"], f.details["end_y"])
                ):
                    continue
                draw(group, s).set(
                    "stroke-width", "8" if rule == "DUPLICATE_SEGMENT" else "4"
                )
                if rule == "DUPLICATE_SEGMENT":
                    draw(group, s).attrib.update({"stroke": PAPER, "stroke-width": "2"})
            if rule == "NON_PLANAR_Z":
                node(group, "circle", cx=x, cy=y, r=6)
        elif rule == "UNEXPLODED_BLOCK":
            node(group, "path", d=f"M{x - 16} {y} h32 M{x} {y - 16} v32")
            node(group, "circle", cx=x, cy=y, r=10)
            label(root, x, y + 33, "BLOCK", 13, color, "middle", 700)
        elif rule == "ZERO_LENGTH":
            node(group, "path", d=f"M{x} {y} v-16")
            node(group, "circle", cx=x, cy=y - 16, r=5, fill=color)
        else:
            node(group, "circle", cx=x, cy=y, r=11)
            if rule == "MICRO_GAP":
                u, v = xy((f.details["other_x"], f.details["other_y"]))
                node(group, "circle", cx=u, cy=v, r=11)
                node(group, "path", d=f"M{x} {y} L{u} {v}", stroke_dasharray="4 3")
                node(
                    group,
                    "circle",
                    cx=(x + u) / 2,
                    cy=(y + v) / 2,
                    r=17,
                    stroke_dasharray="4 4",
                    stroke_width=1.5,
                )
    label(root, 868, 144, "DEFECT", 14, weight=700)
    label(root, 1160, 144, "COUNT", 14, anchor="end", weight=700)
    for i, (rule, color) in enumerate(RULES.items()):
        y = 183 + 35 * i
        node(root, "circle", cx=877, cy=y - 5, r=5, fill=color)
        label(root, 896, y, rule, 15)
        label(root, 1160, y, counts[rule], 16, anchor="end", weight=700)
    m = report.metrics
    box = m["bbox"]
    rows = [
        (
            "BOUNDS  /  " + report.insunits_name,
            f"{box['width']:.5g} × {box['height']:.5g}",
        ),
        ("CUT LENGTH", f"{m['total_cut_length']:.7g}"),
        ("ESTIMATED PIERCES", m["pierces"]),
    ]
    for i, (name, value) in enumerate(rows):
        label(root, 868, 454 + 79 * i, name.upper(), 14)
        label(
            root,
            868,
            488 + 79 * i,
            value,
            19 if len(str(value)) > 17 else 25,
            weight=700,
        )
    label(root, 40, 732, m["note"], 14)
    label(root, 1160, 732, "2love41 Studio", 14, anchor="end")
    visible = [
        (name, row)
        for name, row in m["layers"].items()
        if name.isprintable() and "/" not in name and "\\" not in name
    ]
    for i, (name, row) in enumerate(visible[:2]):
        label(root, 386, 649 + i * 23, shorten(name, 12), 13, weight=700)
        label(
            root,
            569,
            649 + i * 23,
            "1 entity" if row["entities"] == 1 else f"{row['entities']} entities",
            13,
        )
        label(root, 709, 649 + i * 23, f"L {row['cut_length']:.5g}", 13)
    node(root, "desc").text = "\n".join(
        f"{name}: {row['entities']} entities, length {row['cut_length']:.8g}"
        for name, row in visible
    )
    return ET.tostring(root, encoding="unicode") + "\n"
