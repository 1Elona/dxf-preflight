"""Command-line interface for dxf-preflight."""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from . import __version__
from .svg_report import render
from .checks import CheckConfig, FileReport, run_checks
from .formatters import format_json, format_markdown, format_text
from .parser import DEFAULT_MAX_FILE_BYTES, DxfParseError, parse_dxf_file

MAX_ALLOWED_SIZE_MB = 10240.0  # 10 GiB hard sanity cap for CLI arg


def _collect_dxf_paths(targets: Sequence[str]) -> List[Path]:
    files: List[Path] = []
    seen = set()
    for raw_target in targets:
        target = Path(raw_target)
        if not target.exists():
            raise DxfParseError(f"Path not found: {raw_target}", code="IO_ERROR")
        if target.is_dir():
            found = sorted(
                p
                for p in target.rglob("*")
                if p.is_file() and p.suffix.lower() == ".dxf"
            )
            if not found:
                raise DxfParseError(
                    f"No .dxf files found in directory: {raw_target}", code="IO_ERROR"
                )
            for item in found:
                resolved = item.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(item)
        else:
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(target)
    return files


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dxf-preflight",
        description=(
            "Check ASCII DXF files for open contours, micro-gaps, duplicate segments, "
            "zero-length entities, non-planar Z drift, unexploded blocks, and missing units."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    subparsers = parser.add_subparsers(dest="command")
    check_parser = subparsers.add_parser(
        "check",
        help="Run preflight checks on one or more DXF files or directories.",
    )
    check_parser.add_argument(
        "targets",
        nargs="+",
        metavar="FILE_OR_DIR",
        help="ASCII DXF file(s) or directory(ies) to scan recursively.",
    )
    check_parser.add_argument(
        "--gap-tol",
        type=float,
        default=0.5,
        help="Maximum distance between dangling endpoints flagged as MICRO_GAP (default: 0.5).",
    )
    check_parser.add_argument(
        "--snap-tol",
        type=float,
        default=1e-4,
        help="Endpoint connection and duplicate matching tolerance (default: 1e-4).",
    )
    check_parser.add_argument(
        "--z-tol",
        type=float,
        default=1e-4,
        help="Maximum allowed |Z| deviation from XY plane (default: 1e-4).",
    )
    check_parser.add_argument(
        "--max-size-mb",
        type=float,
        default=DEFAULT_MAX_FILE_BYTES / (1024 * 1024),
        help="Maximum input DXF size in MiB before aborting (default: 50).",
    )
    check_parser.add_argument(
        "--format",
        choices=("text", "json", "markdown"),
        default="text",
        dest="output_format",
        help="Output format: text, json, or markdown (default: text).",
    )
    check_parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings (such as missing $INSUNITS) as failures (exit code 1).",
    )
    check_parser.add_argument(
        "--ignore-layer",
        action="append",
        default=[],
        metavar="NAME",
        help="Layer name to skip (repeatable or comma-separated, case-insensitive).",
    )
    check_parser.add_argument(
        "--stats", action="store_true", help="Include shop estimates in text output."
    )
    svg = check_parser.add_mutually_exclusive_group()
    svg.add_argument("--svg", type=Path, help="Write a single SVG report.")
    svg.add_argument("--svg-dir", type=Path, help="Write one SVG per input.")
    return parser


def _validate_numeric_args(args: argparse.Namespace) -> Optional[str]:
    numeric_fields = (
        ("--snap-tol", args.snap_tol),
        ("--gap-tol", args.gap_tol),
        ("--z-tol", args.z_tol),
        ("--max-size-mb", args.max_size_mb),
    )
    for flag, val in numeric_fields:
        if not math.isfinite(val):
            return f"Error: {flag} must be a finite number (got {val!r})."
    if args.snap_tol <= 0 or args.max_size_mb <= 0:
        return "Error: --snap-tol and --max-size-mb must be > 0."
    if args.gap_tol < 0 or args.z_tol < 0:
        return "Error: --gap-tol and --z-tol must be >= 0."
    if args.max_size_mb > MAX_ALLOWED_SIZE_MB:
        return f"Error: --max-size-mb must be <= {MAX_ALLOWED_SIZE_MB:g}."
    return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command != "check":
        parser.print_help(sys.stderr)
        return 2

    validation_err = _validate_numeric_args(args)
    if validation_err is not None:
        print(validation_err, file=sys.stderr)
        return 2

    ignore_layers = set()
    for raw in args.ignore_layer:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                ignore_layers.add(cleaned)

    config = CheckConfig(
        gap_tol=args.gap_tol,
        snap_tol=args.snap_tol,
        z_tol=args.z_tol,
        ignore_layers=frozenset(ignore_layers),
        strict=args.strict,
    )
    max_bytes = int(args.max_size_mb * 1024 * 1024)

    try:
        paths = _collect_dxf_paths(args.targets)
    except DxfParseError as exc:
        print(f"Error [{exc.code}]: {exc}", file=sys.stderr)
        return 2

    if args.svg and (len(paths) != 1 or any(Path(t).is_dir() for t in args.targets)):
        print(
            "Error: --svg requires one file. Use --svg-dir for directories or multiple inputs.",
            file=sys.stderr,
        )
        return 2
    reports: List[FileReport] = []
    used = set()
    for path in paths:
        try:
            doc = parse_dxf_file(path, max_bytes=max_bytes)
        except DxfParseError as exc:
            print(f"Error [{exc.code}]: {exc}", file=sys.stderr)
            return 2
        report = run_checks(doc, config)
        reports.append(report)
        dest = args.svg
        if args.svg_dir:
            dest = args.svg_dir / (path.stem + ".svg")
            n = 1
            while dest.name.casefold() in used:
                n += 1
                dest = args.svg_dir / f"{path.stem}-{n}.svg"
            used.add(dest.name.casefold())
        if dest:
            try:
                if (
                    dest.suffix.lower() != ".svg"
                    or dest.is_symlink()
                    or dest.resolve() == path.resolve()
                ):
                    raise ValueError("Choose a separate .svg output file")
                dest.parent.mkdir(parents=True, exist_ok=True)
                content = render(doc, report, config)
                if dest.exists() and dest.stat().st_nlink > 1:
                    raise ValueError("Refusing to overwrite a hard link")
                dest.write_text(content, encoding="utf-8")
            except (OSError, ValueError) as exc:
                print(f"Error writing SVG: {exc}", file=sys.stderr)
                return 2

    if args.output_format == "json":
        output = format_json(reports, config, __version__)
    elif args.output_format == "markdown":
        output = format_markdown(reports, config)
    else:
        output = format_text(reports, config, args.stats)

    print(output)
    return 0 if all(r.passed(strict=config.strict) for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
