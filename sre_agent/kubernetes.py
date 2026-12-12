"""Optional read-only Kubernetes context from the kubectl client."""

from __future__ import annotations

import json
import subprocess
from typing import Any


def collect_kubernetes(namespace: str, selector: str = "") -> dict[str, Any]:
    if not namespace or namespace.startswith("-"):
        raise ValueError("a Kubernetes namespace is required")
    command = ["kubectl", "get", "pods", f"--namespace={namespace}", "--output=json"]
    if selector:
        command.append(f"--selector={selector}")
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=True)
    except FileNotFoundError as exc:
        raise RuntimeError("kubectl is required for Kubernetes collection") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Kubernetes collection timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"kubectl failed: {exc.stderr.strip()[:500]}") from exc
    try:
        data = json.loads(result.stdout)
        items = data["items"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("kubectl returned invalid pod JSON") from exc
    pods = []
    for item in items:
        metadata = item.get("metadata") or {}
        status = item.get("status") or {}
        containers = status.get("containerStatuses") or []
        pods.append({
            "name": metadata.get("name"),
            "phase": status.get("phase"),
            "restart_count": sum(int(c.get("restartCount") or 0) for c in containers),
            "ready": bool(containers) and all(bool(c.get("ready")) for c in containers),
            "reasons": [
                state.get("reason")
                for c in containers
                for state in (c.get("lastState") or {}).values()
                if isinstance(state, dict) and state.get("reason")
            ],
        })
    return {"namespace": namespace, "selector": selector, "pods": pods}
