"""Turn time-series metric samples into explainable incident hypotheses.

This module deliberately does not contact production systems or use an LLM.
The returned causes are hypotheses based only on the supplied metrics.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite
from statistics import median
from typing import Any, Mapping


_METRICS = {
    "latency_ms": {"floor": 500.0, "factor": 2.0, "unit": "ms"},
    "error_rate": {"floor": 0.05, "factor": 3.0, "unit": "fraction"},
    "cpu_percent": {"floor": 85.0, "factor": None, "unit": "%"},
}
_BASELINE_WINDOW = timedelta(hours=1)
_CORRELATION_WINDOW = timedelta(minutes=5)


def _format_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class MetricSample:
    timestamp: datetime
    service: str
    metric: str
    value: float

    @classmethod
    def from_mapping(cls, item: Mapping[str, Any]) -> MetricSample:
        if not isinstance(item, Mapping):
            raise ValueError("each sample must be an object")

        raw_time = item.get("timestamp")
        if not isinstance(raw_time, str):
            raise ValueError("sample timestamp must be an ISO 8601 string with a timezone")
        try:
            timestamp = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"invalid sample timestamp: {raw_time!r}") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("sample timestamp must include a timezone")
        timestamp = timestamp.astimezone(timezone.utc)

        service = item.get("service")
        if not isinstance(service, str) or not service.strip():
            raise ValueError("sample service must be a non-empty string")
        service = service.strip()

        metric = item.get("metric")
        if not isinstance(metric, str) or metric not in _METRICS:
            raise ValueError(f"sample metric must be one of: {', '.join(_METRICS)}")

        value = item.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("sample value must be a finite number")
        try:
            value = float(value)
        except OverflowError as exc:
            raise ValueError("sample value must be a finite number") from exc
        if not isfinite(value):
            raise ValueError("sample value must be a finite number")
        if metric == "error_rate" and not 0 <= value <= 1:
            raise ValueError("error_rate must be between 0 and 1")
        if metric == "cpu_percent" and not 0 <= value <= 100:
            raise ValueError("cpu_percent must be between 0 and 100")
        if metric == "latency_ms" and value < 0:
            raise ValueError("latency_ms cannot be negative")

        return cls(timestamp=timestamp, service=service, metric=metric, value=value)


def _threshold(metric: str, baseline: float | None) -> float:
    settings = _METRICS[metric]
    floor = settings["floor"]
    if baseline is None:
        return floor
    if metric == "cpu_percent":
        return max(floor, baseline + 20)
    return max(floor, baseline * settings["factor"])


def _cause_and_recommendations(metrics: set[str]) -> tuple[str, list[str]]:
    if {"latency_ms", "cpu_percent"} <= metrics:
        return (
            "CPU saturation may be contributing to higher request latency.",
            [
                "Inspect CPU usage and throttling by instance or pod.",
                "Compare request volume and queue depth with the incident window.",
                "Review recent deployments before changing capacity.",
            ],
        )
    if {"latency_ms", "error_rate"} <= metrics:
        return (
            "Requests are slowing and failing together; an application or dependency fault is possible.",
            [
                "Check error logs and traces for the affected service.",
                "Inspect downstream dependency latency and recent deployments.",
                "Follow the service rollback or mitigation runbook if impact persists.",
            ],
        )
    if "error_rate" in metrics:
        return (
            "The service is returning an elevated proportion of errors.",
            [
                "Group recent errors by status code and exception type.",
                "Check recent deployments and downstream dependency health.",
            ],
        )
    if "cpu_percent" in metrics:
        return (
            "The service may be approaching CPU capacity.",
            [
                "Inspect CPU throttling, hottest processes, and traffic volume.",
                "Check whether autoscaling is responding to demand.",
            ],
        )
    return (
        "Request latency has increased above its expected range.",
        [
            "Inspect latency by endpoint and compare it with recent traffic.",
            "Check dependency traces and recent deployments.",
        ],
    )


def _make_incident(service: str, evidence: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = {item["metric"] for item in evidence}
    started = evidence[0]["timestamp"]
    seed = f"{service}|{started}".encode("utf-8")
    incident_id = "inc-" + sha256(seed).hexdigest()[:12]
    critical = (
        any(item["metric"] == "error_rate" and item["value"] >= 0.20 for item in evidence)
        or {"latency_ms", "error_rate"} <= metrics
        or any(item["metric"] == "latency_ms" and item["value"] >= 2000 for item in evidence)
    )
    cause, recommendations = _cause_and_recommendations(metrics)
    signal_names = ", ".join(sorted(metrics))
    return {
        "id": incident_id,
        "service": service,
        "start_time": started,
        "severity": "critical" if critical else "warning",
        "summary": f"Anomalous {signal_names} detected for {service}",
        "evidence": evidence,
        "probable_cause": cause,
        "recommendations": recommendations,
    }


def analyze(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Analyze samples and return a JSON-serializable incident report.

    Input format: ``{"samples": [{"timestamp": ISO8601, "service": str,
    "metric": "latency_ms" | "error_rate" | "cpu_percent", "value": number}]}``.
    Error rates use a 0–1 fraction; CPU uses a 0–100 percentage. A minimum of
    three prior normal points in the preceding hour gives a median baseline.
    Otherwise the fixed floor is used. Anomalies for one service that occur
    within five minutes of the first anomaly are grouped into one incident.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("input must be a JSON object")
    raw_samples = payload.get("samples")
    if not isinstance(raw_samples, list):
        raise ValueError("input must contain a samples array")

    samples = [MetricSample.from_mapping(item) for item in raw_samples]
    samples.sort(key=lambda sample: (sample.timestamp, sample.service, sample.metric))

    baseline_points: dict[tuple[str, str], list[MetricSample]] = {}
    anomalies: list[tuple[MetricSample, dict[str, Any]]] = []
    for sample in samples:
        key = (sample.service, sample.metric)
        points = baseline_points.setdefault(key, [])
        points[:] = [
            point for point in points if sample.timestamp - point.timestamp <= _BASELINE_WINDOW
        ]
        baseline = median(point.value for point in points) if len(points) >= 3 else None
        threshold = _threshold(sample.metric, baseline)
        if sample.value >= threshold:
            anomalies.append(
                (
                    sample,
                    {
                        "timestamp": _format_time(sample.timestamp),
                        "metric": sample.metric,
                        "value": sample.value,
                        "threshold": threshold,
                        "baseline": baseline,
                        "unit": _METRICS[sample.metric]["unit"],
                    },
                )
            )
        else:
            points.append(sample)

    groups: list[tuple[str, datetime, list[dict[str, Any]]]] = []
    for sample, evidence in anomalies:
        matching_group = next(
            (
                group
                for group in reversed(groups)
                if group[0] == sample.service
                and timedelta(0) <= sample.timestamp - group[1] <= _CORRELATION_WINDOW
            ),
            None,
        )
        if matching_group is None:
            groups.append((sample.service, sample.timestamp, [evidence]))
        else:
            matching_group[2].append(evidence)

    incidents = [_make_incident(service, evidence) for service, _, evidence in groups]
    incidents.sort(key=lambda item: (item["start_time"], item["service"]))
    return {
        "summary": {
            "samples_analyzed": len(samples),
            "anomalies_detected": len(anomalies),
            "incidents_created": len(incidents),
        },
        "incidents": incidents,
    }
