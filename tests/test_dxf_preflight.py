"""Comprehensive unit and CLI integration tests for dxf-preflight."""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PACKAGE_ROOT / "src"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dxf_preflight import (  # noqa: E402
    CheckConfig,
    DxfParseError,
    parse_dxf_bytes,
    parse_dxf_file,
    parse_dxf_text,
    run_checks,
)
from dxf_preflight.formatters import format_json, format_markdown, format_text  # noqa: E402
from dxf_preflight.svg_report import render


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR)
    return subprocess.run(
        [sys.executable, "-m", "dxf_preflight", *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


class TestDxfParser(unittest.TestCase):
    def test_parse_clean_flange_lines_and_circles(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "01_clean_flange_lines.dxf")
        self.assertEqual(doc.acadver, "AC1015")
        self.assertEqual(doc.insunits, 4)
        self.assertEqual(doc.entity_counts, {"CIRCLE": 2, "LINE": 4})
        self.assertEqual(doc.layers, ("CUT",))

    def test_parse_crlf_and_latin1_layer_name(self) -> None:
        raw_dxf = (
            "0\r\nSECTION\r\n2\r\nHEADER\r\n9\r\n$INSUNITS\r\n70\r\n4\r\n0\r\nENDSEC\r\n"
            "0\r\nSECTION\r\n2\r\nENTITIES\r\n"
            "0\r\nCIRCLE\r\n5\r\nA1\r\n8\r\nSCHNITT_ÄÖÜ\r\n10\r\n10.0\r\n20\r\n10.0\r\n30\r\n0.0\r\n40\r\n5.0\r\n"
            "0\r\nENDSEC\r\n0\r\nEOF\r\n"
        ).encode("latin-1")
        doc = parse_dxf_bytes(raw_dxf, source="latin1.dxf")
        self.assertEqual(doc.encoding, "latin-1")
        self.assertEqual(doc.layers, ("SCHNITT_ÄÖÜ",))
        report = run_checks(doc)
        self.assertTrue(report.passed(strict=True))

    def test_parse_legacy_polyline_vertex_seqend_closed(self) -> None:
        dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "POLYLINE", "5", "P1", "8", "CUT", "70", "1", "30", "0.0",
                "0", "VERTEX", "8", "CUT", "10", "0.0", "20", "0.0", "30", "0.0",
                "0", "VERTEX", "8", "CUT", "10", "50.0", "20", "0.0", "30", "0.0",
                "0", "VERTEX", "8", "CUT", "10", "50.0", "20", "25.0", "30", "0.0",
                "0", "VERTEX", "8", "CUT", "10", "0.0", "20", "25.0", "30", "0.0",
                "0", "SEQEND",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(dxf, source="legacy_polyline.dxf")
        self.assertEqual(doc.entity_counts, {"POLYLINE": 1})
        report = run_checks(doc)
        self.assertEqual(report.error_count, 0)
        self.assertEqual(report.warn_count, 0)

    def test_binary_dxf_raises_binary_error(self) -> None:
        with self.assertRaises(DxfParseError) as ctx:
            parse_dxf_file(FIXTURES_DIR / "08_binary_dxf_header.dxf")
        self.assertEqual(ctx.exception.code, "BINARY_DXF")

    def test_truncated_dxf_raises_truncated_error(self) -> None:
        with self.assertRaises(DxfParseError) as ctx:
            parse_dxf_file(FIXTURES_DIR / "09_truncated_corrupt.dxf")
        self.assertEqual(ctx.exception.code, "TRUNCATED_DXF")

    def test_file_size_guard_rejects_oversized_input(self) -> None:
        raw = (FIXTURES_DIR / "01_clean_flange_lines.dxf").read_bytes()
        with self.assertRaises(DxfParseError) as ctx:
            parse_dxf_bytes(raw, source="big.dxf", max_bytes=32)
        self.assertEqual(ctx.exception.code, "FILE_TOO_LARGE")

    def test_missing_required_circle_center_raises_malformed(self) -> None:
        bad_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "CIRCLE", "5", "B1", "8", "CUT", "40", "10.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with self.assertRaises(DxfParseError) as ctx:
            parse_dxf_text(bad_dxf, source="bad.dxf")
        self.assertEqual(ctx.exception.code, "MALFORMED_DXF")

    def test_missing_required_line_endpoint_raises_malformed(self) -> None:
        bad_line = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "LINE", "5", "B2", "8", "CUT", "10", "0.0", "20", "0.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with self.assertRaises(DxfParseError) as ctx:
            parse_dxf_text(bad_line, source="bad_line.dxf")
        self.assertEqual(ctx.exception.code, "MALFORMED_DXF")

    def test_huge_coordinate_rejected_without_overflow_traceback(self) -> None:
        huge_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "LINE", "5", "H1", "8", "CUT",
                "10", "1e308", "20", "0.0", "30", "0.0",
                "11", "0.0", "21", "0.0", "31", "0.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with self.assertRaises(DxfParseError) as ctx:
            parse_dxf_text(huge_dxf, source="huge.dxf")
        self.assertEqual(ctx.exception.code, "VALUE_OUT_OF_RANGE")

    def test_lwpolyline_group_90_vertex_count_validation(self) -> None:
        def make_lw(code90: str) -> str:
            return "\n".join(
                [
                    "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                    "0", "SECTION", "2", "ENTITIES",
                    "0", "LWPOLYLINE", "90", code90, "70", "1",
                    "10", "0", "20", "0",
                    "10", "10", "20", "0",
                    "10", "10", "20", "10",
                    "0", "ENDSEC", "0", "EOF",
                ]
            )

        # Matching count 90=3 with 3 vertices passes cleanly
        doc_ok = parse_dxf_text(make_lw("3"), source="count3.dxf")
        self.assertTrue(run_checks(doc_ok).passed(strict=True))

        # Over-declared (90=4 vs 3 vertices), under-declared (90=2 vs 3 vertices), negative, non-int
        for bad_count in ("4", "2", "-1", "abc"):
            with self.subTest(code90=bad_count):
                with self.assertRaises(DxfParseError) as ctx:
                    parse_dxf_text(make_lw(bad_count), source=f"count_{bad_count}.dxf")
                self.assertEqual(ctx.exception.code, "MALFORMED_DXF")


class TestPreflightChecks(unittest.TestCase):
    def test_clean_closed_square_flange_passes(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "01_clean_flange_lines.dxf")
        report = run_checks(doc)
        self.assertEqual(report.findings, ())
        self.assertTrue(report.passed(strict=True))

    def test_clean_lwpolyline_and_arc_line_slot_passes(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "02_clean_lwpolyline_slot.dxf")
        report = run_checks(doc)
        self.assertEqual(report.findings, ())
        self.assertEqual(report.entity_counts.get("ARC"), 2)
        self.assertEqual(report.entity_counts.get("TEXT"), 1)
        self.assertTrue(report.passed(strict=True))

    def test_open_contour_and_exact_micro_gap_distance(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "03_micro_gap_and_open.dxf")
        report = run_checks(doc, CheckConfig(gap_tol=0.5, snap_tol=1e-4))
        micro_gaps = [f for f in report.findings if f.rule_id == "MICRO_GAP"]
        open_ends = [f for f in report.findings if f.rule_id == "OPEN_CONTOUR"]
        self.assertEqual(len(micro_gaps), 1)
        self.assertAlmostEqual(micro_gaps[0].details["gap_distance"], 0.25, places=6)
        self.assertEqual(len(open_ends), 2)
        self.assertFalse(report.passed())

    def test_exact_and_reversed_duplicate_segments_and_circle(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "04_duplicates_exact_and_reversed.dxf")
        report = run_checks(doc)
        dups = [f for f in report.findings if f.rule_id == "DUPLICATE_SEGMENT"]
        self.assertEqual(len(dups), 3)
        orientations = {
            f.details.get("orientation") for f in dups if f.entity_type == "LINE"
        }
        self.assertEqual(orientations, {"identical", "reversed"})
        circle_dups = [f for f in dups if f.entity_type == "CIRCLE"]
        self.assertEqual(len(circle_dups), 1)
        self.assertEqual(circle_dups[0].handle, "408")

    def test_zero_length_and_non_planar_z_drift(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "05_zero_length_and_z_drift.dxf")
        report = run_checks(doc)
        rules = [f.rule_id for f in report.findings]
        self.assertEqual(rules.count("ZERO_LENGTH_ENTITY"), 2)
        self.assertEqual(rules.count("NON_PLANAR_Z"), 1)
        z_finding = [f for f in report.findings if f.rule_id == "NON_PLANAR_Z"][0]
        self.assertAlmostEqual(z_finding.z or 0.0, 1.25, places=6)
        self.assertEqual(z_finding.handle, "504")

    def test_unexploded_insert_and_missing_units(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "06_unexploded_insert_no_units.dxf")
        report = run_checks(doc)
        by_rule = {f.rule_id: f for f in report.findings}
        self.assertIn("UNEXPLODED_INSERT", by_rule)
        self.assertIn("UNITS_UNSPECIFIED", by_rule)
        self.assertEqual(by_rule["UNEXPLODED_INSERT"].severity, "ERROR")
        self.assertEqual(by_rule["UNEXPLODED_INSERT"].details["block_name"], "M6_BOLT_PATTERN")
        self.assertEqual(by_rule["UNITS_UNSPECIFIED"].severity, "WARN")
        self.assertFalse(report.passed(strict=False))

    def test_ignore_layer_filter_clears_non_cut_layers(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "07_ignore_layer_defects.dxf")
        raw_report = run_checks(doc)
        self.assertFalse(raw_report.passed())
        self.assertGreaterEqual(raw_report.error_count, 3)

        filtered = run_checks(
            doc, CheckConfig(ignore_layers=frozenset({"dim", "TITLEBLOCK"}))
        )
        self.assertTrue(filtered.passed(strict=True))
        self.assertEqual(filtered.ignored_layers, ("DIM", "TITLEBLOCK"))

    def test_duplicate_arc_detected(self) -> None:
        dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "ARC", "5", "A1", "8", "CUT", "10", "0", "20", "0", "30", "0", "40", "10", "50", "0", "51", "180",
                "0", "ARC", "5", "A2", "8", "CUT", "10", "0", "20", "0", "30", "0", "40", "10", "50", "0", "51", "180",
                "0", "ARC", "5", "A3", "8", "CUT", "10", "0", "20", "0", "30", "0", "40", "10", "50", "180", "51", "360",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(dxf, source="dup_arc.dxf")
        report = run_checks(doc)
        dups = [f for f in report.findings if f.rule_id == "DUPLICATE_SEGMENT"]
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0].entity_type, "ARC")
        self.assertEqual(dups[0].handle, "A2")

    def test_legacy_2d_polyline_header_elevation_triggers_non_planar_z(self) -> None:
        helev_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "POLYLINE", "5", "HE1", "8", "CUT", "66", "1", "70", "1", "30", "5.0",
                "0", "VERTEX", "8", "CUT", "10", "0.0", "20", "0.0", "30", "0.0",
                "0", "VERTEX", "8", "CUT", "10", "10.0", "20", "0.0", "30", "0.0",
                "0", "VERTEX", "8", "CUT", "10", "10.0", "20", "10.0", "30", "0.0",
                "0", "SEQEND",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(helev_dxf, source="helev.dxf")
        report = run_checks(doc)
        self.assertFalse(report.passed())
        rules = [f.rule_id for f in report.findings]
        self.assertEqual(rules, ["NON_PLANAR_Z"])
        self.assertAlmostEqual(report.findings[0].z or 0.0, 5.0, places=6)

    def test_ocs_arc_negative_z_normal_closes_with_wcs_line(self) -> None:
        ocs_closed = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "ARC", "5", "A1", "8", "CUT",
                "10", "0.0", "20", "0.0", "30", "0.0", "40", "10.0",
                "50", "0.0", "51", "90.0",
                "210", "0.0", "220", "0.0", "230", "-1.0",
                "0", "LINE", "5", "L1", "8", "CUT",
                "10", "-10.0", "20", "0.0", "30", "0.0",
                "11", "0.0", "21", "10.0", "31", "0.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(ocs_closed, source="ocs.dxf")
        report = run_checks(doc)
        self.assertEqual(report.findings, ())
        self.assertTrue(report.passed(strict=True))

    def test_ocs_arc_negative_z_normal_open_against_wrong_quadrant_line(self) -> None:
        ocs_open = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "ARC", "5", "A1", "8", "CUT",
                "10", "0.0", "20", "0.0", "30", "0.0", "40", "10.0",
                "50", "0.0", "51", "90.0",
                "210", "0.0", "220", "0.0", "230", "-1.0",
                "0", "LINE", "5", "L1", "8", "CUT",
                "10", "10.0", "20", "0.0", "30", "0.0",
                "11", "0.0", "21", "10.0", "31", "0.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(ocs_open, source="ocsw.dxf")
        report = run_checks(doc)
        self.assertFalse(report.passed())
        self.assertEqual(
            [f.rule_id for f in report.findings], ["OPEN_CONTOUR", "OPEN_CONTOUR"]
        )

    def test_ocs_negative_z_duplicate_circle_and_lwpolyline(self) -> None:
        dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "CIRCLE", "5", "C1", "8", "CUT",
                "10", "-10.0", "20", "5.0", "30", "0.0", "40", "4.0",
                "0", "CIRCLE", "5", "C2", "8", "CUT",
                "10", "10.0", "20", "5.0", "30", "0.0", "40", "4.0",
                "210", "0.0", "220", "0.0", "230", "-1.0",
                "0", "LWPOLYLINE", "5", "LW1", "8", "CUT", "70", "0",
                "210", "0.0", "220", "0.0", "230", "-1.0",
                "10", "0.0", "20", "0.0",
                "10", "10.0", "20", "0.0",
                "0", "LINE", "5", "LW2", "8", "CUT",
                "10", "-10.0", "20", "0.0", "30", "0.0",
                "11", "0.0", "21", "0.0", "31", "0.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(dxf, source="ocs_dup.dxf")
        report = run_checks(doc)
        dups = [f for f in report.findings if f.rule_id == "DUPLICATE_SEGMENT"]
        self.assertEqual(len(dups), 2)

    def test_tiny_extrusion_tilt_triggers_non_planar_z(self) -> None:
        tinytilt_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "ARC", "5", "T1", "8", "CUT",
                "10", "0.0", "20", "0.0", "30", "0.0", "40", "10.0",
                "50", "0.0", "51", "90.0",
                "210", "0.00001", "220", "0.0", "230", "1.0",
                "0", "LINE", "5", "T2", "8", "CUT",
                "10", "10.0", "20", "0.0", "30", "0.0",
                "11", "0.0", "21", "10.0", "31", "0.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(tinytilt_dxf, source="tinytilt.dxf")
        report = run_checks(doc)
        self.assertFalse(report.passed())
        rules = [f.rule_id for f in report.findings]
        self.assertIn("NON_PLANAR_Z", rules)

    def test_open_spline_detected_as_open_contour(self) -> None:
        dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "SPLINE", "5", "SP1", "8", "CUT", "70", "8",
                "10", "0.0", "20", "0.0", "30", "0.0",
                "10", "20.0", "20", "15.0", "30", "0.0",
                "10", "40.0", "20", "0.0", "30", "0.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        doc = parse_dxf_text(dxf, source="open_spline.dxf")
        report = run_checks(doc)
        self.assertEqual([f.rule_id for f in report.findings], ["OPEN_CONTOUR", "OPEN_CONTOUR"])

    def test_json_and_markdown_output_are_deterministic(self) -> None:
        doc = parse_dxf_file(FIXTURES_DIR / "03_micro_gap_and_open.dxf")
        cfg = CheckConfig()
        r1 = run_checks(doc, cfg)
        r2 = run_checks(doc, cfg)

        j1 = format_json([r1], cfg, "0.1.0")
        j2 = format_json([r2], cfg, "0.1.0")
        self.assertEqual(j1, j2)
        parsed = json.loads(j1)
        self.assertEqual(parsed["schema_version"], "1.0")
        self.assertEqual(parsed["summary"]["errors"], 3)
        self.assertEqual(parsed["files"][0]["passed"], False)

        m1 = format_markdown([r1], cfg)
        m2 = format_markdown([r2], cfg)
        self.assertEqual(m1, m2)
        self.assertIn("| `MICRO_GAP` |", m1)
        self.assertIn("# DXF Preflight Report", m1)

        t1 = format_text([r1], cfg)
        self.assertIn("[FAIL]", t1)


class TestCliSubprocess(unittest.TestCase):
    def test_cli_exit_0_on_clean_fixtures(self) -> None:
        res = _run_cli(
            "check",
            str(FIXTURES_DIR / "01_clean_flange_lines.dxf"),
            str(FIXTURES_DIR / "02_clean_lwpolyline_slot.dxf"),
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr + res.stdout)
        self.assertIn("2 file(s) checked, 2 passed, 0 failed", res.stdout)

    def test_cli_exit_1_on_defect_fixture_and_json_format(self) -> None:
        res = _run_cli(
            "check",
            str(FIXTURES_DIR / "03_micro_gap_and_open.dxf"),
            "--format",
            "json",
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertEqual(data["summary"]["files_failed"], 1)
        self.assertEqual(data["summary"]["errors"], 3)

    def test_cli_exit_1_on_insert_and_missing_units(self) -> None:
        res = _run_cli("check", str(FIXTURES_DIR / "06_unexploded_insert_no_units.dxf"))
        self.assertEqual(res.returncode, 1)
        self.assertIn("UNEXPLODED_INSERT", res.stdout)
        self.assertIn("UNITS_UNSPECIFIED", res.stdout)

    def test_cli_strict_promotes_warning_only_file_to_exit_1(self) -> None:
        warn_only_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "0", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "CIRCLE", "5", "C1", "8", "CUT", "10", "0", "20", "0", "30", "0", "40", "10",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "unitless.dxf"
            p.write_text(warn_only_dxf, encoding="utf-8")
            res_default = _run_cli("check", str(p))
            self.assertEqual(res_default.returncode, 0)
            res_strict = _run_cli("check", str(p), "--strict")
            self.assertEqual(res_strict.returncode, 1)

    def test_cli_ignore_layer_flag_passes(self) -> None:
        res = _run_cli(
            "check",
            str(FIXTURES_DIR / "07_ignore_layer_defects.dxf"),
            "--ignore-layer",
            "DIM,TITLEBLOCK",
            "--format",
            "markdown",
        )
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("## [PASS]", res.stdout)

    def test_cli_directory_scan_sorted_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "nested"
            sub.mkdir()
            clean1 = (FIXTURES_DIR / "01_clean_flange_lines.dxf").read_text(encoding="utf-8")
            clean2 = (FIXTURES_DIR / "02_clean_lwpolyline_slot.dxf").read_text(encoding="utf-8")
            (Path(tmp) / "b_part.dxf").write_text(clean2, encoding="utf-8")
            (sub / "a_part.dxf").write_text(clean1, encoding="utf-8")
            res = _run_cli("check", tmp, "--format", "json")
            self.assertEqual(res.returncode, 0, msg=res.stderr + res.stdout)
            data = json.loads(res.stdout)
            self.assertEqual(data["summary"]["files_checked"], 2)
            self.assertEqual(data["summary"]["files_passed"], 2)
            paths = [f["path"] for f in data["files"]]
            self.assertEqual(paths, sorted(paths))

    def test_cli_rejects_nan_and_inf_numeric_flags_with_exit_2(self) -> None:
        elev_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "LWPOLYLINE", "5", "E1", "8", "CUT", "70", "1", "38", "3.0",
                "10", "0.0", "20", "0.0",
                "10", "10.0", "20", "0.0",
                "10", "10.0", "20", "10.0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "elev.dxf"
            p.write_text(elev_dxf, encoding="utf-8")

            res_nan = _run_cli("check", str(p), "--z-tol", "nan")
            self.assertEqual(res_nan.returncode, 2)
            self.assertIn("finite", res_nan.stderr.lower())

            res_inf = _run_cli("check", str(p), "--max-size-mb", "inf")
            self.assertEqual(res_inf.returncode, 2)
            self.assertIn("finite", res_inf.stderr.lower())

            res_gap_inf = _run_cli("check", str(p), "--gap-tol", "inf")
            self.assertEqual(res_gap_inf.returncode, 2)

            res_snap_nan = _run_cli("check", str(p), "--snap-tol", "nan")
            self.assertEqual(res_snap_nan.returncode, 2)

    def test_cli_exit_2_on_missing_required_coords_and_huge_coords(self) -> None:
        bad_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "CIRCLE", "40", "10",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        huge_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "LINE", "10", "1e308", "20", "0", "11", "0", "21", "0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            p_bad = Path(tmp) / "bad.dxf"
            p_bad.write_text(bad_dxf, encoding="utf-8")
            res_bad = _run_cli("check", str(p_bad))
            self.assertEqual(res_bad.returncode, 2)
            self.assertIn("MALFORMED_DXF", res_bad.stderr)
            self.assertNotIn("Traceback", res_bad.stderr)

            p_huge = Path(tmp) / "huge.dxf"
            p_huge.write_text(huge_dxf, encoding="utf-8")
            res_huge = _run_cli("check", str(p_huge))
            self.assertEqual(res_huge.returncode, 2)
            self.assertIn("VALUE_OUT_OF_RANGE", res_huge.stderr)
            self.assertNotIn("Traceback", res_huge.stderr)

    def test_cli_lwpolyline_group_90_mismatch_exits_2_and_exact_exits_0(self) -> None:
        template = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "LWPOLYLINE", "90", "{n}", "70", "1",
                "10", "0", "20", "0",
                "10", "10", "20", "0",
                "10", "10", "20", "10",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            p4 = Path(tmp) / "count4.dxf"
            p2 = Path(tmp) / "count2.dxf"
            p3 = Path(tmp) / "count3.dxf"
            pneg = Path(tmp) / "count_neg.dxf"
            pabc = Path(tmp) / "count_abc.dxf"
            p4.write_text(template.format(n="4"), encoding="utf-8")
            p2.write_text(template.format(n="2"), encoding="utf-8")
            p3.write_text(template.format(n="3"), encoding="utf-8")
            pneg.write_text(template.format(n="-1"), encoding="utf-8")
            pabc.write_text(template.format(n="abc"), encoding="utf-8")

            for bad_path in (p4, p2, pneg, pabc):
                res = _run_cli("check", str(bad_path))
                self.assertEqual(res.returncode, 2, msg=f"{bad_path.name}: {res.stdout}{res.stderr}")
                self.assertIn("MALFORMED_DXF", res.stderr)

            res_ok = _run_cli("check", str(p3))
            self.assertEqual(res_ok.returncode, 0, msg=res_ok.stdout + res_ok.stderr)

    def test_cli_exit_1_on_legacy_polyline_elev_ocs_open_and_tinytilt(self) -> None:
        helev_dxf = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "POLYLINE", "66", "1", "70", "1", "30", "5",
                "0", "VERTEX", "10", "0", "20", "0", "30", "0",
                "0", "VERTEX", "10", "10", "20", "0", "30", "0",
                "0", "VERTEX", "10", "10", "20", "10", "30", "0",
                "0", "SEQEND",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        ocs_closed = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "ARC", "10", "0", "20", "0", "30", "0", "40", "10", "50", "0", "51", "90",
                "210", "0", "220", "0", "230", "-1",
                "0", "LINE", "10", "-10", "20", "0", "30", "0", "11", "0", "21", "10", "31", "0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        ocs_open = ocs_closed.replace("10\n-10\n", "10\n10\n")
        tinytilt = "\n".join(
            [
                "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
                "0", "SECTION", "2", "ENTITIES",
                "0", "ARC", "10", "0", "20", "0", "30", "0", "40", "10", "50", "0", "51", "90",
                "210", "0.00001", "220", "0", "230", "1",
                "0", "LINE", "10", "10", "20", "0", "30", "0", "11", "0", "21", "10", "31", "0",
                "0", "ENDSEC", "0", "EOF",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            p_helev = Path(tmp) / "helev.dxf"
            p_ocs = Path(tmp) / "ocs.dxf"
            p_ocsw = Path(tmp) / "ocsw.dxf"
            p_tilt = Path(tmp) / "tinytilt.dxf"
            p_helev.write_text(helev_dxf, encoding="utf-8")
            p_ocs.write_text(ocs_closed, encoding="utf-8")
            p_ocsw.write_text(ocs_open, encoding="utf-8")
            p_tilt.write_text(tinytilt, encoding="utf-8")

            r_helev = _run_cli("check", str(p_helev))
            self.assertEqual(r_helev.returncode, 1)
            self.assertIn("NON_PLANAR_Z", r_helev.stdout)

            r_ocs = _run_cli("check", str(p_ocs))
            self.assertEqual(r_ocs.returncode, 0, msg=r_ocs.stdout + r_ocs.stderr)

            r_ocsw = _run_cli("check", str(p_ocsw))
            self.assertEqual(r_ocsw.returncode, 1)
            self.assertIn("OPEN_CONTOUR", r_ocsw.stdout)

            r_tilt = _run_cli("check", str(p_tilt))
            self.assertEqual(r_tilt.returncode, 1)
            self.assertIn("NON_PLANAR_Z", r_tilt.stdout)

    def test_cli_exit_2_on_binary_and_corrupt_dxf(self) -> None:
        res_bin = _run_cli("check", str(FIXTURES_DIR / "08_binary_dxf_header.dxf"))
        self.assertEqual(res_bin.returncode, 2)
        self.assertIn("BINARY_DXF", res_bin.stderr)

        res_corrupt = _run_cli("check", str(FIXTURES_DIR / "09_truncated_corrupt.dxf"))
        self.assertEqual(res_corrupt.returncode, 2)
        self.assertIn("TRUNCATED_DXF", res_corrupt.stderr)


class ShopTests(unittest.TestCase):
    arc = "0 ARC 10 0 20 0 40 2 50 315 51 45"
    half = "0 LWPOLYLINE 90 2 10 0 20 0 42 1 10 4 20 0"
    line = "0 LINE 10 0 20 0 11 3 21 4"

    def doc(self, body):
        return parse_dxf_text(
            "\n".join(("0 SECTION 2 ENTITIES " + body + " 0 ENDSEC 0 EOF").split())
            + "\n",
            source="/tmp/parts/a&b.dxf",
        )

    def stats(self, body):
        return run_checks(self.doc(body)).metrics

    def svg(self, body):
        doc = self.doc(body)
        svg = render(doc, run_checks(doc), CheckConfig())
        ET.fromstring(svg)
        return svg

    def test_version(self):
        self.assertEqual(_run_cli("--version").stdout.strip(), "dxf-preflight 0.2.0")

    def test_wrap_arc(self):
        m = self.stats(self.arc)
        self.assertAlmostEqual(m["total_cut_length"], math.pi)
        self.assertEqual(m["bbox"]["max_x"], 2)
        self.assertAlmostEqual(m["bbox"]["height"], math.sqrt(8))
        self.assertEqual(m["pierces"], 1)

    def test_mirror_arc(self):
        m = self.stats(self.arc + " 210 0 220 0 230 -1")
        self.assertEqual(m["bbox"]["min_x"], -2)

    def test_circle(self):
        m = self.stats("0 CIRCLE 10 1 20 2 40 4")
        self.assertAlmostEqual(m["total_cut_length"], 8 * math.pi)
        self.assertEqual(
            m["bbox"], dict(min_x=-3, min_y=-2, max_x=5, max_y=6, width=8, height=8)
        )

    def test_bulge(self):
        m = self.stats(self.half)
        self.assertAlmostEqual(m["total_cut_length"], 2 * math.pi)
        self.assertEqual(m["bbox"]["min_y"], -2)

    def test_major_bulge(self):
        m = self.stats(self.half.replace("42 1", "42 -2"))
        self.assertAlmostEqual(m["bbox"]["max_y"], 4)
        self.assertEqual(m["bbox"]["width"], 5)
        self.assertAlmostEqual(m["total_cut_length"], 10 * math.atan(2))

    def test_legacy(self):
        body = "0 POLYLINE 70 1 0 VERTEX 10 0 20 0 42 1 0 VERTEX 10 4 20 0 0 SEQEND"
        self.assertAlmostEqual(self.stats(body)["total_cut_length"], 2 * math.pi + 4)

    def test_chain(self):
        m = self.stats(
            self.line + " 0 LINE 10 3.00001 20 4 11 6 21 4 0 CIRCLE 10 0 20 0 40 1"
        )
        self.assertEqual(m["pierces"], 2)
        self.assertAlmostEqual(m["total_cut_length"], 7.99999 + math.tau)

    def test_empty(self):
        m = self.stats("")
        self.assertEqual(
            [
                m["pierces"],
                m["total_cut_length"],
                m["bbox"]["width"],
                m["bbox"]["height"],
            ],
            [0] * 4,
        )
        self.assertIn("No 2D geometry to plot", self.svg(""))

    def test_ignore(self):
        doc = parse_dxf_file(next(FIXTURES_DIR.glob("07*")))
        cfg = CheckConfig(ignore_layers=frozenset(["dim", "titleblock"]))
        report = run_checks(doc, cfg)
        self.assertEqual(
            report.metrics["layers"], {"CUT": {"entities": 1, "cut_length": 240}}
        )
        self.assertNotIn('class="UNEXPLODED_BLOCK"', render(doc, report, cfg))

    def test_ignore_all(self):
        m = run_checks(
            self.doc(self.line + " 8 CUT"),
            CheckConfig(ignore_layers=frozenset(["CUT"])),
        ).metrics
        self.assertEqual(m, self.stats(""))

    def test_spline(self):
        body = "0 SPLINE 70 8 10 0 20 0 30 0 10 4 20 4 30 0"
        self.assertEqual(self.stats(body)["total_cut_length"], 0)
        self.assertIn("stroke-dasharray", self.svg(body))

    def test_basename(self):
        svg = self.svg(self.line)
        self.assertNotIn("/tmp/parts", svg)
        self.assertIn("a&amp;b.dxf", svg)

    def test_flip(self):
        root = ET.fromstring(self.svg(self.line))
        data = root.find(".//{*}g[@class='geometry']/{*}path").get("d").split()
        self.assertGreater(float(data[2]), float(data[5]))

    def test_arc_commands(self):
        for body in [self.half, self.arc]:
            self.assertIn(" A ", self.svg(body))

    def test_strip(self):
        self.assertIn("10000", self.svg("0 LINE 10 0 20 0 11 10000 21 0.01"))

    def test_zero_span(self):
        self.assertIn('class="ZERO_LENGTH"', self.svg("0 LINE 10 1 20 1 11 1 21 1"))

    def test_sample(self):
        doc = parse_dxf_file(next(FIXTURES_DIR.glob("10*")))
        report = run_checks(doc)
        self.assertEqual(report.error_count, 3)
        svg = render(doc, report, CheckConfig())
        self.assertEqual(
            svg, (PACKAGE_ROOT / "docs/sample-defect-report.svg").read_text()
        )
        for rule in ["MICRO_GAP", "DUPLICATE_SEGMENT", "UNEXPLODED_BLOCK"]:
            self.assertIn(f'class="{rule}"', svg)

    def test_z_open(self):
        svg = self.svg(self.line + " 30 2")
        for rule in ("NON_PLANAR_Z", "OPEN_CONTOUR"):
            self.assertIn(f'class="{rule}"', svg)

    def test_formats(self):
        file = str(next(FIXTURES_DIR.glob("01*")))
        self.assertIn("Estimated pierces: 3", _run_cli("check", file, "--stats").stdout)
        self.assertIn(
            "Cut length: 372.7788",
            _run_cli("check", file, "--format", "markdown").stdout,
        )
        self.assertEqual(
            json.loads(_run_cli("check", file, "--format", "json").stdout)["files"][0][
                "metrics"
            ]["pierces"],
            3,
        )

    def test_multi_reject(self):
        res = _run_cli("check", str(FIXTURES_DIR), "--svg", "unused.svg")
        self.assertEqual(res.returncode, 2)
        self.assertIn("--svg-dir", res.stderr)

    def test_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            for folder in ("one", "two"):
                dest = Path(tmp) / folder
                dest.mkdir()
                (dest / "a.dxf").write_bytes(
                    next(FIXTURES_DIR.glob("01*")).read_bytes()
                )
            result = _run_cli("check", tmp, "--svg-dir", tmp)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(len(list(Path(tmp).glob("*.svg"))), 2)

    def test_single(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sample.svg"
            result = _run_cli(
                "check", str(next(FIXTURES_DIR.glob("10*"))), "--svg", str(out)
            )
            self.assertEqual(result.returncode, 1)
            ET.fromstring(out.read_text())

    @staticmethod
    def rectangle(width=100, bottom=500.3, top=860.3):
        tokens = (
            "0 SECTION 2 HEADER 9 $INSUNITS 70 4 0 ENDSEC "
            "0 SECTION 2 ENTITIES 0 LWPOLYLINE 5 P1 8 CUT 90 4 70 1 "
            f"10 0.0 20 {bottom} 10 {width} 20 {bottom} "
            f"10 {width} 20 {top} 10 0.0 20 {top} 0 ENDSEC 0 EOF"
        )
        return "\n".join(tokens.split()) + "\n"

    def test_scale_offset_rectangle(self):
        doc = parse_dxf_text(self.rectangle())
        report = run_checks(doc)
        self.assertTrue(report.passed())
        svg = render(doc, report, CheckConfig())
        ET.fromstring(svg)
        self.assertIn("100 × 360", svg)
        self.assertIn("50 Millimeters", svg)

    def test_scale_decade_boundaries(self):
        for exponent in (-250, -12, -1, 0, 2, 12, 90):
            for width, height in ((714, 1), (1, 468)):
                span = math.nextafter(10.0**exponent, 0.0) / 130
                doc = parse_dxf_text(self.rectangle(width * span, 0, height * span))
                svg = render(doc, run_checks(doc), CheckConfig())
                ET.fromstring(svg)
                length = float(re.search(r"m0 -5 h([^ ]+)", svg).group(1))
                self.assertGreater(length, 0)
                self.assertLessEqual(length, 130.000001)

    def test_scale_cli(self):
        cases = [
            self.rectangle(),
            self.rectangle(1e8, 0, 1),
            self.rectangle(1, 0, 1e8),
            self.rectangle(1e-10, 0, 2e-10),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "rect.dxf"
            for index, text in enumerate(cases):
                file.write_text(text)
                options = ["--snap-tol", "1e-14"] if index == 3 else []
                out = Path(tmp) / "rect.svg"
                for flags in [("--svg", str(out)), ("--svg-dir", tmp)]:
                    result = _run_cli("check", *options, *flags, str(file))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("[PASS]", result.stdout)
                    ET.parse(out)
                    out.unlink()

    def test_hook_args(self):
        hook = (PACKAGE_ROOT / ".pre-commit-hooks.yaml").read_text()
        entry = shlex.split(re.search(r"entry: (.+)", hook).group(1))
        pattern = shlex.split(re.search(r"files: (.+)", hook).group(1))[0]
        self.assertRegex("part.Dxf", pattern)
        self.assertEqual(entry[0], "dxf-preflight")
        result = _run_cli(
            *entry[1:],
            "--strict",
            "--ignore-layer",
            "DIM",
            str(next(FIXTURES_DIR.glob("01*"))),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nonpositive_radius(self):
        for circle, arc in [(-10, -5), (0, 0)]:
            body = (
                f"0 CIRCLE 10 0 20 0 40 {circle} 0 ARC 10 30 20 0 40 {arc} 50 0 51 90"
            )
            report = run_checks(self.doc(body))
            self.assertEqual(
                sum(f.rule_id == "ZERO_LENGTH_ENTITY" for f in report.findings), 2
            )
            for key in ("total_cut_length", "pierces", "bbox"):
                self.assertEqual(report.metrics[key], self.stats("")[key])
            root = ET.fromstring(self.svg(body))
            self.assertEqual(len(root.find(".//{*}g[@class='geometry']")), 0)

    def test_action(self):
        for prefix, code, status, count in [
            ("01", 0, "pass", "0"),
            ("10", 1, "fail", "3"),
            ("08", 2, "error", ""),
            ("empty", 2, "error", ""),
            ("rect", 0, "pass", "0"),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "out"
                file = Path(tmp) / "space $(echo test).dxf"
                if prefix == "rect":
                    file.write_text(self.rectangle())
                elif prefix != "empty":
                    file.write_bytes(next(FIXTURES_DIR.glob(prefix + "*")).read_bytes())
                env = dict(
                    os.environ,
                    RUNNER_TEMP=tmp,
                    GITHUB_OUTPUT=str(output),
                    DXF_PATHS="   " if prefix == "empty" else f"  {file}  \n\t",
                    DXF_GAP=".5",
                    DXF_SNAP=".0001",
                    DXF_Z=".0001",
                    DXF_IGNORE="",
                    DXF_SVG=tmp,
                )
                res = subprocess.run(
                    [sys.executable, "-I", "-B", str(PACKAGE_ROOT / "action.py")],
                    env=env,
                    capture_output=True,
                )
                self.assertEqual(res.returncode, code, res.stderr)
                values = dict(
                    line.split("=", 1) for line in output.read_text().splitlines()
                )
                self.assertEqual(values["status"], status)
                self.assertEqual(values["defect-count"], count)
                if code == 2:
                    self.assertEqual(values["report-path"], "")
                    self.assertEqual(list(Path(tmp).glob("*.json")), [])
                else:
                    self.assertEqual(
                        json.loads(Path(values["report-path"]).read_text())["summary"][
                            "errors"
                        ],
                        int(count),
                    )


if __name__ == "__main__":
    unittest.main()
