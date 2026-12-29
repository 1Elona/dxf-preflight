"""Composite action entry point. All user input stays in Python arguments."""

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from dxf_preflight.cli import main


def run():
    env = os.environ
    args = ["check", "--format=json"]
    for key, flag in (
        ("GAP", "gap-tol"),
        ("SNAP", "snap-tol"),
        ("Z", "z-tol"),
        ("IGNORE", "ignore-layer"),
        ("SVG", "svg-dir"),
    ):
        value = env["DXF_" + key]
        if value:
            args.append(f"--{flag}={value}")
    args.append("--")
    args.extend(line.strip() for line in env["DXF_PATHS"].splitlines() if line.strip())
    count = path = ""
    report = tempfile.NamedTemporaryFile(
        mode="w+",
        encoding="utf-8",
        suffix=".json",
        dir=env["RUNNER_TEMP"],
        delete=False,
    )
    published = False
    try:
        with report:
            with contextlib.redirect_stdout(report):
                try:
                    code = main(args)
                except SystemExit as exc:
                    code = exc.code
            if code in (0, 1):
                report.seek(0)
                count = json.load(report)["summary"]["errors"]
                path = report.name
        status = {0: "pass", 1: "fail", 2: "error"}[code]
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"status={status}\ndefect-count={count}\nreport-path={path}", file=output)
        published = bool(path)
    finally:
        if not published:
            Path(report.name).unlink(missing_ok=True)
    print(
        f"DXF preflight {status} ({count or '0'} errors)"
        if path
        else "DXF preflight input error"
    )
    return code


if __name__ == "__main__":
    sys.exit(run())
