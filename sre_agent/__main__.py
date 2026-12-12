"""Command line entry point for local incident triage."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import analyze
from .sources import JsonFileSource, JsonStreamSource, MetricSource


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sre-agent", description="Analyze metric samples and suggest incident triage steps."
    )
    parser.add_argument("input", help="JSON metric file, or - to read standard input")
    parser.add_argument("--output", "-o", help="Write the JSON report to a file")
    parser.add_argument(
        "--fail-on-incident",
        action="store_true",
        help="Return exit code 2 when an incident is detected (useful in CI)",
    )
    args = parser.parse_args(argv)

    source: MetricSource = (
        JsonStreamSource(sys.stdin) if args.input == "-" else JsonFileSource(Path(args.input))
    )
    try:
        report = analyze(source.read())
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.exit(1, f"sre-agent: {exc}\n")

    serialized = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        try:
            Path(args.output).write_text(serialized, encoding="utf-8")
        except OSError as exc:
            parser.exit(1, f"sre-agent: {exc}\n")
    else:
        sys.stdout.write(serialized)
    return 2 if args.fail_on_incident and report["summary"]["incidents_created"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
