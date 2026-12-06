"""What an env deploys, checked by the upstream tools: kubeconform for schemas, the Kyverno CLI for
core's rules: those the cluster also enforces at admission (core/platform/kyverno/rules/rules.yaml,
as the env's build applies them, a feature's exception included, but without their namespace scope)
and those only Git keeps (git-rules.yaml beside this file).

The objects are Flux's build of every path on the root artifact (flux_build.env_tree) and each
HelmRelease's chart, rendered by `helm template` from the source the build names, with the
release's values, at the env's Kubernetes version. Each chart is pulled once into the jarvis
cache, an OCI chart by the digest its source pins (what Flux pulls) and a Helm repository's by
its version, and rendered from there, so a run with the cache reaches no chart host.
helm-controller renders the same way; its postRenderers are not applied here. A hosted app's
objects are the app checks' to read: its deploy/ paths read the apps repository, and its chart's
release, run as its tenant, is left out here: only a release run as flux-platform is rendered. k3s's own charts (Traefik, configured by a HelmChartConfig) ship inside
k3s and are not rendered.

kubeconform reads the CRDs these objects carry themselves and the ones the pinned flux CLI
installs, then the kinds k3s ships with no CRD among them (Gateway, HTTPRoute, HelmChartConfig) from
schemas/ beside this file, copied from datreeio/CRDs-catalog at 3eb90d4, then Kubernetes' schemas.
Every object must find a schema. CustomResourceDefinitions are not sent:
kubernetes-json-schema has none for them, the API server checks them in e2e, and here each one's
own schema checks its objects.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

from jarvis import paths as _paths
from jarvis.checks.flux_build import env_tree
from jarvis.env.k3s import release
from jarvis.schema.env import env_dirs, kubernetes_version_from_k3s

GIT_RULES = Path(__file__).with_name("git-rules.yaml")
SCHEMAS = Path(__file__).with_name("schemas")
_LAYOUT = "/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _cache(name: str) -> Path:
    """A download cache in the jarvis cache. kubeconform's schemas are fixed by the Kubernetes
    version, and a chart by the digest its OCI source pins (an app's chart, or one from a Helm
    repository, by its version), so one cache serves every run."""
    path = _paths.cache_dir() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise RuntimeError(f"{name} is not on PATH (run jarvis doctor)")
    return path


def _key(doc: dict) -> tuple[str, str, str]:
    meta = doc.get("metadata") or {}
    return str(doc.get("kind")), str(meta.get("namespace") or ""), str(meta.get("name") or "")


def _chart(release_doc: dict, sources: dict[tuple[str, str, str], dict]) -> tuple[list[str], str | None]:
    """The chart argument and flags `helm pull` takes for the release's source."""
    spec = release_doc.get("spec") or {}
    namespace = _key(release_doc)[1]
    if ref := spec.get("chartRef"):
        source = sources.get((str(ref.get("kind")), str(ref.get("namespace") or namespace), str(ref.get("name"))))
        digest = ((source or {}).get("spec") or {}).get("ref", {}).get("digest")
        if source is None or source["kind"] != "OCIRepository" or not digest:
            return [], f"chartRef {ref.get('kind')}/{ref.get('name')} is not an OCIRepository with spec.ref.digest in the build"
        return [f"{source['spec']['url']}@{digest}"], None
    chart = (spec.get("chart") or {}).get("spec") or {}
    ref = chart.get("sourceRef") or {}
    source = sources.get(("HelmRepository", str(ref.get("namespace") or namespace), str(ref.get("name"))))
    if source is None:
        return [], f"chart sourceRef HelmRepository/{ref.get('name')} is not in the build"
    return [str(chart.get("chart")), "--repo", source["spec"]["url"], "--version", str(chart.get("version"))], None


@functools.cache
def _pulled(chart: tuple[str, ...]) -> tuple[str, str]:
    """The chart's archive in the cache, pulled by `helm pull` the first time, and the pull's error.
    A finished pull is renamed into place whole, so runs side by side never read half of one."""
    folder = _cache("charts") / hashlib.sha256("\0".join(chart).encode()).hexdigest()[:32]
    if not folder.is_dir():
        work = tempfile.mkdtemp(prefix=".pull-", dir=folder.parent)
        proc = subprocess.run([_tool("helm"), "pull", *chart, "--destination", work], capture_output=True, text=True, check=False)
        if proc.returncode:
            shutil.rmtree(work, ignore_errors=True)
            return "", proc.stderr.strip()
        try:
            os.rename(work, folder)
        except OSError:  # another run cached it first
            shutil.rmtree(work, ignore_errors=True)
    archives = sorted(folder.glob("*.tgz"))
    return (str(archives[0]), "") if len(archives) == 1 else ("", f"{folder} holds {len(archives)} chart archives, not one")


@functools.cache
def helm_template(release_name: str, namespace: str, chart: tuple[str, ...], values: tuple[str, ...], kube: str) -> tuple[str, str]:
    """helm template's output and error for one release, its values files merged by Helm in order;
    the same release renders once per run."""
    archive, error = _pulled(chart)
    if error:
        return "", error
    with tempfile.TemporaryDirectory(prefix="jarvis-values-") as work:
        files: list[str] = []
        for index, text in enumerate(values):
            path = Path(work) / f"{index}.yaml"
            path.write_text(text, encoding="utf-8")
            files += ["--values", str(path)]
        proc = subprocess.run(
            [_tool("helm"), "template", release_name, archive, "--namespace", namespace, *files,
             "--kube-version", kube, "--include-crds", "--skip-tests"],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
    return (proc.stdout, "") if proc.returncode == 0 else ("", proc.stderr.strip())


def env_objects(root: Path, env: str) -> tuple[list[dict], list[str], str]:
    """Every object the env's Flux paths apply, its charts rendered, and the env's k3s version."""
    values = yaml.safe_load((root / "envs" / env / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    k3s = release(values)[0]
    tree = env_tree(root, f"envs/{env}/flux")
    if tree.error:
        return [], [tree.error], k3s
    problems = [f"{p.kustomization['metadata']['name']}: {p.error}" for p in tree.paths if p.error]
    docs = tree.env_docs + [doc for path in tree.paths for doc in path.docs]
    sources = {_key(doc): doc for doc in docs if doc.get("kind") in ("OCIRepository", "HelmRepository")}
    rendered: list[dict] = []
    for doc in docs:
        if doc.get("kind") != "HelmRelease" or (doc.get("spec") or {}).get("serviceAccountName") != "flux-platform":
            continue
        _, namespace, name = _key(doc)
        spec = doc.get("spec") or {}
        chart, error = _chart(doc, sources)
        if spec.get("valuesFrom"):
            error = "valuesFrom is read on the cluster, so its chart cannot be rendered here"
        if not error:
            out, error = helm_template(
                str(spec.get("releaseName") or name), str(spec.get("targetNamespace") or namespace), tuple(chart),
                (yaml.safe_dump(spec.get("values") or {}),), k3s.split("+")[0],
            )  # fmt: skip
            rendered += [item for item in yaml.load_all(out, Loader=_LOADER) if isinstance(item, dict)]
        if error:
            problems.append(f"HelmRelease {namespace}/{name}: {error}")
    return docs + rendered, problems, k3s


def _forbid_unknown_fields(node: object) -> None:
    """kubeconform -strict does not close CRD objects, so close every object that lists properties."""
    if isinstance(node, dict):
        if "properties" in node and "additionalProperties" not in node and not node.get("x-kubernetes-preserve-unknown-fields"):
            node["additionalProperties"] = False
        for value in node.values():
            _forbid_unknown_fields(value)
    elif isinstance(node, list):
        for value in node:
            _forbid_unknown_fields(value)


def _crd_schemas(docs: list[dict], out: Path) -> None:
    """A kubeconform schema location from the CRDs among docs and those the flux CLI installs."""
    proc = subprocess.run([_tool("flux"), "install", "--export"], capture_output=True, text=True, check=False)
    if proc.returncode:
        raise RuntimeError(f"flux install --export failed: {proc.stderr.strip()}")
    flux = proc.stdout
    crds = [doc for doc in [*docs, *yaml.load_all(flux, Loader=_LOADER)] if isinstance(doc, dict) and doc.get("kind") == "CustomResourceDefinition"]
    for crd in crds:
        spec = crd["spec"]
        for version in spec.get("versions") or []:
            schema = (version.get("schema") or {}).get("openAPIV3Schema")
            if not schema:
                continue
            _forbid_unknown_fields(schema)
            path = out / spec["group"] / f"{spec['names']['kind'].lower()}_{version['name']}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(schema), encoding="utf-8")


def kubeconform(docs: list[dict], k3s: str) -> list[str]:
    """Each object against its schema, strictly. CRDs only give schemas; sealed Secrets are left out
    (their data is SOPS's)."""
    kube = kubernetes_version_from_k3s(k3s)
    if kube is None:
        return [f"k3s version {k3s} names no Kubernetes release"]
    with tempfile.TemporaryDirectory(prefix="jarvis-schemas-") as work:
        _crd_schemas(docs, Path(work))
        docs = [doc for doc in docs if doc.get("kind") != "CustomResourceDefinition" and not (doc.get("kind") == "Secret" and "sops" in doc)]
        proc = subprocess.run(
            [_tool("kubeconform"), "-strict", "-output", "json", "-kubernetes-version", kube,
             "-cache", str(_cache("kubeconform")),
             "-schema-location", work + _LAYOUT, "-schema-location", str(SCHEMAS) + _LAYOUT,
             "-schema-location", "default"],
            input=yaml.safe_dump_all(docs, sort_keys=False), capture_output=True, text=True, check=False,
        )  # fmt: skip
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return [proc.stderr.strip() or "kubeconform printed no report"]
    problems = [f"{item['kind']} {item['name']}: {item['msg']}" for item in report.get("resources") or []]
    return problems or ([proc.stderr.strip() or "kubeconform failed"] if proc.returncode else [])


def _load(path: Path) -> list[dict]:
    return [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if isinstance(doc, dict)]


def core_rules(docs: list[dict]) -> list[dict]:
    """Core's admission rules among docs, as the env's build made them. Offline there are no
    namespaces to select (a chart's objects carry none of their labels), so each holds every object."""
    names = {rule["metadata"]["name"] for rule in _load(_paths.core_root() / "core" / "platform" / "kyverno" / "rules" / "rules.yaml")}
    rules = [doc for doc in docs if doc.get("kind") == "ValidatingPolicy" and _key(doc)[2] in names]
    return [{**rule, "spec": {**rule["spec"], "matchConstraints": {
        k: v for k, v in rule["spec"]["matchConstraints"].items() if k != "namespaceSelector"}}} for rule in rules]  # fmt: skip


def git_rules() -> list[dict]:
    return _load(GIT_RULES)


def policies(docs: list[dict], rules: list[dict], inputs: dict[str, list[dict]] | None = None) -> list[str]:
    """Each object against rules (policies and their bindings), with the Kyverno CLI. inputs: what
    else an admission request carries, as documents by the CLI flag that reads them
    (--parameter-resource, --values-file, --userinfo, --crd-paths)."""
    # The CLI's time grows with every object it reads, so it reads only objects in the groups the
    # rules match; the CLI itself matches kinds within them.
    groups = {group for rule in rules if "matchConstraints" in rule["spec"]
              for match in rule["spec"]["matchConstraints"]["resourceRules"] for group in match["apiGroups"]}
    docs = [doc for doc in docs if "*" in groups or str(doc.get("apiVersion", "")).rpartition("/")[0] in groups]
    with tempfile.TemporaryDirectory(prefix="jarvis-policies-") as work:
        rule_file, objects = Path(work) / "rules.yaml", Path(work) / "objects.yaml"
        rule_file.write_text(yaml.safe_dump_all(rules, sort_keys=False), encoding="utf-8")
        objects.write_text(yaml.safe_dump_all(docs, sort_keys=False), encoding="utf-8")
        flags: list[str] = []
        for flag, given in (inputs or {}).items():
            path = Path(work) / f"{flag.strip('-')}.yaml"
            path.write_text(yaml.safe_dump_all(given, sort_keys=False), encoding="utf-8")
            flags += [flag, str(path)]
        proc = subprocess.run(
            [_tool("kyverno"), "apply", str(rule_file), "--resource", str(objects), *flags,
             "--policy-report", "--output-format", "json", "--remove-color"],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
    start = proc.stdout.find("{")
    try:
        report = json.loads(proc.stdout[start:]) if start >= 0 else {}
    except json.JSONDecodeError:
        report = {}
    if "results" not in report:
        return [(proc.stderr or proc.stdout).strip() or "kyverno printed no report"]
    found = []
    for result in report["results"]:
        if result.get("result") in ("fail", "error"):
            for res in result.get("resources") or [{}]:
                where = "/".join(part for part in (res.get("namespace"), res.get("kind"), res.get("name")) if part)
                found.append(f"{result.get('policy')}: {where}: {result.get('message')}")
    return sorted(found)


def _each_env(instance: Path, check) -> list[str]:
    problems: list[str] = []
    for env_dir in env_dirs(instance):
        try:
            docs, build_problems, k3s = env_objects(instance, env_dir.name)
            found = [*build_problems, *check(docs, k3s)]
        except (OSError, RuntimeError, yaml.YAMLError) as exc:
            found = [str(exc)]
        problems += [f"envs/{env_dir.name}: {line}" for line in found]
    return problems


def scan_kubeconform(instance: Path) -> list[str]:
    return _each_env(instance, kubeconform)


def scan_policies(instance: Path) -> list[str]:
    return _each_env(instance, lambda docs, _k3s: policies(docs, [*core_rules(docs), *git_rules()]))
