"""The kubeconform and policies checks (jarvis validate) on objects as Flux and Helm render them."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import sample
import yaml
from ansible_role_proof import fake_tool

from jarvis.checks import rendered
from jarvis.checks.rendered import _chart, _key, core_rules, git_rules, kubeconform, policies
from support import REPO_ROOT, ExampleCopy, flux_built, render_switches, sample_root, set_switches

PINNED = "registry.example/app:1.0@sha256:" + "a" * 64
PROBE = {"httpGet": {"path": "/", "port": 80}}
SIZED = {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"memory": "32Mi"}}
RULES = [*yaml.safe_load_all((REPO_ROOT / "core/platform/kyverno/rules/rules.yaml").read_text(encoding="utf-8")), *git_rules()]
KEPT = {"kustomize.toolkit.fluxcd.io/prune": "disabled"}
CRD, RELEASE = "apiextensions.k8s.io/v1", "helm.toolkit.fluxcd.io/v2"
KUSTOMIZATION, RBAC = "kustomize.toolkit.fluxcd.io/v1", "rbac.authorization.k8s.io/v1"


def _applied(kind: str, name: str, *, api: str = "v1", namespace: str | None = None, flux: bool = True, by: str = "platform-configs",
             by_namespace: str = "flux-system", annotations: dict | None = None, spec: dict | None = None) -> dict:
    """An object as Flux's build gives it (the labels of the Kustomization by_namespace/by), or as a chart renders it
    (flux=False)."""
    labels = {"kustomize.toolkit.fluxcd.io/name": by, "kustomize.toolkit.fluxcd.io/namespace": by_namespace}
    meta = {"name": name, **({"namespace": namespace} if namespace else {}),
            **({"labels": labels} if flux else {}), **({"annotations": annotations} if annotations else {})}
    return {"apiVersion": api, "kind": kind, "metadata": meta, **({"spec": spec} if spec else {})}


def _flux(kind: str, name: str, account: str | None = None, *, by: str = "flux-system", namespace: str = "flux-system",
          **spec: object) -> dict:
    """A Kustomization (on the root source) or HelmRelease that the Kustomization by applies, running as account."""
    body = {"path": "./envs/env-00/flux", "sourceRef": {"kind": "GitRepository", "name": "flux-system"}} if kind == "Kustomization" else {}
    body |= {**({"serviceAccountName": account} if account else {}), **spec}
    labels = {"kustomize.toolkit.fluxcd.io/name": by, "kustomize.toolkit.fluxcd.io/namespace": "flux-system"}
    meta = {"name": name, "namespace": namespace, "labels": labels, **({"annotations": KEPT} if kind == "HelmRelease" else {})}
    return {"apiVersion": KUSTOMIZATION if kind == "Kustomization" else RELEASE, "kind": kind, "metadata": meta, "spec": body}


def _binding(name: str, subject: dict, role: str = "view", namespace: str | None = None) -> dict:
    """A RoleBinding in namespace (none: a ClusterRoleBinding) of ClusterRole role to subject."""
    return {"apiVersion": RBAC, "kind": "RoleBinding" if namespace else "ClusterRoleBinding",
            "metadata": {"name": name, **({"namespace": namespace} if namespace else {})},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role}, "subjects": [subject]}


def _deployment(name: str, namespace: str = "demo", init: dict | None = None, **container: object) -> dict:
    """A sound Deployment of one container, web, with container's fields changed (None drops one), and init as
    its init container."""
    spec = {"name": "web", "image": PINNED, "resources": SIZED, "livenessProbe": PROBE, "readinessProbe": PROBE, **container}
    pod = {"containers": [{key: value for key, value in spec.items() if value is not None}], **({"initContainers": [init]} if init else {})}
    return {
        "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": namespace},
        "spec": {"selector": {"matchLabels": {"app": name}}, "template": {"metadata": {"labels": {"app": name}}, "spec": pod}},
    }  # fmt: skip


UNSIZED = "needs cpu and memory requests and a memory limit: web"
UNPROBED = "needs a liveness and a readiness probe: web"
PRUNED = "Flux keeps this kind: it carries kustomize.toolkit.fluxcd.io/prune: disabled, so a bad commit or a moved path cannot delete it"
OPTED_OUT = "a PVC in Git does not opt out of backups (backup: none)"
THROTTLED = {**SIZED, "limits": {"cpu": "1", "memory": "32Mi"}}
UNSET = "spec.serviceAccountName is unset: under lockdown it runs as its namespace's default account"
PLATFORM_ONLY = ("only the Kustomizations the root applies, and what platform-controllers, platform-configs and features"
                 " apply, run as flux-platform")
OWN_NAMESPACE = "sourceRef, chartRef and dependsOn stay in the object's namespace"
OTHER = {"kind": "GitRepository", "name": "x", "namespace": "other"}
TENANT = {"kind": "ServiceAccount", "name": "app-web", "namespace": "flux-system"}
DB = _deployment("db")
# Each object breaks one field, so each line shows its rule caught that break on its own.
SEEDED = [
    (_deployment("tagged", image="registry.example/app:1.0"), "images-pinned: demo/Deployment/tagged: image not pinned by digest: web"),
    (_deployment("short-digest", image=PINNED[:-1]), "images-pinned: demo/Deployment/short-digest: image not pinned by digest: web"),
    (_deployment("init-tagged", init={"name": "init", "image": "registry.example/app:1.0", "resources": SIZED}),
     "images-pinned: demo/Deployment/init-tagged: image not pinned by digest: init"),
    (_deployment("no-cpu-request", resources={**SIZED, "requests": {"memory": "16Mi"}}), f"resources: demo/Deployment/no-cpu-request: {UNSIZED}"),
    (_deployment("no-memory-request", resources={**SIZED, "requests": {"cpu": "10m"}}), f"resources: demo/Deployment/no-memory-request: {UNSIZED}"),
    (_deployment("no-memory-limit", resources={"requests": SIZED["requests"]}), f"resources: demo/Deployment/no-memory-limit: {UNSIZED}"),
    (_deployment("init-unsized", init={"name": "init", "image": PINNED}),
     "resources: demo/Deployment/init-unsized: needs cpu and memory requests and a memory limit: init"),
    (_deployment("throttled", resources=THROTTLED), "resources: demo/Deployment/throttled: long-running container has a cpu limit: web"),
    (_deployment("no-liveness", livenessProbe=None), f"probes: demo/Deployment/no-liveness: {UNPROBED}"),
    (_deployment("no-readiness", readinessProbe=None), f"probes: demo/Deployment/no-readiness: {UNPROBED}"),
    (_applied("Service", "web", namespace="demo", spec={"type": "LoadBalancer", "ports": [{"port": 80}]}),
     "load-balancers: demo/Service/web: not a LoadBalancer Service: core publishes through Traefik's"),
    (_applied("ReplicationSource", "data", api="volsync.backube/v1alpha1", namespace="demo", spec={"sourcePVC": "data"}),
     "backups: demo/ReplicationSource/data: Git carries no ReplicationSource or ReplicationDestination; the pvc-backup policies make them"),
    (_applied("PersistentVolumeClaim", "opted-out", namespace="demo", annotations={**KEPT, "backup": "none"}),
     f"backups: demo/PersistentVolumeClaim/opted-out: {OPTED_OUT}"),
    ({**DB, "kind": "StatefulSet", "spec": {**DB["spec"], "volumeClaimTemplates": [{"metadata": {"name": "data", "annotations": {"backup": "none"}}}]}},
     f"backups: demo/StatefulSet/db: {OPTED_OUT}"),
    (_applied("PersistentVolumeClaim", "data", namespace="demo"), f"flux-prune: demo/PersistentVolumeClaim/data: {PRUNED}"),
    # The twins of the exceptions below: a Flux object of each kind, a core release, another namespace.
    (_applied("CustomResourceDefinition", "gadgets.example.io", api=CRD), f"flux-prune: CustomResourceDefinition/gadgets.example.io: {PRUNED}"),
    (_applied("CustomResourceDefinition", "gizmos.example.io", api=CRD, by="features"),
     f"flux-prune: CustomResourceDefinition/gizmos.example.io: {PRUNED}"),
    (_applied("Namespace", "tenant-features", by="features", by_namespace="app-web"), f"flux-prune: Namespace/tenant-features: {PRUNED}"),
    (_applied("HelmRelease", "kyverno", api=RELEASE, namespace="flux-system", spec={"serviceAccountName": "flux-platform"}),
     f"flux-prune: flux-system/HelmRelease/kyverno: {PRUNED}"),
    (_applied("Namespace", "platform-demo"), f"flux-prune: Namespace/platform-demo: {PRUNED}"),
    (_applied("FluxInstance", "flux", api="fluxcd.controlplane.io/v1", namespace="flux-system", annotations=KEPT,
              spec={"cluster": {"multitenant": False}}),
     "flux-identity: flux-system/FluxInstance/flux: spec.cluster.multitenant is not true: Flux's multi-tenancy lockdown is off"),
    (_flux("Kustomization", "no-account"), f"flux-identity: flux-system/Kustomization/no-account: {UNSET}"),
    (_flux("HelmRelease", "no-account"), f"flux-identity: flux-system/HelmRelease/no-account: {UNSET}"),
    (_flux("Kustomization", "flux-system", "app-web"),
     "flux-identity: flux-system/Kustomization/flux-system: the root Kustomization runs as kustomize-controller"),
    (_flux("Kustomization", "as-a-controller", "helm-controller"),
     "flux-identity: flux-system/Kustomization/as-a-controller: only the root Kustomization runs as a Flux controller's account"),
    (_flux("Kustomization", "tenant", "flux-platform", by="app-web"), f"flux-identity: flux-system/Kustomization/tenant: {PLATFORM_ONLY}"),
    (_flux("HelmRelease", "on-a-tenant-path", "flux-platform", by="app-web-wiring"),
     f"flux-identity: flux-system/HelmRelease/on-a-tenant-path: {PLATFORM_ONLY}"),
    (_flux("HelmRelease", "from-the-root", "flux-platform", by="flux-system"), f"flux-identity: flux-system/HelmRelease/from-the-root: {PLATFORM_ONLY}"),
    (_flux("Kustomization", "decrypts", "app-web", namespace="app-web", decryption={"provider": "sops"}),
     "flux-identity: app-web/Kustomization/decrypts: sets spec.decryption outside flux-system; only flux-system decrypts with the env key"),
    (_flux("Kustomization", "source-elsewhere", "app-web", sourceRef=OTHER), f"flux-identity: flux-system/Kustomization/source-elsewhere: {OWN_NAMESPACE}"),
    (_flux("Kustomization", "depends-elsewhere", "app-web", dependsOn=[{"name": "x", "namespace": "other"}]),
     f"flux-identity: flux-system/Kustomization/depends-elsewhere: {OWN_NAMESPACE}"),
    (_flux("HelmRelease", "chart-ref-elsewhere", "app-web", chartRef={**OTHER, "kind": "OCIRepository"}),
     f"flux-identity: flux-system/HelmRelease/chart-ref-elsewhere: {OWN_NAMESPACE}"),
    (_flux("HelmRelease", "chart-elsewhere", "app-web", chart={"spec": {"chart": "x", "sourceRef": {**OTHER, "kind": "HelmRepository"}}}),
     f"flux-identity: flux-system/HelmRelease/chart-elsewhere: {OWN_NAMESPACE}"),
    (_binding("tenant-cluster-wide", TENANT), "flux-identity: ClusterRoleBinding/tenant-cluster-wide: binds a tenant account cluster-wide"),
    (_binding("tenant-user", {"kind": "User", "name": "system:serviceaccount:flux-system:app-web"}),
     "flux-identity: ClusterRoleBinding/tenant-user: binds a tenant account cluster-wide"),
    (_binding("flux-system-group", {"kind": "Group", "name": "system:serviceaccounts:flux-system"}),
     "flux-identity: ClusterRoleBinding/flux-system-group: binds a tenant account cluster-wide"),
    (_binding("everyone", {"kind": "Group", "name": "system:authenticated"}),
     "flux-identity: ClusterRoleBinding/everyone: binds a tenant account cluster-wide"),
    (_binding("tenant-in-flux-system", TENANT, "app", "flux-system"),
     "flux-identity: flux-system/RoleBinding/tenant-in-flux-system: binds a tenant account in flux-system, where the Flux objects live"),
    *((_binding(f"tenant-{role}", TENANT, role, "app-web"), f"flux-identity: app-web/RoleBinding/tenant-{role}: binds a tenant account to {role}")
      for role in ("cluster-admin", "admin", "edit")),
]  # fmt: skip
SOUND = [
    _deployment("web"),
    _applied("Service", "internal", namespace="demo", spec={"ports": [{"port": 80}]}),  # no type: a ClusterIP
    # A Job needs no probes; a Job and an init container may keep a CPU limit.
    _applied("Job", "run", api="batch/v1", namespace="demo", spec={"template": {"spec": {"restartPolicy": "Never",
             "containers": [{"name": "run", "image": PINNED, "resources": THROTTLED}]}}}),
    _deployment("init-throttled", init={"name": "init", "image": PINNED, "resources": THROTTLED}),
    _deployment("cert-manager-cainjector", "platform-cert-manager", livenessProbe=None, readinessProbe=None),
    # Flux keeps its protected kinds, but not a chart's objects, a tenant's release, the canary's namespace or a
    # feature's objects but its CRDs.
    _applied("PersistentVolumeClaim", "kept", namespace="demo", annotations=KEPT),
    _applied("Namespace", "platform-app-dns", by="features"),
    _applied("CustomResourceDefinition", "doodads.example.io", api=CRD, by="features", annotations=KEPT),
    _applied("CustomResourceDefinition", "widgets.example.io", api=CRD, flux=False),
    _applied("HelmRelease", "app-web", api=RELEASE, namespace="flux-system", spec={"serviceAccountName": "app-web"}),
    _applied("Namespace", "platform-testapp"),
    # What the root applies (the stages, an app's wiring) and what the stages apply run as flux-platform; flux-system
    # decrypts; a tenant's health check may name another namespace, as Flux allows. (The root, as kustomize-controller,
    # is every env's own: jarvis init's passes every check in test_init.)
    _flux("Kustomization", "platform-configs", "flux-platform", decryption={"provider": "sops"}),
    _flux("Kustomization", "app-web-wiring", "flux-platform", path="./envs/env-00/flux/apps/web"),
    _flux("HelmRelease", "cert-manager", "flux-platform", by="platform-configs"),
    _flux("HelmRelease", "k8s-gateway", "flux-platform", by="features"),
    _flux("Kustomization", "app-web", "app-web", healthChecks=[{"kind": "Service", "name": "x", "namespace": "other"}]),
    # A tenant's narrow Role in its own namespace; the platform's and the Flux Operator's cluster-admin.
    _binding("tenant", TENANT, "app", "app-web"),
    _binding("flux-platform", {**TENANT, "name": "flux-platform"}, "cluster-admin"),
    _binding("flux-operator", {**TENANT, "name": "flux-operator"}, "cluster-admin"),
    _binding("flux-platform-user", {"kind": "User", "name": "system:serviceaccount:flux-system:flux-platform"}, "cluster-admin"),
]  # fmt: skip


def test_each_rule_fails_its_seeded_object_and_passes_a_sound_one() -> None:
    """Rule: each seeded object fails its one rule with that rule's message; a sound workload and each
    rule's exceptions pass."""
    assert policies([*(doc for doc, _ in SEEDED), *SOUND], RULES) == sorted(line for _, line in SEEDED)


def test_each_feature_brings_its_own_exception(example_copy: ExampleCopy, tmp_path: Path) -> None:
    """Rule: App DNS's LoadBalancer and app hosting's LAN ports pass core's rules as an env that lists both builds them,
    each feature's exception beside the other's, and App DNS's fails once that env switches App DNS off; any other
    LoadBalancer fails."""
    balancer = {"type": "LoadBalancer", "ports": [{"port": 53}]}
    services = [_applied("Service", name, namespace=namespace, flux=False, spec=balancer)
                for namespace, name in (("platform-app-dns", "k8s-gateway"), ("app-web", "lan-http"), ("app-web", "web"), ("platform-web", "lan-http"))]
    off = ExampleCopy(shutil.copytree(example_copy.root, tmp_path / "repo", symlinks=True), example_copy.name)
    set_switches(off.env_dir, features=[feature for feature in sample.ALL_FEATURES if feature != "app-dns"])
    render_switches(off.env_dir, off.root)
    found = [policies(services, [*core_rules(flux_built(copy.root, copy.name)), *git_rules()]) for copy in (example_copy, off)]
    refused = "not a LoadBalancer Service: core publishes through Traefik's"
    assert found == [[f"load-balancers: app-web/Service/web: {refused}", f"load-balancers: platform-web/Service/lan-http: {refused}"],
                     [f"load-balancers: app-web/Service/web: {refused}", f"load-balancers: platform-app-dns/Service/k8s-gateway: {refused}",
                      f"load-balancers: platform-web/Service/lan-http: {refused}"]]  # fmt: skip


def test_kubeconform_reads_a_kind_from_the_crd_beside_it() -> None:
    """Rule: a custom object is checked against the CRD in the same objects, strictly: an unknown field fails."""
    crd = {
        "apiVersion": CRD, "kind": "CustomResourceDefinition", "metadata": {"name": "widgets.example.io"},
        "spec": {"group": "example.io", "scope": "Namespaced",
                 "names": {"kind": "Widget", "plural": "widgets", "singular": "widget"},
                 "versions": [{"name": "v1", "served": True, "storage": True, "schema": {"openAPIV3Schema": {
                     "type": "object", "properties": {
                         "apiVersion": {"type": "string"}, "kind": {"type": "string"}, "metadata": {"type": "object"},
                         "spec": {"type": "object", "properties": {"size": {"type": "integer"}}}}}}}]},
    }  # fmt: skip
    widget = {"apiVersion": "example.io/v1", "kind": "Widget", "metadata": {"name": "w", "namespace": "demo"},
              "spec": {"size": 1}}  # fmt: skip
    assert kubeconform([crd, widget], "v1.36.5+k3s1") == []
    widget["spec"]["colour"] = "red"
    (problem,) = kubeconform([crd, widget], "v1.36.5+k3s1")
    # kubeconform names the schema file it read, in a temporary folder, between these two.
    assert problem.startswith("Widget w: ") and problem.endswith(" - at '/spec': additional properties 'colour' not allowed"), problem


@pytest.mark.parametrize(
    ("kind", "schema"),
    [
        pytest.param({"apiVersion": "gateway.networking.k8s.io/v1", "kind": "Gateway",
                      "spec": {"gatewayClassName": "traefik", "listeners": [{"name": "web", "port": 80, "protocol": "HTTP"}]}},
                     "gateway.networking.k8s.io/gateway_v1.json", id="Gateway"),
        pytest.param({"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
                      "spec": {"hostnames": ["demo.example"]}}, "gateway.networking.k8s.io/httproute_v1.json", id="HTTPRoute"),
        pytest.param({"apiVersion": "helm.cattle.io/v1", "kind": "HelmChartConfig",
                      "spec": {"valuesContent": "{}"}}, "helm.cattle.io/helmchartconfig_v1.json", id="HelmChartConfig"),
    ],
)  # fmt: skip
def test_kubeconform_reads_the_kinds_k3s_ships_from_core_offline(kind: dict, schema: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: a kind k3s ships with no CRD in the env is checked against core's own copy of its
    schema, strictly, with no network: an unknown field fails, naming core's file."""
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    sound = {**kind, "metadata": {"name": "demo", "namespace": "demo"}}
    assert kubeconform([sound], "v1.36.5+k3s1") == []
    (problem,) = kubeconform([{**sound, "spec": {**kind["spec"], "colour": "red"}}], "v1.36.5+k3s1")
    assert problem == (f"{kind['kind']} demo: problem validating schema. Check JSON formatting: jsonschema validation failed with"
                       f" 'file://{REPO_ROOT}/jarvis/checks/schemas/{schema}#' - at '/spec': additional properties 'colour' not allowed")


@pytest.mark.parametrize(
    ("ref", "pulled"),
    [
        pytest.param({"tag": "1.0.0", "digest": "sha256:" + "b" * 64},
                     (["oci://registry.example/charts/demo@sha256:" + "b" * 64], None), id="by-digest"),
        pytest.param({"tag": "1.0.0"},
                     ([], "chartRef OCIRepository/demo is not an OCIRepository with spec.ref.digest in the build"), id="tag-only"),
    ],
)  # fmt: skip
def test_an_oci_chart_is_rendered_from_the_digest_flux_pulls(ref: dict, pulled: tuple) -> None:
    """Rule: a HelmRelease's OCI chart is pulled by the digest its source pins, as Flux pulls it, so
    a tag pushed again is not read; a source with no digest is refused."""
    source = {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "OCIRepository",
              "metadata": {"name": "demo", "namespace": "flux-system"},
              "spec": {"url": "oci://registry.example/charts/demo", "ref": ref}}  # fmt: skip
    release = {"apiVersion": RELEASE, "kind": "HelmRelease", "metadata": {"name": "demo", "namespace": "flux-system"},
               "spec": {"chartRef": {"kind": "OCIRepository", "name": "demo"}}}  # fmt: skip
    assert _chart(release, {_key(source): source}) == pulled


# helm pull: a stand-in chart for every release (FAKE_PULL=copy) or a failure (fail); anything else is the real helm.
_HELM = """#!/bin/sh
if [ "$1" = pull ]; then
  [ "$FAKE_PULL" = fail ] && { echo "Error: registry unreachable" >&2; exit 1; }
  for arg; do [ "$prev" = --destination ] && cp "$STAND_IN" "$arg"; prev=$arg; done
  exit 0
fi
exec "$REAL_HELM" "$@"
"""


@pytest.fixture
def chart_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An empty jarvis cache, every chart host out of reach, and the run's chart reads forgotten before and after."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    rendered._pulled.cache_clear()
    rendered.helm_template.cache_clear()
    yield tmp_path / "cache" / "jarvis" / "charts"
    rendered._pulled.cache_clear()
    rendered.helm_template.cache_clear()


def _pull_as(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """helm pull, from here on, does what mode says (_HELM)."""
    chart = tmp_path / "stand-in"
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: stand-in\nversion: 0.0.1\n", encoding="utf-8")
    (chart / "templates" / "cached.yaml").write_text(
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {{ .Release.Name }}-cached\n  namespace: {{ .Release.Namespace }}\n",
        encoding="utf-8")
    real = shutil.which("helm")
    subprocess.run([real, "package", str(chart), "--destination", str(tmp_path)], check=True, capture_output=True)
    fake_tool(tmp_path / "bin", "helm", _HELM)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("REAL_HELM", str(real))
    monkeypatch.setenv("STAND_IN", str(tmp_path / "stand-in-0.0.1.tgz"))
    monkeypatch.setenv("FAKE_PULL", mode)


_RELEASES = {"flux-operator": "flux-system", "volsync": "volsync", "kyverno": "kyverno", "cert-manager": "platform-cert-manager"}


def test_validate_renders_each_chart_from_the_cache_with_its_host_out_of_reach(
    chart_cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule: once a run has pulled the env's charts, validate renders each from the cache with every chart host out of
    reach, and pulls none again."""
    path = os.environ["PATH"]
    _pull_as(tmp_path, monkeypatch, "copy")
    assert rendered.env_objects(sample_root(), "env-00")[1] == []
    monkeypatch.setenv("PATH", path)
    rendered._pulled.cache_clear()
    rendered.helm_template.cache_clear()
    docs, problems, _k3s = rendered.env_objects(sample_root(), "env-00")
    assert problems == []
    assert {(doc["metadata"]["namespace"], doc["metadata"]["name"]) for doc in docs if doc["metadata"]["name"].endswith("-cached")} == {
        (namespace, f"{name}-cached") for name, namespace in _RELEASES.items()}


def test_validate_fails_each_chart_it_cannot_pull(chart_cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: a chart the cache lacks and its host can't serve fails validate, naming its release, rather than going
    unchecked; the failed pull leaves nothing a later run would read as cached."""
    _pull_as(tmp_path, monkeypatch, "fail")
    docs, problems, _k3s = rendered.env_objects(sample_root(), "env-00")
    assert sorted(problems) == sorted(f"HelmRelease flux-system/{name}: Error: registry unreachable" for name in _RELEASES)
    assert [doc for doc in docs if doc["metadata"]["name"].endswith("-cached")] == []
    assert list(chart_cache.iterdir()) == []
