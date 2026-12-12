"""Turn a small, unambiguous subset of kubectl calls into Rex panel actions.

The zsh wrapper passes the *expanded argv*, separated by NUL bytes, on stdin.
Only validated resource coordinates are sent to Rex. In particular, neither a
shell command string nor arguments after ``kubectl exec --`` leave this process.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


MAX_INPUT = 256 * 1024
MAX_ARGS = 256
MAX_VALUE = 4096
COMMAND_TIMEOUT = 5

NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\Z")
NAMESPACE_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")
BLOCK_RE = re.compile(r"[A-Za-z0-9._:-]+\Z")

# Restrict automatic panels to operational resources. In particular, a named
# Secret or ConfigMap must not create a second, continuously updating viewer.
KINDS = {
    "pod": "pod", "pods": "pod", "po": "pod",
    "node": "node", "nodes": "node", "no": "node",
    "deployment": "deployment", "deployments": "deployment", "deploy": "deployment",
    "statefulset": "statefulset", "statefulsets": "statefulset", "sts": "statefulset",
    "daemonset": "daemonset", "daemonsets": "daemonset", "ds": "daemonset",
    "replicaset": "replicaset", "replicasets": "replicaset", "rs": "replicaset",
    "service": "service", "services": "service", "svc": "service",
    "job": "job", "jobs": "job",
    "cronjob": "cronjob", "cronjobs": "cronjob", "cj": "cronjob",
    "ingress": "ingress", "ingresses": "ingress", "ing": "ingress",
    "persistentvolumeclaim": "persistentvolumeclaim", "persistentvolumeclaims": "persistentvolumeclaim", "pvc": "persistentvolumeclaim", "pvcs": "persistentvolumeclaim",
    "persistentvolume": "persistentvolume", "persistentvolumes": "persistentvolume", "pv": "persistentvolume", "pvs": "persistentvolume",
    "namespace": "namespace", "namespaces": "namespace", "ns": "namespace",
    "horizontalpodautoscaler": "horizontalpodautoscaler", "horizontalpodautoscalers": "horizontalpodautoscaler", "hpa": "horizontalpodautoscaler",
    "poddisruptionbudget": "poddisruptionbudget", "poddisruptionbudgets": "poddisruptionbudget", "pdb": "poddisruptionbudget",
}
ROLLOUT_KINDS = {"deployment", "statefulset", "daemonset"}

GLOBAL_VALUE_FLAGS = {
    "-n": "namespace", "--namespace": "namespace",
    "--context": "context", "--kubeconfig": "kubeconfig",
}
VALUE_FLAGS = {
    "get": {"-o", "--output", "--sort-by", "--chunk-size"},
    "describe": set(),
    "logs": {"--tail", "--since", "--since-time", "--limit-bytes", "--max-log-requests"},
    "exec": {"--pod-running-timeout"},
    "debug": {"--image", "--profile", "--target"},
    "rollout": {"--to-revision"},
    "scale": {"--replicas"},
    "apply": {"-f", "--filename"},
}
BOOLEAN_FLAGS = {
    "get": {"-w", "--watch", "--watch-only", "--show-labels", "--ignore-not-found", "--no-headers"},
    "describe": {"--show-events"},
    "logs": {"-f", "--follow", "--timestamps", "--prefix", "--previous", "-p", "--ignore-errors", "--all-containers"},
    "exec": {"-i", "-t", "-it", "-ti", "--stdin", "--tty", "--quiet"},
    "debug": {"-i", "-t", "-it", "-ti", "--stdin", "--tty"},
    "rollout": set(),
    "scale": set(),
    "apply": set(),
}


@dataclass
class Options:
    namespace: str | None = None
    context: str | None = None
    kubeconfig: str | None = None
    container: str | None = None
    follow: bool = False
    filename: str | None = None
    replicas: str | None = None


@dataclass(frozen=True)
class Trigger:
    profile: str
    kind: str
    name: str
    options: Options


def _clean(value: str, *, max_length: int = MAX_VALUE) -> bool:
    if not value or any(ord(character) < 32 or ord(character) == 127 for character in value):
        return False
    try:
        return len(value.encode("utf-8")) <= max_length
    except UnicodeError:
        return False


def _valid_name(value: str) -> bool:
    return (
        len(value) <= 253
        and bool(NAME_RE.fullmatch(value))
        and all(0 < len(part) <= 63 and not part.endswith("-") for part in value.split("."))
    )


def _valid_namespace(value: str) -> bool:
    return len(value) <= 63 and bool(NAMESPACE_RE.fullmatch(value))


def _read_argv() -> list[str] | None:
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    if not raw:
        return []
    if len(raw) > MAX_INPUT or not raw.endswith(b"\0"):
        return None
    parts = raw[:-1].split(b"\0")
    if len(parts) > MAX_ARGS:
        return None
    return [part.decode("utf-8", "surrogateescape") for part in parts]


def _option_value(tokens: list[str], index: int, name: str) -> tuple[str, int] | None:
    token = tokens[index]
    if token == name:
        if index + 1 >= len(tokens):
            return None
        return tokens[index + 1], 2
    if token.startswith(name + "="):
        return token[len(name) + 1 :], 1
    if name in {"-n", "-c", "-o"} and token.startswith(name) and len(token) > len(name):
        value = token[len(name) :]
        return value[1:] if value.startswith("=") else value, 1
    if name == "-f" and token.startswith("-f") and len(token) > 2:
        value = token[2:]
        return value[1:] if value.startswith("=") else value, 1
    return None


def _assign(options: Options, field: str, value: str) -> bool:
    if not _clean(value) or getattr(options, field) is not None:
        return False
    if field == "namespace" and not _valid_namespace(value):
        return False
    if field == "container" and (not _valid_namespace(value) or len(value) > 63):
        return False
    if field == "filename" and (value == "-" or value.startswith(("http://", "https://"))):
        return False
    if field == "kubeconfig" and os.pathsep in value:
        # An explicit --kubeconfig names one file. The env var is a path list.
        return False
    setattr(options, field, value)
    return True


def _parse_flags(tokens: list[str], verb: str, options: Options, *, prefix: bool = False) -> list[str] | None:
    """Extract only flags whose meaning is known for this verb."""
    positional: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if not token.startswith("-") or token == "-":
            if prefix:
                return None
            positional.append(token)
            index += 1
            continue
        if token == "--":
            return None
        handled = False
        for name, field in GLOBAL_VALUE_FLAGS.items():
            result = _option_value(tokens, index, name)
            if result is not None:
                value, consumed = result
                if not _assign(options, field, value):
                    return None
                index += consumed
                handled = True
                break
        if handled:
            continue
        if prefix:
            return None
        if verb in {"logs", "exec"}:
            for name in ("-c", "--container"):
                result = _option_value(tokens, index, name)
                if result is not None:
                    value, consumed = result
                    if not _assign(options, "container", value):
                        return None
                    index += consumed
                    handled = True
                    break
        if handled:
            continue
        for name in VALUE_FLAGS.get(verb, ()):
            result = _option_value(tokens, index, name)
            if result is not None:
                value, consumed = result
                if name in {"-f", "--filename"}:
                    if not _assign(options, "filename", value):
                        return None
                elif name == "--replicas":
                    if not _assign(options, "replicas", value) or not value.isascii() or not value.isdecimal():
                        return None
                elif name == "--to-revision":
                    if not value.isascii() or not value.isdecimal():
                        return None
                elif not _clean(value):
                    return None
                index += consumed
                handled = True
                break
        if handled:
            continue
        flag, separator, bool_value = token.partition("=")
        if flag in BOOLEAN_FLAGS.get(verb, ()) and (
            not separator or bool_value in {"true", "false"}
        ):
            if verb == "logs" and flag in {"-f", "--follow"}:
                options.follow = not separator or bool_value == "true"
            index += 1
            continue
        return None
    return positional


def _split_verb(argv: list[str]) -> tuple[str, list[str], Options] | None:
    options = Options()
    index = 0
    while index < len(argv) and argv[index].startswith("-"):
        found = False
        for name, field in GLOBAL_VALUE_FLAGS.items():
            result = _option_value(argv, index, name)
            if result is not None:
                value, consumed = result
                if not _assign(options, field, value):
                    return None
                index += consumed
                found = True
                break
        if not found:
            return None
    if index >= len(argv):
        return None
    return argv[index], argv[index + 1 :], options


def _resource(parts: list[str], *, bare_kind: str | None = None) -> tuple[str, str] | None:
    if len(parts) == 1:
        if "/" in parts[0]:
            raw_kind, name = parts[0].split("/", 1)
        elif bare_kind is not None:
            raw_kind, name = bare_kind, parts[0]
        else:
            return None
    elif len(parts) == 2 and bare_kind is None:
        raw_kind, name = parts
    else:
        return None
    kind = KINDS.get(raw_kind)
    if kind is None or not _valid_name(name):
        return None
    return kind, name


def _parse_trigger(argv: list[str], phase: str, exit_code: int) -> Trigger | None:
    split = _split_verb(argv)
    if split is None:
        return None
    verb, body, options = split
    if verb not in VALUE_FLAGS:
        return None
    if phase == "pre" and verb not in {"exec", "debug", "logs"}:
        return None
    if phase == "post" and (exit_code != 0 or verb not in {"get", "describe", "logs", "rollout", "scale", "apply"}):
        return None
    if "--" in body:
        if verb not in {"exec", "debug"}:
            return None
        barrier = body.index("--")
        if verb == "exec" and barrier == len(body) - 1:
            return None
        body = body[:barrier]
    elif verb == "exec":
        # Without the separator, trailing command arguments are ambiguous.
        return None
    positional = _parse_flags(body, verb, options)
    if positional is None:
        return None
    if verb in {"get", "describe"}:
        target = _resource(positional)
        if target is None:
            return None
        kind, name = target
        profile = "pod" if kind == "pod" else "node" if kind == "node" else "status"
        return Trigger(profile, kind, name, options)
    if verb == "logs":
        target = _resource(positional, bare_kind="pod")
        if target is None or target[0] != "pod":
            return None
        if phase == "pre" and options.follow:
            return Trigger("pod_status", "pod", target[1], options)
        if phase == "post" and not options.follow:
            return Trigger("pod", "pod", target[1], options)
        return None
    if verb == "exec":
        target = _resource(positional, bare_kind="pod")
        return Trigger("pod", "pod", target[1], options) if target and target[0] == "pod" else None
    if verb == "debug":
        target = _resource(positional)
        return Trigger("node", "node", target[1], options) if target and target[0] == "node" else None
    if verb == "rollout":
        if not positional or positional[0] not in {"restart", "undo"}:
            return None
        target = _resource(positional[1:])
        if target is None or target[0] not in ROLLOUT_KINDS:
            return None
        return Trigger("rollout", target[0], target[1], options)
    if verb == "scale":
        target = _resource(positional)
        if target is None or target[0] not in {"deployment", "statefulset"} or options.replicas is None:
            return None
        return Trigger("rollout", target[0], target[1], options)
    if verb == "apply" and not positional and options.filename:
        return Trigger("apply", "", "", options)
    return None


def _path(value: str, cwd: str) -> str | None:
    if not _clean(value):
        return None
    result = os.path.abspath(os.path.join(cwd, value))
    return result if _clean(result) else None


def _kubeconfig(options: Options, cwd: str) -> str | None:
    raw = options.kubeconfig if options.kubeconfig is not None else os.environ.get("KUBECONFIG")
    if raw is None or raw == "":
        return None
    paths = raw.split(os.pathsep) if options.kubeconfig is None else [raw]
    normalized = [_path(part, cwd) for part in paths]
    if not normalized or any(part is None for part in normalized):
        return None
    joined = os.pathsep.join(normalized)  # type: ignore[arg-type]
    return joined if _clean(joined) else None


def _kubectl_output(kubectl: str, arguments: list[str], cwd: str, env: dict[str, str]) -> str | None:
    try:
        result = subprocess.run(
            [kubectl, *arguments], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", timeout=COMMAND_TIMEOUT, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def _resolve_scope(
    options: Options, kind: str, kubectl: str, cwd: str
) -> tuple[str, str, str | None, dict[str, str]] | None:
    kubeconfig = _kubeconfig(options, cwd)
    if (options.kubeconfig or os.environ.get("KUBECONFIG")) and kubeconfig is None:
        return None
    env = os.environ.copy()
    if kubeconfig is not None:
        env["KUBECONFIG"] = kubeconfig
    context = options.context
    if context is None:
        output = _kubectl_output(kubectl, ["config", "current-context"], cwd, env)
        if output is None:
            return None
        context = output.rstrip("\r\n")
    if not _clean(context, max_length=253) or context.startswith("-"):
        return None
    namespace = options.namespace
    if namespace is None:
        if kind == "node":
            namespace = "default"
        else:
            output = _kubectl_output(
                kubectl, ["--context", context, "config", "view", "--minify", "-o", "jsonpath={..namespace}"], cwd, env
            )
            if output is None:
                return None
            namespace = output.strip() or "default"
    if not _valid_namespace(namespace):
        return None
    return context, namespace, kubeconfig, env


def _resolve_apply(
    trigger: Trigger, context: str, namespace: str, kubectl: str, cwd: str, env: dict[str, str]
) -> tuple[Trigger, str] | None:
    filename = trigger.options.filename
    local_path = _path(filename, cwd) if filename is not None else None
    if local_path is None or not Path(local_path).exists():
        return None
    prefix = ["--context", context]
    if trigger.options.namespace is not None:
        prefix += ["-n", namespace]
    result = _kubectl_output(kubectl, [*prefix, "get", "-f", filename, "-o", "name"], cwd, env)
    if result is None:
        return None
    lines = [line.strip() for line in result.splitlines() if line.strip()]
    if len(lines) != 1 or "/" not in lines[0]:
        return None
    raw_kind, name = lines[0].split("/", 1)
    kind = KINDS.get(raw_kind.split(".", 1)[0])
    if kind is None or (kind != "pod" and kind not in ROLLOUT_KINDS) or not _valid_name(name):
        return None
    # A manifest can specify a namespace different from the current one.
    found_namespace = _kubectl_output(
        kubectl, [*prefix, "get", "-f", filename, "-o", "jsonpath={.metadata.namespace}"], cwd, env
    )
    if found_namespace is None:
        return None
    effective_namespace = found_namespace.strip() or namespace
    if not _valid_namespace(effective_namespace):
        return None
    return Trigger("pod" if kind == "pod" else "rollout", kind, name, trigger.options), effective_namespace


def _send_action(
    rex: str, block: str, action: str, fields: dict[str, str], *, quiet: bool = True
) -> bool:
    arguments = [rex, "do", "-b", block, action]
    for key, value in fields.items():
        if not _clean(value, max_length=8192 if key == "path" else MAX_VALUE):
            return False
        arguments.append(f"{key}={value}")
    try:
        result = subprocess.run(
            arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL if quiet else None,
            timeout=COMMAND_TIMEOUT, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _metadata(args: argparse.Namespace, options: Options, kind: str) -> tuple[dict[str, str], dict[str, str]] | None:
    if not (os.path.isabs(args.kubectl) and os.path.isabs(args.rex) and os.path.isabs(args.cwd)):
        return None
    if not all(_clean(value, max_length=2048) for value in (args.kubectl, args.rex, args.cwd)):
        return None
    if not BLOCK_RE.fullmatch(args.block):
        return None
    scope = _resolve_scope(options, kind, args.kubectl, args.cwd)
    if scope is None:
        return None
    context, namespace, kubeconfig, env = scope
    fields = {
        "context": context, "namespace": namespace, "kubectl": args.kubectl, "cwd": args.cwd,
    }
    if kubeconfig is not None:
        fields["kubeconfig"] = kubeconfig
    if options.container is not None:
        fields["container"] = options.container
    source_path = os.environ.get("PATH")
    if source_path:
        if not _clean(source_path, max_length=8192):
            return None
        fields["path"] = source_path
    for env_name, field_name in (
        ("HOME", "home"),
        ("AWS_CONFIG_FILE", "aws_config_file"),
        ("AWS_SHARED_CREDENTIALS_FILE", "aws_shared_credentials_file"),
        ("GOOGLE_APPLICATION_CREDENTIALS", "google_application_credentials"),
        ("AZURE_CONFIG_DIR", "azure_config_dir"),
    ):
        raw = os.environ.get(env_name)
        if raw:
            normalized = _path(raw, args.cwd)
            if normalized is None or not _clean(normalized, max_length=2048):
                return None
            fields[field_name] = normalized
    for env_name, field_name in (
        ("AWS_PROFILE", "aws_profile"),
        ("AWS_REGION", "aws_region"),
    ):
        raw = os.environ.get(env_name)
        if raw:
            if not _clean(raw, max_length=128):
                return None
            fields[field_name] = raw
    return fields, env


def _observe(args: argparse.Namespace) -> int:
    argv = _read_argv()
    if argv is None:
        return 0
    trigger = _parse_trigger(argv, args.phase, args.exit_code)
    if trigger is None:
        return 0
    prepared = _metadata(args, trigger.options, trigger.kind)
    if prepared is None:
        return 0
    fields, env = prepared
    if trigger.profile == "apply":
        resolved = _resolve_apply(trigger, fields["context"], fields["namespace"], args.kubectl, args.cwd, env)
        if resolved is None:
            return 0
        trigger, fields["namespace"] = resolved
    action_fields = {
        "profile": trigger.profile, "kind": trigger.kind, "name": trigger.name,
        **fields,
    }
    _send_action(args.rex, args.block, "rexkube_observe", action_fields)
    return 0


def _node_shell(args: argparse.Namespace) -> int:
    target = _resource([args.name], bare_kind="node")
    if target is None or target[0] != "node":
        print("rexkube: invalid node name", file=sys.stderr)
        return 1
    options = Options()
    prepared = _metadata(args, options, "node")
    if prepared is None:
        print("rexkube: could not resolve the current Kubernetes context", file=sys.stderr)
        return 1
    fields, _ = prepared
    if _send_action(
        args.rex, args.block, "rexkube_node_shell", {"kind": "node", "name": target[1], **fields}, quiet=False
    ):
        return 0
    print("rexkube: Rex could not open the node panel", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dispatch kubectl resource observations to Rex")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def common(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument("--block", required=True)
        subparser.add_argument("--kubectl", required=True)
        subparser.add_argument("--rex", required=True)
        subparser.add_argument("--cwd", required=True)

    observe = subparsers.add_parser("observe")
    common(observe)
    observe.add_argument("--phase", choices=("pre", "post"), required=True)
    observe.add_argument("--exit-code", type=int, default=0)

    node_shell = subparsers.add_parser("node-shell")
    node_shell.add_argument("name")
    common(node_shell)

    args = parser.parse_args(argv)
    if args.command == "observe":
        return _observe(args)
    return _node_shell(args)


if __name__ == "__main__":
    raise SystemExit(main())
