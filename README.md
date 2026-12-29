# dxf-preflight

Zero-dependency command-line linter for 2D ASCII DXF files before laser cutting, CNC routing, plasma, or waterjet nesting.

CAD exports from SolidWorks, AutoCAD, Rhino, or Fusion often look closed on screen while containing geometry that trips up CAM importers: 0.2 mm corner gaps that cancel kerf compensation, reversed duplicate lines that double-burn an edge, zero-length pierce segments, non-zero Z coordinates from 3D sketches, unexploded blocks, or unitless headers. `dxf-preflight` reads ASCII DXF files directly with Python's standard library and flags those defects with exact entity handles, layer names, and coordinates.

## Requirements

- Python 3.9 or newer
- No third-party runtime dependencies

## Installation

Install directly from GitHub:

```bash
pip install git+https://github.com/1Elona/dxf-preflight.git
```

Or install from a local checkout:

```bash
pip install .
```

Or run directly from source without installing:

```bash
PYTHONPATH=src python3 -m dxf_preflight check path/to/part.dxf
```

## Usage

```bash
dxf-preflight check <FILE_OR_DIR> [FILE_OR_DIR ...] [OPTIONS]
```

Options:

- `--gap-tol FLOAT`: Maximum distance between two dangling endpoints reported as `MICRO_GAP` (default: `0.5`).
- `--snap-tol FLOAT`: Endpoint connection and duplicate matching tolerance (default: `1e-4`).
- `--z-tol FLOAT`: Maximum allowed `|Z|` deviation from the XY plane (default: `1e-4`).
- `--max-size-mb FLOAT`: Maximum input file size in MiB before aborting (default: `50`).
- `--format {text,json,markdown}`: Report format (default: `text`). JSON and Markdown outputs are deterministically sorted for CI diffs.
- `--strict`: Treat warnings (such as missing or unitless `$INSUNITS`) as failures (exit code `1`).
- `--ignore-layer NAME`: Skip entities on the named layer. Case-insensitive; repeatable or comma-separated (for example, `--ignore-layer DIM,TITLEBLOCK`).

Passing a directory scans it recursively for `.dxf` files in sorted path order.

## Example output

Running against two synthetic fixtures (one with a 0.25 mm corner gap plus an open U-channel, and one with identical and reversed duplicate lines plus a duplicate circle):

```text
$ dxf-preflight check tests/fixtures/03_micro_gap_and_open.dxf tests/fixtures/04_duplicates_exact_and_reversed.dxf
[FAIL] tests/fixtures/03_micro_gap_and_open.dxf
  Entities: 7 | Layers: 1 | Units: Millimeters ($INSUNITS=4) | Errors: 3 | Warnings: 0
  - [ERROR] MICRO_GAP layer=CUT LINE(301) at (100.0000, 0.0000): Micro-gap of 0.2500 units between open endpoints (100.0000, 0.0000) [LINE 301] and (100.0000, 0.2500) [LINE 302] (<= gap-tol 0.5).
  - [ERROR] OPEN_CONTOUR layer=CUT LINE(305) at (150.0000, 0.0000): Dangling endpoint at (150.0000, 0.0000) on LINE 305 has no connected segment within snap-tol 0.0001.
  - [ERROR] OPEN_CONTOUR layer=CUT LINE(307) at (200.0000, 0.0000): Dangling endpoint at (200.0000, 0.0000) on LINE 307 has no connected segment within snap-tol 0.0001.

[FAIL] tests/fixtures/04_duplicates_exact_and_reversed.dxf
  Entities: 8 | Layers: 1 | Units: Millimeters ($INSUNITS=4) | Errors: 3 | Warnings: 0
  - [ERROR] DUPLICATE_SEGMENT layer=CUT LINE(402) at (0.0000, 0.0000): LINE 402 duplicates identical segment from LINE 401 (0.0000, 0.0000) -> (80.0000, 0.0000).
  - [ERROR] DUPLICATE_SEGMENT layer=CUT LINE(404) at (80.0000, 80.0000): LINE 404 duplicates reversed segment from LINE 403 (80.0000, 80.0000) -> (80.0000, 0.0000).
  - [ERROR] DUPLICATE_SEGMENT layer=CUT CIRCLE(408) at (40.0000, 40.0000): CIRCLE 408 duplicates CIRCLE 407 at (40.0000, 40.0000), r=12.0000.

Summary: 2 file(s) checked, 0 passed, 2 failed, 6 error(s), 0 warning(s).
```

Clean drawings exit with code `0`:

```text
$ dxf-preflight check tests/fixtures/01_clean_flange_lines.dxf tests/fixtures/02_clean_lwpolyline_slot.dxf
[PASS] tests/fixtures/01_clean_flange_lines.dxf
  Entities: 6 | Layers: 1 | Units: Millimeters ($INSUNITS=4) | Errors: 0 | Warnings: 0

[PASS] tests/fixtures/02_clean_lwpolyline_slot.dxf
  Entities: 6 | Layers: 3 | Units: Millimeters ($INSUNITS=4) | Errors: 0 | Warnings: 0

Summary: 2 file(s) checked, 2 passed, 0 failed, 0 error(s), 0 warning(s).
```

Skipping non-cut layers and writing Markdown for a CI summary:

```bash
dxf-preflight check tests/fixtures/07_ignore_layer_defects.dxf \
  --ignore-layer DIM,TITLEBLOCK \
  --format markdown
```

## Checks

| Rule ID | Severity | What it flags |
| --- | --- | --- |
| `MICRO_GAP` | `ERROR` | Two dangling open-contour endpoints separated by more than `--snap-tol` and at most `--gap-tol`. |
| `OPEN_CONTOUR` | `ERROR` | Dangling degree-1 endpoint on an open path (`LINE`, `ARC`, open `LWPOLYLINE`/`POLYLINE`, open `SPLINE`) with no neighbor within `--gap-tol`. |
| `DUPLICATE_SEGMENT` | `ERROR` | Identical or reversed overlapping straight segments (`LINE` and straight `LWPOLYLINE`/`POLYLINE` spans), duplicate standalone `CIRCLE` entities, or duplicate standalone `ARC` entities within `--snap-tol`. |
| `ZERO_LENGTH_ENTITY` | `ERROR` | Zero-length lines, zero-radius circles or arcs, zero-sweep arcs, single-vertex polylines, or duplicate consecutive polyline vertices. |
| `NON_PLANAR_Z` | `ERROR` | Any geometric entity with `|Z| > --z-tol` (including 2D `POLYLINE` header elevation group `30`) or a tilted extrusion normal whose unit transverse component `hypot(nx, ny) > 1e-9`. Planar `(0, 0, -1)` normals are transformed from OCS to WCS via the DXF Arbitrary Axis Algorithm. |
| `UNEXPLODED_INSERT` | `ERROR` | `INSERT` block references that have not been exploded into cuttable geometry. |
| `UNITS_UNSPECIFIED` | `WARN` | Missing `$INSUNITS` in `HEADER` or `$INSUNITS = 0` (Unitless). Fails the run when `--strict` is set. |

## Exit codes

- `0`: All files passed (zero `ERROR` findings; zero `WARN` findings if `--strict` is enabled).
- `1`: One or more files failed preflight checks.
- `2`: CLI usage error (including non-finite `nan`/`inf` numeric flags), unreadable path, binary DXF input, oversized file, out-of-range coordinates (`|v| > 1e100`), missing required entity coordinates, or truncated/malformed ASCII DXF.

## Supported DXF entities and limitations

Supported sections and entities:

- `HEADER`: `$ACADVER`, `$INSUNITS`
- `ENTITIES`: `LINE`, `LWPOLYLINE` (closed flag, elevation, bulge vertices, OCS->WCS transform), legacy 2D/3D `POLYLINE`/`VERTEX`/`SEQEND` (2D header elevation and OCS->WCS transform), `ARC` (endpoint math and OCS->WCS transform), `CIRCLE` (OCS->WCS transform), `SPLINE` (control and fit point endpoints), `INSERT`, and `TEXT`/`MTEXT` (layer and Z accounting)
- Encodings: UTF-8 (with or without BOM) and Latin-1 fallback; both LF and CRLF line endings

Known limitations:

- ASCII DXF only. Binary DXF files (`AutoCAD Binary DXF`) exit with code `2`.
- `DUPLICATE_SEGMENT` compares straight segments and standalone `ARC`/`CIRCLE` entities; duplicate bulge-arc segments inside `LWPOLYLINE`/`POLYLINE` entities are not compared in v0.1.
- `OPEN_CONTOUR` and `MICRO_GAP` check endpoint-to-endpoint adjacency across open-path entities only. Closed contours (`CIRCLE`, closed `LWPOLYLINE`/`POLYLINE`, closed `SPLINE`) do not absorb touching open segments, and segments meeting mid-span (T-junctions or unsplit interior cuts) must be split at intersections in CAD first. Nodes with degree 2 or higher (including 3-way branch points) are not flagged as open.
- `INSERT` blocks are reported rather than expanded against the `BLOCKS` table.
- `SPLINE` connectivity uses control/fit endpoints; it does not evaluate NURBS curve self-intersections or partial overlaps.
- Partial collinear line overlaps (where one segment covers half of another) and kerf-width clearance checks are not implemented.

## Running tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Browser-based visual preview

If you want to inspect DXF geometry visually in a browser without installing Python, a client-side viewer is available at https://lab.2love41.me/.

## License

MIT. See [LICENSE](LICENSE).
