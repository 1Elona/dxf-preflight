"""Deterministic text, JSON, and Markdown formatters for preflight reports."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Sequence

from .checks import CheckConfig, FileReport, Finding


def _fmt_coords(finding: Finding) -> str:
    if finding.x is None or finding.y is None:
        return "-"
    if finding.z is not None and abs(finding.z) > 1e-9:
        return f"({finding.x:.4f}, {finding.y:.4f}, {finding.z:.4f})"
    return f"({finding.x:.4f}, {finding.y:.4f})"


def _stats(report):
    m = report.metrics
    b = m["bbox"]
    yield f"Bounds: {b['width']:.7g} × {b['height']:.7g} | Cut length: {m['total_cut_length']:.7g} | Estimated pierces: {m['pierces']}"
    for name, row in m["layers"].items():
        yield f"{name} | Entities: {row['entities']} | Cut length: {row['cut_length']:.7g}"
    yield m["note"]


def format_text(reports: Sequence[FileReport], config: CheckConfig, stats=False) -> str:
    lines: List[str] = []
    total_errors = 0
    total_warnings = 0
    passed_files = 0

    for report in reports:
        ok = report.passed(strict=config.strict)
        if ok:
            passed_files += 1
        total_errors += report.error_count
        total_warnings += report.warn_count
        status = "PASS" if ok else "FAIL"
        units_str = (
            f"{report.insunits_name} ($INSUNITS={report.insunits})"
            if report.insunits is not None
            else "Unspecified ($INSUNITS missing)"
        )
        lines.append(f"[{status}] {report.path}")
        lines.append(
            f"  Entities: {report.entity_count} | Layers: {len(report.layers)} | "
            f"Units: {units_str} | Errors: {report.error_count} | Warnings: {report.warn_count}"
        )
        if stats:
            lines.extend("  " + line for line in _stats(report))
        if report.ignored_layers:
            lines.append(f"  Ignored layers: {', '.join(report.ignored_layers)}")
        for finding in report.findings:
            coords = _fmt_coords(finding)
            lines.append(
                f"  - [{finding.severity}] {finding.rule_id} "
                f"layer={finding.layer} {finding.entity_type}({finding.handle}) "
                f"at {coords}: {finding.message}"
            )
        lines.append("")

    failed_files = len(reports) - passed_files
    lines.append(
        f"Summary: {len(reports)} file(s) checked, {passed_files} passed, "
        f"{failed_files} failed, {total_errors} error(s), {total_warnings} warning(s)."
    )
    return "\n".join(lines)


def format_json(
    reports: Sequence[FileReport], config: CheckConfig, version: str
) -> str:
    files_payload: List[Dict[str, Any]] = []
    total_errors = 0
    total_warnings = 0
    passed_files = 0

    for report in reports:
        ok = report.passed(strict=config.strict)
        if ok:
            passed_files += 1
        total_errors += report.error_count
        total_warnings += report.warn_count
        files_payload.append(
            {
                "acadver": report.acadver,
                "encoding": report.encoding,
                "entity_count": report.entity_count,
                "entity_counts": dict(sorted(report.entity_counts.items())),
                "errors": report.error_count,
                "findings": [f.to_dict() for f in report.findings],
                "ignored_layers": list(report.ignored_layers),
                "insunits": report.insunits,
                "insunits_name": report.insunits_name,
                "layers": list(report.layers),
                "metrics": report.metrics,
                "passed": ok,
                "path": report.path,
                "warnings": report.warn_count,
            }
        )

    payload: Dict[str, Any] = {
        "config": {
            "gap_tol": config.gap_tol,
            "ignore_layers": sorted(config.ignore_layers),
            "snap_tol": config.snap_tol,
            "strict": config.strict,
            "z_tol": config.z_tol,
        },
        "files": files_payload,
        "schema_version": "1.0",
        "summary": {
            "errors": total_errors,
            "files_checked": len(reports),
            "files_failed": len(reports) - passed_files,
            "files_passed": passed_files,
            "warnings": total_warnings,
        },
        "tool": "dxf-preflight",
        "version": version,
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def format_markdown(reports: Sequence[FileReport], config: CheckConfig) -> str:
    lines: List[str] = ["# DXF Preflight Report", ""]
    total_errors = sum(r.error_count for r in reports)
    total_warnings = sum(r.warn_count for r in reports)
    passed_files = sum(1 for r in reports if r.passed(strict=config.strict))
    failed_files = len(reports) - passed_files

    lines.append(
        f"- Files checked: `{len(reports)}` (`{passed_files}` passed, `{failed_files}` failed)"
    )
    lines.append(f"- Findings: `{total_errors}` error(s), `{total_warnings}` warning(s)")
    lines.append(
        f"- Tolerances: `snap-tol={config.snap_tol:g}`, `gap-tol={config.gap_tol:g}`, "
        f"`z-tol={config.z_tol:g}`, `strict={str(config.strict).lower()}`"
    )
    lines.append("")

    for report in reports:
        status = "PASS" if report.passed(strict=config.strict) else "FAIL"
        lines.append(f"## [{status}] `{report.path}`")
        lines.append("")
        lines.append(
            f"Entities: `{report.entity_count}` | Layers: `{len(report.layers)}` | "
            f"Units: `{report.insunits_name}` | Errors: `{report.error_count}` | "
            f"Warnings: `{report.warn_count}`"
        )
        lines.append("")
        lines.extend("- " + _md_escape(line) for line in _stats(report))
        lines.append("")
        if not report.findings:
            lines.append("No defects found.")
            lines.append("")
            continue
        lines.append("| Severity | Rule | Layer | Entity / Handle | Coordinates | Message |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for finding in report.findings:
            lines.append(
                "| "
                + " | ".join(
                    [
                        finding.severity,
                        f"`{finding.rule_id}`",
                        f"`{_md_escape(finding.layer)}`",
                        f"`{finding.entity_type} {finding.handle}`",
                        f"`{_fmt_coords(finding)}`",
                        _md_escape(finding.message),
                    ]
                )
                + " |"
            )
        lines.append("")

    return "\n".join(lines).rstrip()
