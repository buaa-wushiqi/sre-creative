"""Standalone, script-free HTML report for counterfactual SRE simulations."""

from __future__ import annotations

from html import escape
from math import isfinite
from typing import Any, Mapping

from .engine import simulate


def _safe(value: Any) -> str:
    return escape(str(value), quote=True)


def _number(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if isfinite(parsed) else default


def _percent(value: Any) -> str:
    return f"{100 * _number(value):.2f}%"


def _compact(value: Any, digits: int = 1) -> str:
    return f"{_number(value):,.{digits}f}"


def _simulation(scenario: dict[str, Any], plan: Mapping[str, Any]) -> dict[str, Any]:
    """Accept either a simulation result or an optimizer plan with actions."""
    if "minutes" in plan and "summary" in plan:
        return dict(plan)
    result = plan.get("result")
    if isinstance(result, Mapping) and "minutes" in result and "summary" in result:
        return dict(result)
    actions = plan.get("actions", [])
    if not isinstance(actions, list):
        raise ValueError("plan actions must be a list")
    return simulate(scenario, actions)


def _plan(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"comparison {name} must be a plan or simulation result")
    return dict(value)


def _plan_name(plan: Mapping[str, Any], fallback: str) -> str:
    return str(plan.get("name") or plan.get("id") or fallback)


def _actions(plan: Mapping[str, Any]) -> str:
    raw = plan.get("actions") or []
    if not isinstance(raw, list) or not raw:
        return "No action"
    labels: list[str] = []
    for action in raw:
        if not isinstance(action, Mapping):
            continue
        kind = str(action.get("type", "action"))
        service = str(action.get("service", "unknown"))
        minute = action.get("at", "?")
        if kind == "scale":
            detail = f"+{action.get('replicas_delta', '?')} replicas"
        elif kind == "failover":
            detail = f"to {action.get('target', '?')}"
        else:
            detail = ""
        labels.append(f"{kind} {service} {detail} at minute {minute}".strip())
    return "; ".join(labels) if labels else "No action"


def _point_list(minutes: list[dict[str, Any]], *, lower: float, width: int = 960,
                height: int = 280) -> str:
    left, top, right, bottom = 44, 22, 16, 36
    usable_width = width - left - right
    usable_height = height - top - bottom
    if not minutes:
        return ""
    positions = []
    for index, entry in enumerate(minutes):
        availability = max(0.0, min(1.0, _number(entry.get("availability"), 1.0)))
        x = left + usable_width * index / max(1, len(minutes) - 1)
        y = top + usable_height * (1 - availability) / max(0.001, 1 - lower)
        positions.append(f"{x:.1f},{y:.1f}")
    return " ".join(positions)


def _chart(baseline: dict[str, Any], recommended: dict[str, Any], slo: float) -> str:
    base_minutes = [item for item in baseline.get("minutes", []) if isinstance(item, dict)]
    rec_minutes = [item for item in recommended.get("minutes", []) if isinstance(item, dict)]
    all_availability = [
        max(0.0, min(1.0, _number(item.get("availability"), 1.0)))
        for item in (*base_minutes, *rec_minutes)
    ]
    lower = max(0.0, min([slo, *all_availability], default=0.9) - 0.03)
    bottom_y = 244
    slo_y = 22 + 222 * (1 - slo) / max(0.001, 1 - lower)
    base_points = _point_list(base_minutes, lower=lower)
    rec_points = _point_list(rec_minutes, lower=lower)
    count = max(len(base_minutes), len(rec_minutes))
    return (
        '<svg class="timeline" viewBox="0 0 960 280" role="img" '
        'aria-label="Per-minute user-facing availability under baseline and recommended plans">'
        '<title>Availability over time</title>'
        '<desc>Red is baseline, cyan is recommended, dashed amber is the SLO target.</desc>'
        f'<line x1="44" y1="{bottom_y}" x2="944" y2="{bottom_y}" class="axis"/>'
        f'<line x1="44" y1="{slo_y:.1f}" x2="944" y2="{slo_y:.1f}" class="slo"/>'
        f'<text x="48" y="{max(16, slo_y - 7):.1f}" class="axis-label">SLO {_percent(slo)}</text>'
        f'<text x="44" y="267" class="axis-label">minute 0</text>'
        f'<text x="864" y="267" class="axis-label">minute {max(0, count - 1)}</text>'
        f'<polyline points="{base_points}" class="line baseline"/>'
        f'<polyline points="{rec_points}" class="line recommended"/>'
        '</svg>'
    )


def _summary(plan: Mapping[str, Any], result: dict[str, Any]) -> Mapping[str, Any]:
    summary = plan.get("summary")
    return summary if isinstance(summary, Mapping) else result.get("summary", {})


def _table(plans: list[dict[str, Any]], recommended_id: str) -> str:
    rows: list[str] = []
    for plan in plans:
        summary = plan.get("summary")
        if not isinstance(summary, Mapping):
            continue
        plan_id = _plan_name(plan, "strategy")
        marker = '<span class="badge">recommended</span>' if plan_id == recommended_id else ""
        recovery = summary.get("recovery_minute")
        recovery_label = "not recovered" if recovery is None else f"minute {recovery}"
        rows.append(
            '<tr>'
            f'<th scope="row">{_safe(plan_id)} {marker}</th>'
            f'<td>{_percent(summary.get("availability"))}</td>'
            f'<td>{_compact(summary.get("failed_requests"), 0)}</td>'
            f'<td>{_compact(summary.get("error_budget_burn_ratio"))}×</td>'
            f'<td>{_compact(summary.get("infrastructure_cost"), 2)}</td>'
            f'<td>{_safe(recovery_label)}</td>'
            f'<td>{_safe(_actions(plan))}</td>'
            '</tr>'
        )
    return (
        '<div class="table-wrap"><table><thead><tr><th>Plan</th><th>Availability</th>'
        '<th>Failed requests</th><th>Budget burn</th><th>Infrastructure cost</th>'
        '<th>Recovery</th><th>Action</th></tr></thead><tbody>'
        + "".join(rows)
        + '</tbody></table></div>'
    )


def render_report(scenario: dict[str, Any], comparison: dict[str, Any]) -> str:
    """Render an optimizer comparison as an exportable, self-contained HTML page.

    ``comparison`` may contain optimizer plans (summary and actions) or direct
    simulation results. Only the baseline and recommended traces are simulated
    again when minute series are absent; all supplied strings are HTML-escaped.
    """
    if not isinstance(scenario, dict) or not isinstance(comparison, dict):
        raise ValueError("scenario and comparison must be objects")
    baseline_plan = _plan(comparison.get("baseline"), "baseline")
    recommended_raw = comparison.get("recommended", comparison.get("strategy", baseline_plan))
    recommended_plan = _plan(recommended_raw, "recommended")
    baseline_result = _simulation(scenario, baseline_plan)
    recommended_result = _simulation(scenario, recommended_plan)
    baseline_summary = _summary(baseline_plan, baseline_result)
    recommended_summary = _summary(recommended_plan, recommended_result)
    baseline_id = _plan_name(baseline_plan, "baseline")
    recommended_id = _plan_name(recommended_plan, "recommended")
    baseline_plan.setdefault("summary", baseline_summary)
    recommended_plan.setdefault("summary", recommended_summary)

    frontier = comparison.get("pareto_frontier")
    if isinstance(frontier, list):
        plans = [dict(item) for item in frontier if isinstance(item, Mapping)]
    else:
        plans = [baseline_plan, recommended_plan]
    known = {_plan_name(plan, "strategy") for plan in plans}
    if baseline_id not in known:
        plans.insert(0, baseline_plan)
    if recommended_id not in known:
        plans.append(recommended_plan)

    services = scenario.get("services", [])
    topology: list[str] = []
    if isinstance(services, list):
        for service in services:
            if not isinstance(service, Mapping):
                continue
            dependencies = service.get("dependencies") or []
            deps = ", ".join(str(item) for item in dependencies) if isinstance(dependencies, list) else ""
            topology.append(
                '<li><strong>' + _safe(service.get("name", "unnamed")) + '</strong>'
                + ('<span> → ' + _safe(deps) + '</span>' if deps else '<span> · leaf</span>')
                + '</li>'
            )

    slo = max(0.0, min(1.0, _number(scenario.get("slo_target"), 0.999)))
    avoided = _number(baseline_summary.get("failed_requests")) - _number(
        recommended_summary.get("failed_requests")
    )
    cost_delta = _number(recommended_summary.get("infrastructure_cost")) - _number(
        baseline_summary.get("infrastructure_cost")
    )
    title = _safe(scenario.get("name") or "Untitled SRE scenario")
    reason = _safe(comparison.get("reason") or "Compare alternatives against the same fault timeline.")
    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · SRE TwinLab</title>
<style>
:root{{--bg:#0b1420;--panel:#132338;--ink:#f0f7ff;--muted:#aec2d4;--cyan:#55d7d5;--red:#fa827d;--amber:#ffc168;--line:#344a61}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
main{{width:min(1160px,calc(100% - 32px));margin:0 auto;padding:42px 0 72px}}h1,h2,p{{margin-top:0}}
.eyebrow{{color:var(--cyan);font-size:.78rem;font-weight:750;letter-spacing:.18em;text-transform:uppercase}}
h1{{font-size:clamp(2.2rem,5vw,4.3rem);line-height:1.05;margin-bottom:12px;overflow-wrap:anywhere}}
h2{{font-size:1.26rem;margin-bottom:16px}}.intro{{max-width:76ch;color:var(--muted)}}
.grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin:28px 0}}
.card,.panel{{background:var(--panel);border:1px solid var(--line);border-radius:16px}}.card{{padding:19px}}
.card span{{display:block;color:var(--muted);font-size:.8rem}}.card strong{{font-size:1.7rem;display:block;margin:4px 0}}
.card small{{color:var(--muted)}}.panel{{padding:24px;margin-top:18px;overflow:hidden}}.panel p{{color:var(--muted)}}
.timeline{{width:100%;height:auto;background:#0d1c2c;border-radius:10px}}.axis{{stroke:var(--line);stroke-width:2}}
.slo{{stroke:var(--amber);stroke-width:2;stroke-dasharray:6 5}}.axis-label{{fill:var(--muted);font-size:12px}}
.line{{fill:none;stroke-width:3;stroke-linecap:round;stroke-linejoin:round}}.baseline{{stroke:var(--red)}}
.recommended{{stroke:var(--cyan)}}.legend{{display:flex;gap:22px;flex-wrap:wrap;color:var(--muted);font-size:.85rem}}
.legend i{{display:inline-block;width:20px;height:3px;vertical-align:middle;margin-right:7px}}
.legend .red{{background:var(--red)}}.legend .cyan{{background:var(--cyan)}}.legend .amber{{background:var(--amber)}}
.table-wrap{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;min-width:840px;font-size:.88rem}}
th,td{{text-align:left;padding:12px;border-bottom:1px solid var(--line);vertical-align:top}}td{{color:var(--muted)}}
.badge{{display:inline-block;margin-left:5px;border-radius:999px;padding:2px 8px;background:#174b51;color:var(--cyan);font-size:.7rem}}
ul.topology{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;list-style:none;padding:0;margin:0}}
.topology li{{padding:11px;border:1px solid var(--line);border-radius:10px;overflow-wrap:anywhere}}
.topology span{{color:var(--muted)}}.foot{{color:var(--muted);font-size:.83rem;margin-top:24px}}
@media(max-width:850px){{.grid{{grid-template-columns:repeat(2,minmax(0,1fr))}}ul.topology{{grid-template-columns:repeat(2,minmax(0,1fr))}}}}
@media(max-width:550px){{.grid,ul.topology{{grid-template-columns:1fr}}main{{padding-top:28px}}.panel{{padding:18px}}}}
</style>
</head>
<body>
<main>
  <header><p class="eyebrow">SRE TwinLab · counterfactual decision report</p><h1>{title}</h1>
  <p class="intro">Same dependency graph and fault timeline, different response plans. The simulator estimates user-facing impact and infrastructure cost; it does not modify running services.</p></header>
  <section class="grid" aria-label="Key comparison metrics">
    <div class="card"><span>Recommended availability</span><strong>{_percent(recommended_summary.get('availability'))}</strong><small>baseline {_percent(baseline_summary.get('availability'))}</small></div>
    <div class="card"><span>Failed requests avoided</span><strong>{_compact(avoided,0)}</strong><small>relative to no action</small></div>
    <div class="card"><span>Error budget burn</span><strong>{_compact(recommended_summary.get('error_budget_burn_ratio'))}×</strong><small>baseline {_compact(baseline_summary.get('error_budget_burn_ratio'))}×</small></div>
    <div class="card"><span>Incremental infrastructure cost</span><strong>{_compact(cost_delta,2)}</strong><small>scenario cost units</small></div>
  </section>
  <section class="panel"><h2>Availability over time</h2>{_chart(baseline_result,recommended_result,slo)}
    <div class="legend"><span><i class="red"></i>Baseline</span><span><i class="cyan"></i>Recommended</span><span><i class="amber"></i>SLO target</span></div></section>
  <section class="panel"><h2>Decision</h2><p>{reason}</p><p><strong>{_safe(recommended_id)}</strong>: {_safe(_actions(recommended_plan))}</p></section>
  <section class="panel"><h2>Pareto comparison</h2>{_table(plans,recommended_id)}</section>
  <section class="panel"><h2>Dependency graph</h2><ul class="topology">{''.join(topology)}</ul></section>
  <p class="foot">Model output is a counterfactual estimate. Calibrate capacities, dependency behavior and SLO targets against production telemetry before using it to choose an operational action.</p>
</main>
</body>
</html>
'''
