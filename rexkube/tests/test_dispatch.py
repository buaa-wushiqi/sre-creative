"""Behavioral tests for the NUL-argv dispatcher using fake executables."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DISPATCH = ROOT / "bin" / "rexkube-dispatch"


FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json
import os
import sys

argv = sys.argv[1:]
with open(os.environ["TEST_KUBECTL_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "kubeconfig": os.environ.get("KUBECONFIG")}) + "\n")
if argv[-2:] == ["config", "current-context"]:
    print(os.environ.get("TEST_CONTEXT", "prod-cluster"))
elif "config" in argv and "view" in argv:
    print(os.environ.get("TEST_NAMESPACE", "team-a"))
elif "get" in argv and "-f" in argv and argv[-2:] == ["-o", "name"]:
    print(os.environ.get("TEST_MANIFEST_NAME", ""))
elif "get" in argv and "-f" in argv and argv[-2:] == ["-o", "jsonpath={.metadata.namespace}"]:
    print(os.environ.get("TEST_MANIFEST_NAMESPACE", ""))
else:
    sys.exit(2)
'''

FAKE_REX = r'''#!/usr/bin/env python3
import json
import os
import sys

with open(os.environ["TEST_REX_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if os.environ.get("TEST_REX_FAIL"):
    print("Rex rejected the panel action", file=sys.stderr)
    sys.exit(17)
'''


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.kubectl = self.root / "kubectl"
        self.rex = self.root / "rex"
        self.kubectl.write_text(FAKE_KUBECTL, encoding="utf-8")
        self.rex.write_text(FAKE_REX, encoding="utf-8")
        self.kubectl.chmod(0o755)
        self.rex.chmod(0o755)
        self.kubectl_log = self.root / "kubectl.jsonl"
        self.rex_log = self.root / "rex.jsonl"
        self.env = os.environ.copy()
        self.env.pop("KUBECONFIG", None)
        self.env.pop("AWS_PROFILE", None)
        self.env.update({
            "TEST_KUBECTL_LOG": str(self.kubectl_log),
            "TEST_REX_LOG": str(self.rex_log),
        })
        self.common = [
            "--block", "block-123", "--kubectl", str(self.kubectl),
            "--rex", str(self.rex), "--cwd", str(self.root),
        ]

    def call_observe(self, phase, argv, *, exit_code=0):
        payload = b"".join(os.fsencode(arg) + b"\0" for arg in argv)
        return subprocess.run(
            [sys.executable, str(DISPATCH), "observe", "--phase", phase,
             "--exit-code", str(exit_code), *self.common],
            input=payload, cwd=self.root, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )

    def call_node_shell(self, name):
        return subprocess.run(
            [sys.executable, str(DISPATCH), "node-shell", name, *self.common],
            cwd=self.root, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )

    def read_log(self, path):
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def rex_fields(self):
        calls = self.read_log(self.rex_log)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call[:3], ["do", "-b", "block-123"])
        self.assertGreaterEqual(len(call), 5)
        return call[3], dict(part.split("=", 1) for part in call[4:])

    def test_exec_pre_uses_only_validated_resource_metadata(self):
        raw_shell_command = "echo PASSWORD=secret; touch SHOULD_NOT_EXIST"
        result = self.call_observe(
            "pre", ["-n", "team-a", "--context", "ctx-prod", "exec", "-it", "pod/web-1", "-c", "api", "--", "sh", "-c", raw_shell_command]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        action, fields = self.rex_fields()
        self.assertEqual(action, "rexkube_observe")
        self.assertEqual(fields["profile"], "pod")
        self.assertEqual(fields["kind"], "pod")
        self.assertEqual(fields["name"], "web-1")
        self.assertEqual(fields["context"], "ctx-prod")
        self.assertEqual(fields["namespace"], "team-a")
        self.assertEqual(fields["container"], "api")
        self.assertEqual(fields["kubectl"], str(self.kubectl))
        self.assertFalse(self.read_log(self.kubectl_log))
        self.assertNotIn("PASSWORD", str(self.read_log(self.rex_log)))
        self.assertFalse((self.root / "SHOULD_NOT_EXIST").exists())

    def test_follow_logs_pre_opens_status_only(self):
        self.assertEqual(self.call_observe("pre", ["logs", "-f", "web-1", "--tail=20"]).returncode, 0)
        action, fields = self.rex_fields()
        self.assertEqual(action, "rexkube_observe")
        self.assertEqual((fields["profile"], fields["kind"], fields["name"]), ("pod_status", "pod", "web-1"))
        self.assertEqual((fields["context"], fields["namespace"]), ("prod-cluster", "team-a"))
        self.assertEqual(len(self.read_log(self.kubectl_log)), 2)

    def test_alias_expansion_and_post_success(self):
        self.assertEqual(self.call_observe("post", ["describe", "po", "web-1", "--show-events=false"]).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual((fields["profile"], fields["kind"], fields["name"]), ("pod", "pod", "web-1"))

    def test_named_generic_status_and_rollout(self):
        self.assertEqual(self.call_observe("post", ["get", "deploy/api", "-o", "wide", "--watch=true"]).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual((fields["profile"], fields["kind"], fields["name"]), ("status", "deployment", "api"))
        self.rex_log.unlink()
        self.assertEqual(self.call_observe("post", ["rollout", "restart", "sts/database"]).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual((fields["profile"], fields["kind"], fields["name"]), ("rollout", "statefulset", "database"))

    def test_scale_and_rollout_undo_observe_the_same_workload(self):
        self.assertEqual(self.call_observe(
            "post", ["scale", "--replicas=3", "deployment/api"]
        ).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual((fields["profile"], fields["kind"], fields["name"]),
                         ("rollout", "deployment", "api"))
        self.rex_log.unlink()
        self.assertEqual(self.call_observe(
            "post", ["rollout", "undo", "deployment/api", "--to-revision=2"]
        ).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual((fields["profile"], fields["kind"], fields["name"]),
                         ("rollout", "deployment", "api"))

    def test_scale_needs_one_target_and_replica_count(self):
        for argv in (
            ["scale", "deployment/api"],
            ["scale", "deployment/api", "deployment/other", "--replicas=2"],
            ["scale", "pod/web", "--replicas=2"],
            ["scale", "deployment/api", "--replicas=bogus"],
            ["scale", "deployment/api", "--replicas=2", "--token=private"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.call_observe("post", argv).returncode, 0)
        self.assertFalse(self.read_log(self.rex_log))

    def test_apply_resolves_one_workload_and_manifest_namespace(self):
        (self.root / "manifest.yaml").write_text("kind: Deployment\n", encoding="utf-8")
        self.env["TEST_MANIFEST_NAME"] = "deployment.apps/api"
        self.env["TEST_MANIFEST_NAMESPACE"] = "other-team"
        self.assertEqual(self.call_observe("post", ["apply", "-f", "manifest.yaml"]).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual((fields["profile"], fields["kind"], fields["name"]), ("rollout", "deployment", "api"))
        self.assertEqual(fields["namespace"], "other-team")

    def test_source_kubeconfig_is_made_absolute_and_forwarded(self):
        self.env["KUBECONFIG"] = "a.yaml:b.yaml"
        self.env["AWS_PROFILE"] = "production"
        self.assertEqual(self.call_observe("post", ["get", "pod/web-1"]).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual(fields["kubeconfig"], f"{self.root / 'a.yaml'}:{self.root / 'b.yaml'}")
        self.assertEqual(fields["aws_profile"], "production")
        self.assertEqual(self.read_log(self.kubectl_log)[0]["kubeconfig"], fields["kubeconfig"])

    def test_allowlisted_auth_environment_is_forwarded_as_metadata(self):
        python_dir = Path(sys.executable).parent
        auth_bin = self.root / "auth-bin"
        auth_bin.mkdir()
        (auth_bin / "python3").symlink_to(sys.executable)
        source_path = f"/opt/auth helpers/bin:{python_dir}:{auth_bin}:/usr/bin"
        self.env.update({
            "PATH": source_path,
            "HOME": "source-home",
            "AWS_CONFIG_FILE": "aws/config",
            "AWS_SHARED_CREDENTIALS_FILE": "aws/credentials",
            "GOOGLE_APPLICATION_CREDENTIALS": "gcp/key.json",
            "AZURE_CONFIG_DIR": "azure/config",
            "AWS_REGION": "us-east-1",
        })
        # Fake executables use /usr/bin/env python3 in every CI image.
        self.assertEqual(self.call_observe("post", ["get", "pod/web-1"]).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual(fields["path"], source_path)
        self.assertEqual(fields["home"], str(self.root / "source-home"))
        self.assertEqual(fields["aws_config_file"], str(self.root / "aws/config"))
        self.assertEqual(fields["aws_shared_credentials_file"], str(self.root / "aws/credentials"))
        self.assertEqual(fields["google_application_credentials"], str(self.root / "gcp/key.json"))
        self.assertEqual(fields["azure_config_dir"], str(self.root / "azure/config"))
        self.assertEqual(fields["aws_region"], "us-east-1")

    def test_explicit_scope_and_boolean_follow_flag(self):
        self.assertEqual(self.call_observe(
            "pre", ["--context=dev", "-n=team-b", "--kubeconfig", "cluster.conf",
                    "logs", "--follow=true", "pod/web-1"]
        ).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual((fields["profile"], fields["context"], fields["namespace"]),
                         ("pod_status", "dev", "team-b"))
        self.assertEqual(fields["kubeconfig"], str(self.root / "cluster.conf"))
        self.assertFalse(self.read_log(self.kubectl_log))

    def test_explicit_node_shell(self):
        self.assertEqual(self.call_node_shell("node/worker-1").returncode, 0)
        action, fields = self.rex_fields()
        self.assertEqual(action, "rexkube_node_shell")
        self.assertEqual((fields["kind"], fields["name"], fields["namespace"]), ("node", "worker-1", "default"))
        self.assertNotIn("profile", fields)

    def test_explicit_node_shell_shows_rex_failure(self):
        self.env["TEST_REX_FAIL"] = "1"
        result = self.call_node_shell("worker-1")
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"Rex rejected the panel action", result.stderr)
        self.assertIn(b"Rex could not open the node panel", result.stderr)

    def test_context_with_spaces_stays_one_action_argument(self):
        self.assertEqual(self.call_observe(
            "post", ["--context", "staging cluster", "-n", "team-a", "get", "pod/web-1"]
        ).returncode, 0)
        _, fields = self.rex_fields()
        self.assertEqual(fields["context"], "staging cluster")
        self.assertFalse(self.read_log(self.kubectl_log))

    def test_unsupported_or_failed_commands_never_call_rex(self):
        for phase, argv, code in [
            ("post", ["get", "pods"], 0),
            ("post", ["get", "pod", "one", "two"], 0),
            ("post", ["get", "secret/sensitive"], 0),
            ("post", ["get", "pod/web", "--token=private"], 0),
            ("post", ["get", "pod/web", "--kubeconfig", "one:two"], 0),
            ("post", ["get", "pod/web;touch BAD"], 0),
            ("post", ["get", "pod/web"], 1),
            ("pre", ["logs", "pod/web"], 0),
            ("post", ["logs", "-f", "pod/web"], 0),
        ]:
            with self.subTest(argv=argv):
                self.assertEqual(self.call_observe(phase, argv, exit_code=code).returncode, 0)
        self.assertFalse(self.read_log(self.rex_log))
        self.assertFalse((self.root / "BAD").exists())

    def test_malformed_nul_stream_is_ignored(self):
        result = subprocess.run(
            [sys.executable, str(DISPATCH), "observe", "--phase", "post", *self.common],
            input=b"get\0pod/web", cwd=self.root, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertFalse(self.read_log(self.rex_log))


if __name__ == "__main__":
    unittest.main()
