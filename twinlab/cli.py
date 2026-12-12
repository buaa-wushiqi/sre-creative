"""CLI for replayable SRE fault and recovery counterfactuals."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .engine import simulate
from .model import validate_scenario
from .optimizer import optimize
from .report import render_report


def _json_file(path: str) -> Any:
    if path == "-":
        return json.load(sys.stdin)
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(value: Any, output: str | None) -> None:
    encoded = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if output and output != "-":
        Path(output).write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded)


def _write_html(value: str, output: str) -> None:
    if output == "-":
        sys.stdout.write(value)
    else:
        Path(output).write_text(value, encoding="utf-8")
        sys.stdout.write(f"Wrote {output}\n")


def _scenario(path: str) -> dict[str, Any]:
    source = _json_file(path)
    if not isinstance(source, dict):
        raise ValueError("scenario file must contain a JSON object")
    return validate_scenario(source)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="twinlab", description="Replay SRE faults and compare recovery strategies")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("validate", "Validate a service graph and fault timeline"),
        ("simulate", "Simulate one recovery strategy"),
        ("compare", "Compare named strategies from a scenario"),
        ("optimize", "Search a bounded counterfactual action space"),
        ("report", "Write a standalone HTML decision report"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("scenario", help="Scenario JSON file, or - for standard input")
        if name != "validate":
            command.add_argument("--output", "-o", help="Output path; - writes to stdout")
        if name in {"optimize", "report"}:
            command.add_argument("--max-actions", type=int, default=2, help="Maximum actions per candidate plan")
        if name == "simulate":
            command.add_argument("--actions", help="JSON array of actions")
    demo = sub.add_parser("demo", help="Generate a report from the bundled checkout scenario")
    demo.add_argument("--output", "-o", default="twinlab-report.html", help="Output HTML path")
    demo.add_argument("--max-actions", type=int, default=2)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "demo":
            scenario_path = Path(__file__).resolve().parent / "scenarios" / "checkout.json"
            scenario = _scenario(str(scenario_path))
            comparison = optimize(scenario, max_actions=args.max_actions)
            _write_html(render_report(scenario, comparison), args.output)
        else:
            scenario = _scenario(args.scenario)
            if args.command == "validate":
                _write_json({
                    "valid": True,
                    "services": len(scenario["services"]),
                    "faults": len(scenario.get("faults", [])),
                    "duration_minutes": scenario["duration_minutes"],
                    "root_service": scenario["root_service"],
                }, None)
            elif args.command == "simulate":
                actions = _json_file(args.actions) if args.actions else []
                if not isinstance(actions, list):
                    raise ValueError("actions file must contain a JSON array")
                _write_json(simulate(scenario, actions), args.output)
            elif args.command == "compare":
                strategies = scenario.get("strategies") or {}
                if not isinstance(strategies, dict):
                    raise ValueError("scenario.strategies must be an object")
                result = {"baseline": simulate(scenario, []), "strategies": {}}
                for name, actions in strategies.items():
                    if not isinstance(name, str) or not isinstance(actions, list):
                        raise ValueError("each strategy must be a named action array")
                    result["strategies"][name] = simulate(scenario, actions)
                _write_json(result, args.output)
            elif args.command == "optimize":
                _write_json(optimize(scenario, max_actions=args.max_actions), args.output)
            elif args.command == "report":
                comparison = optimize(scenario, max_actions=args.max_actions)
                _write_html(render_report(scenario, comparison), args.output or "twinlab-report.html")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"twinlab: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
