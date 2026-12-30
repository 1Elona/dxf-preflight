# dxf-preflight

Find open cuts, duplicate edges and unexploded blocks before sending an ASCII DXF to CAM. Python 3.9+ reads the drawing locally. The CLI has no third-party runtime dependencies.

![Bracket with a red gap marker on the top edge, a duplicate cut in amber below and a violet block in the bore](docs/sample-defect-report.svg)

The [sample bracket](tests/fixtures/10_demo_bracket_defects.dxf) has a 0.2 mm gap at the top. The bottom edge would cut twice. A fastener block remains at the center. The CLI reports all three and exits with code 1 after writing the sheet.

## Exact Errors This Tool Catches

| Search phrase or symptom | CLI finding | What to check |
| --- | --- | --- |
| LightBurn “Open Shapes” | `OPEN_CONTOUR` | Check the dangling endpoint in CAD. |
| DXF endpoints almost touch | `MICRO_GAP` | Compare the gap with your drawing units and tolerance. |
| Laser cuts the same line twice | `DUPLICATE_SEGMENT` | Look for an identical or reversed edge. |
| Block missing from cut paths | `UNEXPLODED_INSERT` | Inspect the block before exploding it in a copy. |

## Try it from a checkout

Use a virtual environment in the repository root. The dot installs this checkout. No PyPI download is required.

```sh
python3 -m pip install .
dxf-preflight check tests/fixtures/10_demo_bracket_defects.dxf --svg bracket.svg
dxf-preflight check tests/fixtures/01_clean_flange_lines.dxf --stats
```

The last command prints

```text
[PASS] tests/fixtures/01_clean_flange_lines.dxf
  Entities: 6 | Layers: 1 | Units: Millimeters ($INSUNITS=4) | Errors: 0 | Warnings: 0
  Bounds: 100 × 60 | Cut length: 372.7788 | Estimated pierces: 3
  CUT | Entities: 6 | Cut length: 372.7788
  SPLINE and tilted curves are reference only. Duplicates included.

Summary: 1 file(s) checked, 1 passed, 0 failed, 0 error(s), 0 warning(s).
```

To run without installing, use `PYTHONPATH=src python3 -m dxf_preflight check drawing.dxf`.

## Check a batch

```sh
dxf-preflight check drawings/ --ignore-layer DIM,TITLEBLOCK --svg-dir sheets/ --format markdown > review.md
dxf-preflight check a.dxf b.dxf --gap-tol 0.25 --snap-tol 0.0001 --z-tol 0.0001 --strict --format json > review.json
```

Use `--svg` for a single file. With `--svg-dir`, the CLI scans directories recursively and appends `-2`, `-3` and so on to colliding stems in input order. Repeating a run replaces the corresponding sheets. An input error stops the batch and earlier sheets can remain. Each sheet shows the basename, shortened for long names. Text, Markdown and JSON retain the supplied path.

The SVG legend uses `UNEXPLODED_BLOCK` for the CLI rule `UNEXPLODED_INSERT` and `ZERO_LENGTH` for `ZERO_LENGTH_ENTITY`. Rings mark open endpoints. A dashed bridge joins a gap pair. Dense parts can have overlapping markers. Use JSON for exact locations.

## How to read the estimates

Text shows estimates with `--stats`. JSON includes them under `files[].metrics`. Markdown and SVG include them automatically. The SVG shows the first two printable layers and lists the rest in its description, omitting path-like names. All lengths use drawing units. Check the units before setting tolerances. Defaults are 0.5 for gaps and 0.0001 for snap and Z. The file size limit defaults to 50 MiB per file and accepts `--max-size-mb`.

- The drawing summary counts all entities. Checks, plots and metrics skip layers selected by repeatable, comma-separated, case-insensitive `--ignore-layer`. Header checks still run. Per-layer counts include non-cutting entities.
- Cut length sums XY line segments, closing edges, circular arcs and circles, including duplicates. A bulge b gives sweep 4 atan(b) and radius chord × (|b| + 1/|b|) / 4. Bounds include swept cardinal extrema. Bulges smaller than 1e-15 in magnitude use that magnitude for numerical stability. No eligible cuts give zero dimensions, length and pierces.
- Each positive-length closed polyline, circle or full arc counts once. Other paths count once per connected component across layers. Only whole-path endpoints within snap tolerance join. A branch counts once. This estimate omits lead-ins, rapid travel, kerf and CAM sequencing.
- Dashed SPLINE control polygons (fit points as fallback), tilted arcs and circles (128 chords), and tilted bulge chords are visual references excluded from length, bounds and pierces. Straight spans still contribute their XY projection. Blocks and text add no cut length. Review non-planar drawings in CAD before relying on estimates.

## GitHub Actions and pre-commit

The composite action runs on specified paths in a checkout with Bash and Python 3.9+. Supply one path per line. The action trims surrounding whitespace. The default is the whole workspace. Select a production directory to avoid scanning intentionally broken test fixtures. This example uses the local action from this checkout. For another repository, use `1Elona/dxf-preflight@<reviewed-commit>` once the action is published.

```yaml
steps:
  - uses: actions/checkout@v4
  - uses: ./
    id: preflight
    with:
      paths: |
        drawings/
        parts/bracket.dxf
      gap-tol: "0.5"
      snap-tol: "0.0001"
      z-tol: "0.0001"
      ignore-layer: DIM,TITLEBLOCK
      svg-dir: sheets
```

The step returns the CLI exit code. Outputs are `status` (pass, fail or error), `defect-count` (errors only) and `report-path` (runner-local JSON). The last two are empty on input errors. Use `if: always()` on a follow-up step to collect reports after failures. The action uploads nothing.

For pre-commit, use hook ID `dxf-preflight` from this repository at a reviewed revision containing the hook. It checks staged files with a case-insensitive `.dxf` suffix. Set `args: ["--strict", "--ignore-layer", "DIM"]` to reject warnings and skip the DIM layer.

## Checks

| Rule ID | Severity | What it flags |
| --- | --- | --- |
| `MICRO_GAP` | `ERROR` | Two dangling open-contour endpoints separated by more than `--snap-tol` and at most `--gap-tol`. |
| `OPEN_CONTOUR` | `ERROR` | Dangling degree-1 endpoint on an open path (`LINE`, `ARC`, open `LWPOLYLINE`/`POLYLINE`, open `SPLINE`) with no neighbor within `--gap-tol`. |
| `DUPLICATE_SEGMENT` | `ERROR` | Identical or reversed overlapping straight segments (`LINE` and straight `LWPOLYLINE`/`POLYLINE` spans), duplicate standalone `CIRCLE` entities, or duplicate standalone `ARC` entities within `--snap-tol`. |
| `ZERO_LENGTH_ENTITY` | `ERROR` | Zero-length lines, circles or arcs with non-positive radii (excluded from cuts), zero-sweep arcs, single-vertex polylines, or duplicate consecutive polyline vertices. |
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
- `DUPLICATE_SEGMENT` compares straight segments and standalone `ARC`/`CIRCLE` entities; duplicate bulge-arc segments inside `LWPOLYLINE`/`POLYLINE` entities are not compared.
- `OPEN_CONTOUR` and `MICRO_GAP` check endpoint-to-endpoint adjacency across open-path entities only. Closed contours (`CIRCLE`, closed `LWPOLYLINE`/`POLYLINE`, closed `SPLINE`) do not absorb touching open segments, and segments meeting mid-span (T-junctions or unsplit interior cuts) must be split at intersections in CAD first. Nodes with degree 2 or higher (including 3-way branch points) are not flagged as open.
- `INSERT` blocks are reported rather than expanded against the `BLOCKS` table.
- `SPLINE` connectivity uses control/fit endpoints; it does not evaluate NURBS curve self-intersections or partial overlaps.
- Partial collinear line overlaps (where one segment covers half of another) and kerf-width clearance checks are not implemented.

## Running tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Free MIT CLI vs. Offline Shop Kit ($39 once, $0/mo) / Custom Rules

The CLI works on its own. See the [shop catalog](https://tools.2love41.me/) for separate offline products.

| Option | When to use it |
| --- | --- |
| Free MIT CLI | Check ASCII DXF files in a batch and save SVG reports. Try the [browser sheet layout](https://lab.2love41.me/demos/dxf-preflight-cnc/) for a visual example. |
| [Offline Shop Kit](https://tools.2love41.me/#aec-bim-cad-pro-pack) ($39 once, $0/mo) | The AEC, BIM & CAD Batch Repair Pro Pack covers straight DXF gap repair, IFC4 and IDS checks. Arc and spline repair are outside its scope. |
| [Custom rules](https://tools.2love41.me/#rapid-rescue) | Which layers count as cuts? Which gaps should stop a job? |

## License

MIT. See [LICENSE](LICENSE).
