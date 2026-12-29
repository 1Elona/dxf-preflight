"""Zero-dependency ASCII DXF preflight linter for laser cutting and CNC workflows."""

from __future__ import annotations

from .checks import DEFAULT_NORMAL_TOL, CheckConfig, FileReport, Finding, run_checks
from .parser import (
    DEFAULT_MAX_FILE_BYTES,
    INSUNITS_NAMES,
    MAX_ABS_COORD,
    DxfDocument,
    DxfParseError,
    ocs_to_wcs,
    parse_dxf_bytes,
    parse_dxf_file,
    parse_dxf_text,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_MAX_FILE_BYTES",
    "DEFAULT_NORMAL_TOL",
    "INSUNITS_NAMES",
    "MAX_ABS_COORD",
    "CheckConfig",
    "DxfDocument",
    "DxfParseError",
    "FileReport",
    "Finding",
    "ocs_to_wcs",
    "parse_dxf_bytes",
    "parse_dxf_file",
    "parse_dxf_text",
    "run_checks",
]
