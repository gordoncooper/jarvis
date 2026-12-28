"""Validate one hosted app's folder: its app file and the objects in deploy/, or its chart's."""

from __future__ import annotations

import functools
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from jarvis.checks import flux_build
from jarvis.checks.rendered import helm_template, kubeconform, policies
from jarvis.env.k3s import core_release
from jarvis.env.runtime import tool
from jarvis.features.app_hosting.network import service_port, var
from jarvis.paths import PRODUCT_ROOT, git_env
from jarvis.schema import values as _values

HOSTING = PRODUCT_ROOT / "core" / "feature" / "app-hosting"
CRD_FILE = HOSTING / "crd" / "app-crd.yaml"
APP_FILE = "app.yaml"
DEPLOY_DIR = "deploy"
API_VERSION = "hosting.jarvis.io/v1"
KIND = "App"
# ${app_host}'s zone in the folder check: app-file holds a route's hostname to <name>[-<entry>].apps.,
# and app-grants, which the cluster alone runs, holds the rest to the env's.
FOLDER_ZONE = "env.invalid"
# What makes a folder a kustomization, to kustomize and Flux alike.
_KUSTOMIZATION_FILES = ("kustomization.yaml", "kustomization.yml", "Kustomization")


def name_problem(name: str) -> str:
    """Why name can't be an app's, in the words of its one rule, the schema of values/apps.yaml; nothing when it can."""
    rule = _values.schema(HOSTING / "values.schema.json")["properties"]["apps"]["propertyNames"]
    return "" if re.fullmatch(rule["pattern"], name) else rule["description"]


def check_folder(folder: Path | str, env_values: dict | None = None, k3s: str | None = None,
                 network: dict[str, str] | None = None, source: str | None = None) -> list[str]:
    """Every problem with one app folder, or none: as the env runs it, given its values, k3s release and network, and a copy's source folder."""
    folder = Path(folder)
    if not folder.is_dir():
        return [f"{folder}: not a folder"]
    name, own = folder.name, source or folder.name
    errors: list[str] = []
    if problem := name_problem(name):
        errors.append(f"{name}: {problem}")
    app_path = folder / APP_FILE
    if not app_path.is_file():
        return [*errors, f"{name}: missing {APP_FILE}; nothing of an app deploys without its app file"]
    try:
        docs = [doc for doc in yaml.safe_load_all(app_path.read_text(encoding="utf-8")) if doc is not None]
    except yaml.YAMLError as exc:
        return [*errors, f"{name}/{APP_FILE}: invalid YAML: {exc}"]
    if len(docs) != 1 or not isinstance(docs[0], dict):
        return [*errors, f"{name}/{APP_FILE}: holds exactly one App"]
    app = docs[0]
    errors.extend(f"{name}/{APP_FILE}: {problem}" for problem in app_problems(app, own, k3s, host=name))
    if errors:
        return errors
    # As the cluster holds it: at the version core reads, a copy's under its own name (core/feature/app-hosting/app/file.yaml).
    app = {**app, "apiVersion": API_VERSION, "metadata": {"name": name}}
    chart = app["spec"].get("chart")
    if chart and (folder / DEPLOY_DIR).exists():
        return [f"{name}/{DEPLOY_DIR}: an app with a chart ships no {DEPLOY_DIR}/; its objects are the chart's"]
    where = f"{name} chart {chart['version']}" if chart else f"{name}/{DEPLOY_DIR}"
    found, error = _objects(str(folder), json.dumps(env_values, sort_keys=True), k3s, json.dumps(
        _stand_ins(app["spec"], name) if network is None else network, sort_keys=True), own)
    if error:
        return [f"{where}: {error}"]
    errors.extend(f"{where}: named port {port['name']}: {problem}"
                  for port in (app["spec"].get("network") or {}).get("ports") or []
                  if isinstance(problem := service_port(found, f"app-{name}", port["service"], port["port"], port["protocol"]), str))
    errors.extend(f"{where}: {problem}" for problem in admission_problems(app, name, found))
    return errors


def _stand_ins(spec: dict, name: str) -> dict[str, str]:
    """A value for each variable the app's file lets deploy/ read, so the app check's strict substitution refuses any other."""
    network = spec.get("network") or {}
    return {**{var("need", need): f"{need}.{name}.{FOLDER_ZONE}:1" for need in network.get("needs") or []},
            **{var("lan_port", port["name"]): "1" for port in network.get("ports") or []}}


def objects(folder: Path, env_values: dict | None, k3s: str | None, network: dict[str, str], app: str | None = None) -> list[dict]:
    """The app's objects as the env runs them (app: the folder's own name, for a copy); none if they fail to build, which validate reports."""
    return _objects(str(folder), json.dumps(env_values, sort_keys=True), k3s, json.dumps(network, sort_keys=True), app or folder.name)[0]


# validate's env-schema and render each read every listed app's objects in one process, so each build is kept by its input.
@functools.cache
def _objects(folder: str, env_values: str, k3s: str | None, network: str, own: str) -> tuple[list[dict], str | None]:
    path = Path(folder)
    chart = yaml.safe_load((path / APP_FILE).read_text(encoding="utf-8"))["spec"].get("chart")
    if chart:
        return chart_objects(path.name, chart, json.loads(env_values), k3s, own, json.loads(network))
    return _deploy_objects(path / DEPLOY_DIR, path.name, json.loads(network), own)


def substituted(values: dict, variables: dict[str, str], *, strict: bool) -> tuple[dict, str | None]:
    """values through flux envsubst, as Flux substitutes deploy/, with only variables in its environment; strict fails an unset one."""
    proc = subprocess.run([tool("flux"), "envsubst", *(["--strict"] if strict else [])], input=yaml.safe_dump(values, sort_keys=False),
                          capture_output=True, text=True, check=False, env=dict(variables))  # fmt: skip
    if proc.returncode:
        return values, proc.stderr.strip() or "flux envsubst failed"
    return yaml.safe_load(proc.stdout) or {}, None


def chart_objects(
    name: str, chart: dict, env_values: dict | None = None, k3s: str | None = None, release: str | None = None,
    network: dict[str, str] | None = None,
) -> tuple[list[dict], str | None]:
    """The chart's objects as helm-controller installs them for app name, in release (its folder's name), its values substituted from network."""
    reads = {**(network or {}), "app_host": f"{name}.apps.{FOLDER_ZONE}"}
    values = []
    for where, each in (("chart values", chart.get("values") or {}), ("the env's values", env_values or {})):
        found, error = substituted(each, reads, strict=True)
        if error:
            return [], f"{where}: {error}; an app's chart reads only the variables a deploy/ app may, and writes a literal $${{x}}"
        values.append(yaml.safe_dump(found))
    kube = (k3s or core_release()[0]).split("+")[0]
    pull = (f"{chart['url']}@{chart['digest']}",) if chart.get("digest") else (chart["url"], "--version", chart["version"])
    out, error = helm_template(release or name, f"app-{name}", pull, tuple(values), kube)
    if error:
        return [], f"helm template failed: {error}"
    return [doc for doc in yaml.safe_load_all(out) if isinstance(doc, dict)], None


def web_labels(folder: Path) -> list[str]:
    """The host label of each web entry of the app in folder: <name>, or <name>-<entry> for a named one."""
    spec = yaml.safe_load((folder / APP_FILE).read_text(encoding="utf-8"))["spec"]
    return [folder.name + (f"-{entry['name']}" if entry.get("name") else "")
            for entry in (spec.get("network") or {}).get("web") or []]


def app_problems(app: dict, name: str, k3s: str | None = None, *, host: str | None = None) -> list[str]:
    """The folder's rules (one App, named after its folder), then kubeconform against the App CRD; host is a copy's name, which starts its web names."""
    if app.get("apiVersion") not in _served() or app.get("kind") != KIND:
        return [f"apiVersion and kind are {API_VERSION} {KIND}"]
    metadata = app.get("metadata")
    if not isinstance(metadata, dict) or set(metadata) != {"name"}:
        return ["metadata holds the name only; core sets the namespace"]
    if metadata.get("name") != name:
        return [f"metadata.name is {metadata.get('name')!r}; an app's name is its folder name, {name}"]
    errors = list(_schema_problems(json.dumps(app, sort_keys=True, default=str), k3s or core_release()[0]))
    if not errors:
        for entry in ((app["spec"].get("network") or {}).get("web") or []):
            if entry.get("name") and len(host or name) + 1 + len(entry["name"]) > 63:
                errors.append(f"spec.network.web: entry {entry['name']!r} makes host label {host or name}-{entry['name']}, longer than 63")
    return errors


@functools.cache
def _served() -> list[str]:
    """Each apiVersion the App CRD serves, all under one schema."""
    spec = yaml.safe_load(CRD_FILE.read_text(encoding="utf-8"))["spec"]
    return [f"{spec['group']}/{version['name']}" for version in spec["versions"] if version["served"]]


# validate's env-schema and render each check every listed app, so one process checks the same App
# and objects again: each verdict is kept by its input.
@functools.cache
def _schema_problems(app: str, k3s: str) -> tuple[str, ...]:
    return tuple(kubeconform([yaml.safe_load(CRD_FILE.read_text(encoding="utf-8")), json.loads(app)], k3s))


def _kustomizations(folder: Path) -> list[Path]:
    """The folders Flux hands kustomize as a kustomization: folder, or if it isn't one, each nearest one below it."""
    if any((folder / file).is_file() for file in _KUSTOMIZATION_FILES):
        return [folder]
    return [found for child in sorted(folder.iterdir()) if child.is_dir() for found in _kustomizations(child)]


def _deploy_objects(deploy: Path, name: str, network: dict[str, str], own: str) -> tuple[list[dict], str | None]:
    """deploy/'s objects as app name's own Flux Kustomization builds them from its source, which holds deploy/ alone (in folder own), without links."""
    if deploy.is_symlink() or not deploy.is_dir():
        return [], f"missing; the app's objects live in {DEPLOY_DIR}/"
    wiring = (HOSTING / "app-deploy" / "deploy.yaml").read_text(encoding="utf-8").replace("${app_name}", name).replace("${app_folder}", own)
    kustomization = next(doc for doc in yaml.safe_load_all(wiring) if flux_build.is_flux_kustomization(doc))
    with tempfile.TemporaryDirectory(prefix="jarvis-app-") as work:
        stage = Path(work) / own / DEPLOY_DIR
        shutil.copytree(deploy, stage, ignore=lambda folder, names: [item for item in names if Path(folder, item).is_symlink()])
        # The flux CLI reads any file or folder a kustomization names, where the cluster's Flux reads its source alone, so kustomize
        # localize goes first and refuses one outside its scope: no app puts the operator's own files in its objects. Its verify
        # step looks in the wrong place for a folder two or more below the scope, and flux build does that job.
        for number, folder in enumerate(_kustomizations(stage)):
            proc = subprocess.run([tool("kustomize"), "localize", str(folder), f"{work}/localized-{number}", "--scope", str(stage), "--no-verify"],
                                  capture_output=True, text=True, check=False, env={**git_env(), **flux_build.NO_REMOTE})  # fmt: skip
            if proc.returncode:
                reason = proc.stderr.strip().replace(f"{work}/", "")
                return [], f"kustomize failed (it reads nothing remote, nor outside {DEPLOY_DIR}/): {reason}"
        docs, error = flux_build.build(Path(work), kustomization, {**network, "app_host": f"{name}.apps.{FOLDER_ZONE}"})
    return docs, error or (None if docs else "builds no object; a link isn't read")


def stand_in_crd(group: str, version: str, kind: str) -> dict:
    """A schemaless CRD for a kind that is not built in, which the Kyverno CLI and a loopback API server need."""
    plural = kind.lower() + "s"
    return {
        "apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
        # A *.k8s.io group needs this annotation; the real Gateway API CRDs carry an approved one.
        "metadata": {"name": f"{plural}.{group}", "annotations": {"api-approved.kubernetes.io": "unapproved, stand-in"}},
        "spec": {"group": group, "scope": "Namespaced",
                 "names": {"kind": kind, "plural": plural, "singular": kind.lower(), "listKind": f"{kind}List"},
                 "versions": [{"name": version, "served": True, "storage": True,
                               "schema": {"openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}}]},
    }  # fmt: skip


def app_file_binding(name: str) -> dict:
    """The shipped app-file binding as it resolves in app-<name>: the CLI resolves no selector paramRef."""
    binding = next(doc for doc in yaml.safe_load_all((HOSTING / "policies" / "admission.yaml").read_text(encoding="utf-8"))
                   if (doc["kind"], doc["metadata"]["name"]) == ("ValidatingAdmissionPolicyBinding", "app-file"))
    action = binding["spec"]["paramRef"]["parameterNotFoundAction"]
    binding["spec"]["paramRef"] = {"name": name, "namespace": f"app-{name}", "parameterNotFoundAction": action}
    return binding


def userinfo(username: str) -> dict:
    return {"apiVersion": "cli.kyverno.io/v1alpha1", "kind": "UserInfo", "metadata": {"name": "u"},
            "userInfo": {"username": username, "groups": ["system:authenticated"]}}


def mutated(docs: list[dict], username: str, names: tuple[str, ...] = ("app-priority", "app-gpu"),
            context: tuple[dict, ...] = ()) -> tuple[list[dict], str]:
    """docs as the MutatingPolicies names leave them when username writes them (context: what they read), and the CLI's error."""
    files = {"policy": [doc for file in ("priority.yaml", "gpu.yaml") for doc in yaml.safe_load_all((HOSTING / file).read_text(encoding="utf-8"))
                        if doc["kind"] == "MutatingPolicy" and doc["metadata"]["name"] in names],
             "resources": docs, "userinfo": [userinfo(username)],
             "context": [{"apiVersion": "cli.kyverno.io/v1alpha1", "kind": "Context", "metadata": {"name": "c"},
                          "spec": {"resources": list(context)}}],
             "values": [_namespace_values(doc["metadata"] for doc in context if doc.get("kind") == "Namespace")],
             "crd": list(yaml.safe_load_all(CRD_FILE.read_text(encoding="utf-8")))}  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="jarvis-mutate-") as work:
        for key, value in files.items():
            (Path(work) / f"{key}.yaml").write_text(yaml.safe_dump_all(value, sort_keys=False), encoding="utf-8")
        out = Path(work) / "out.yaml"
        proc = subprocess.run(
            [tool("kyverno"), "apply", f"{work}/policy.yaml", "--resource", f"{work}/resources.yaml", "--remove-color",
             "--userinfo", f"{work}/userinfo.yaml", "--context-file", f"{work}/context.yaml", "--values-file",
             f"{work}/values.yaml", "--crd-paths", f"{work}/crd.yaml", "-o", str(out)],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        if proc.returncode or ", error: 0," not in proc.stdout:
            return docs, (proc.stderr or proc.stdout).strip()
        changed = {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(out.read_text(encoding="utf-8")) if doc} if out.is_file() else {}
    return [changed.get((doc.get("kind"), (doc.get("metadata") or {}).get("name")), doc) for doc in docs], ""


def _namespace_values(namespaces: Iterable[dict]) -> dict:
    """The Kyverno CLI's stand-in for the namespaces it reads: each one's name and labels."""
    return {"apiVersion": "cli.kyverno.io/v1alpha1", "kind": "Value", "metadata": {"name": "v"},
            "namespaceSelector": [{"name": meta["name"], "labels": meta.get("labels") or {}} for meta in namespaces]}


def _readable(value: Any) -> Any:
    """value as Kyverno can write and PyYAML read it back: Kyverno misindents text of several lines that starts with an empty one or a space."""
    if isinstance(value, dict):
        return {key: _readable(each) for key, each in value.items()}
    if isinstance(value, list):
        return [_readable(each) for each in value]
    return value.lstrip() if isinstance(value, str) and "\n" in value else value


def admission_problems(app: dict, name: str, objects: list[dict]) -> list[str]:
    """What app-tenant and app-file refuse of objects as the app's tenant applies them, after app-priority and app-gpu."""
    return list(_admission(json.dumps([app, name, objects], sort_keys=True, default=str)))


@functools.cache
def _admission(key: str) -> tuple[str, ...]:
    app, name, objects = json.loads(key)
    objects = _readable(objects)
    namespace, tenant = f"app-{name}", f"system:serviceaccount:flux-system:app-{name}"
    objects = [{**doc, "metadata": {"namespace": namespace, **(doc.get("metadata") or {})}} for doc in objects]
    labels = {"kubernetes.io/metadata.name": namespace, "hosting.jarvis.io/app": name}
    in_namespace = {**app, "metadata": {**app["metadata"], "namespace": namespace}}
    objects, error = mutated(objects, tenant, context=(
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace, "labels": labels}}, in_namespace))
    if error:
        return (f"app-priority, app-gpu: {error}",)
    rules = [doc for doc in yaml.safe_load_all((HOSTING / "policies" / "admission.yaml").read_text(encoding="utf-8"))
             if doc["metadata"]["name"] == "app-tenant" or (doc["kind"], doc["metadata"]["name"]) == ("ValidatingAdmissionPolicy", "app-file")]
    values = _namespace_values([{"name": namespace, "labels": labels}])
    return tuple(policies(objects, [*rules, app_file_binding(name)], {
        "--parameter-resource": [in_namespace], "--values-file": [values],
        "--userinfo": [userinfo(tenant)], "--crd-paths": [stand_in_crd("gateway.networking.k8s.io", "v1", "HTTPRoute")]}))  # fmt: skip
