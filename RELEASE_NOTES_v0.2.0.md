# dxf-preflight 0.2.0

Run `dxf-preflight check tests/fixtures/10_demo_bracket_defects.dxf --svg bracket.svg` from an installed checkout. The sheet marks a 0.2 mm gap at the top of the bracket and a duplicate cut along the bottom. Exit code 1 means the check found defects. Open the SVG to see where they are.

Use `--svg-dir sheets` for a batch. Add `--stats` to see bounds, cut length and estimated pierces in the terminal. Duplicate cuts count toward length. The estimates omit kerf and lead-ins.

The composite GitHub Action runs with Bash and Python 3.9+ and leaves its JSON report on the runner. The pre-commit hook checks staged DXF files. Both use the same ASCII DXF checks as the CLI.
