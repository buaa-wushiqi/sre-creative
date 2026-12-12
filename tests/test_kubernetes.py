"""Read-only pod collection normalizes restart and readiness evidence."""

import json
import subprocess
import unittest
from unittest.mock import patch

from sre_agent.kubernetes import collect_kubernetes


class KubernetesTests(unittest.TestCase):
    @patch("sre_agent.kubernetes.subprocess.run")
    def test_collects_pod_restart_context_with_argument_vector(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout=json.dumps({"items": [{
                "metadata": {"name": "postgres-0"},
                "status": {"phase": "Running", "containerStatuses": [
                    {"restartCount": 2, "ready": True, "lastState": {"terminated": {"reason": "OOMKilled"}}}
                ]},
            }]}), stderr="",
        )
        result = collect_kubernetes("databases", "app=postgres")
        self.assertEqual(result["pods"], [{
            "name": "postgres-0", "phase": "Running", "restart_count": 2,
            "ready": True, "reasons": ["OOMKilled"],
        }])
        run.assert_called_once_with(
            ["kubectl", "get", "pods", "--namespace=databases", "--output=json", "--selector=app=postgres"],
            capture_output=True, text=True, timeout=20, check=True,
        )


if __name__ == "__main__":
    unittest.main()
