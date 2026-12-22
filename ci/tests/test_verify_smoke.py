"""jarvis verify --smoke: each probe makes its objects, checks them and removes them. No cluster."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jarvis.features import app_dns
from jarvis.features.app_hosting import verify as app_verify
from jarvis.verify import run, smoke
from jarvis.verify.common import CheckError, CheckWarning, Context
from support import completed

EDGES = ["192.0.2.10", "192.0.2.11"]
TOKEN = "abc123"
IMAGE = "x@sha256:" + "a" * 64
TENANT = "system:serviceaccount:flux-system:app-hello-web"
TENANT_REFUSAL = "ValidatingAdmissionPolicy 'app-tenant' with binding 'app-tenant' denied request"


# app-file's answer in an app namespace whose App is gone.
NO_PARAMS = ("ValidatingAdmissionPolicy 'app-file' with binding 'app-file' denied request: failed to configure binding: no params"
             " found for policy binding with `Deny` parameterNotFoundAction")
# app-file's answer to a pod asking for nvidia.com/gpu.
GPU_REFUSAL = ("pods \"smoke\" is forbidden: ValidatingAdmissionPolicy 'app-file' with binding 'app-file' denied request: an app's"
               " container asks for a GPU only as nvidia.com/gpu: 1 in an app whose file asks for gpu, which core turns into its"
               " claim; none is left after, and no container asks for a device class's own resource")


class Cluster:
    """Just enough API server for the probes: kubectl argv in, CompletedProcess out; records each call and each change."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.changes: list = []
        self.namespace: dict | None = None
        self.ready_after = 1
        self.reads = 0
        self.plain_rc, self.bad_rc = 0, 1
        self.bad_stderr = 'admission webhook denied: grant: anything beyond Pod Security restricted needs the env\'s "x: privileged"'
        self.gpu_rc, self.gpu_stderr = 1, GPU_REFUSAL
        self.dry_runs: list[dict] = []
        # Each dry run's refusal in turn, "" admitting; None alternates plain and risky as above.
        self.refusals: list[str] | None = None
        self.route_accepted = {"type": "Accepted", "status": "True", "reason": "Accepted"}
        # More fields of the running pod's container, and of its spec.
        self.container: dict = {}
        self.spec: dict = {}
        # The tenant's Service dry runs, (user, namespace, type), and each type's answer.
        self.tenant_runs: list[tuple[str, str, str]] = []
        self.tenant_rc = {"ClusterIP": 0, "LoadBalancer": 1}
        self.tenant_stderr = TENANT_REFUSAL
        # The default-deny probe pod's log.
        self.deny_log = "first closed\nlast closed\n"

    def __call__(self, args, input=None):  # noqa: A002 - kubectl's own keyword
        args = list(args)
        self.calls.append(args)
        if args[:3] == ["get", "namespace", smoke.NAMESPACE]:
            if self.namespace is None:
                return completed(args, returncode=1, stderr='Error from server (NotFound): namespaces "platform-smoke" not found')
            return completed(args, self.namespace)
        if args[:2] == ["delete", "namespace"]:
            self.changes.append(args)
            self.namespace = None
            return completed(args)
        if args[:2] == ["apply", "-f"]:
            body = json.loads(input)
            self.changes.append(body)
            if body["kind"] == "Namespace":
                self.namespace = body
            return completed(args)
        if args[:2] == ["get", "certificate"]:
            self.reads += 1
            status = "True" if self.reads >= self.ready_after else "False"
            return completed(args, {"status": {"conditions": [{"type": "Ready", "status": status}]}})
        if args[:2] == ["get", "httproute"]:
            parent = {"parentRef": {"name": "jarvis", "namespace": "platform-gateway", "sectionName": "core"}}
            return completed(args, {"status": {"parents": [{**parent, "conditions": [self.route_accepted]}]}})
        if args[:3] == ["get", "service", "kube-dns"]:
            return completed(args, {"spec": {"clusterIP": "10.43.0.10", "ports": [{"name": "dns", "port": 53}, {"name": "metrics", "port": 9153}]}})
        if args[:2] == ["get", "pod"]:
            return completed(args, {"status": {"phase": "Succeeded"}})
        if args[:1] == ["logs"]:
            return completed(args, self.deny_log)
        if args[:3] == ["get", "service", "-n"]:
            return completed(args, {"status": {"loadBalancer": {"ingress": [{"ip": address} for address in EDGES]}}})
        if args[:2] == ["get", "services"]:
            service = {"spec": {"type": "LoadBalancer"}, "status": {"loadBalancer": {"ingress": [{"ip": address} for address in EDGES]}}}
            return completed(args, {"items": [service]})
        if args[:2] == ["get", "pods"]:
            pod = {
                "metadata": {
                    "name": "hello-web-abc",
                    "namespace": args[3],
                    "labels": {"app": "hello-web", "pod-template-hash": "abc"},
                    "ownerReferences": [{"kind": "ReplicaSet", "name": "hello-web-abc"}],
                },
                "spec": {"nodeName": "node1", "containers": [{"name": "web", "image": IMAGE, **self.container}], **self.spec},
                "status": {"phase": "Running"},
            }
            return completed(args, {"items": [pod]})
        if args[:2] == ["create", "--dry-run=server"] and (user := next((a for a in args if a.startswith("--as=")), None)):
            body = json.loads(input)
            self.tenant_runs.append((user.removeprefix("--as="), body["metadata"]["namespace"], body["spec"]["type"]))
            rc = self.tenant_rc[body["spec"]["type"]]
            return completed(args, "" if rc else "service/x", returncode=rc, stderr=self.tenant_stderr if rc else "")
        if args[:2] == ["create", "--dry-run=server"]:
            body = json.loads(input)
            self.dry_runs.append(body)
            if "nvidia.com/gpu" in json.dumps(body):
                return completed(args, "" if self.gpu_rc else "pod/x", returncode=self.gpu_rc, stderr=self.gpu_stderr if self.gpu_rc else "")
            if self.refusals is not None:
                err = self.refusals.pop(0) if self.refusals else ""
                return completed(args, "" if err else "pod/x", returncode=1 if err else 0, stderr=err)
            risky = len(self.dry_runs) % 2 == 0
            rc, err = (self.bad_rc, self.bad_stderr) if risky else (self.plain_rc, "" if not self.plain_rc else "denied: other")
            return completed(args, "pod/x" if not rc else "", returncode=rc, stderr=err if rc else "")
        raise AssertionError(f"unexpected kubectl {args}")


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Polls without waiting, the clock moving one poll per sleep, and names each probe's objects with one token."""
    now = [0.0]
    monkeypatch.setattr(smoke, "_sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(smoke, "_clock", lambda: now[0])
    monkeypatch.setattr(smoke.secrets, "token_hex", lambda nbytes: TOKEN)


def _ctx(tmp_path: Path, cluster: Cluster, apps_text: str | None = None) -> Context:
    values = tmp_path / "envs" / "env-test" / "values"
    values.mkdir(parents=True)
    if apps_text is not None:
        (values / "apps.yaml").write_text(apps_text, encoding="utf-8")
        (values / "switches.yaml").write_text("features: [app-hosting]\n", encoding="utf-8")
    return Context(tmp_path, "env-test", cluster, {"dns_suffix": "test.example"}, datetime(2026, 11, 9, tzinfo=UTC), {})


def _copy(namespace: str, **container: object) -> dict:
    """The probes' copy of the fake's running pod: no node, owner or pod-template-hash; container's fields over its own."""
    metadata = {"name": f"smoke-{TOKEN}", "namespace": namespace, "labels": {"app": "hello-web"}, "annotations": {}}
    return {"apiVersion": "v1", "kind": "Pod", "metadata": metadata,
            "spec": {"containers": [{"name": "web", "image": IMAGE, **container}]}}


APPS = "apps:\n  hello-web:\n    version: v0.1.0\n"
_DELETE = ["delete", "namespace", smoke.NAMESPACE, "--ignore-not-found", "--wait=false"]
_SCRATCH = {"apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": smoke.NAMESPACE, "labels": {smoke.OWNER_LABEL: smoke.OWNER, "jarvis.io/layer": "platform"}}}


@pytest.mark.parametrize(
    ("existing", "changes"),
    [
        pytest.param(None, [_SCRATCH, _DELETE], id="none-there"),
        # Left by an interrupted run.
        pytest.param({"metadata": {"name": smoke.NAMESPACE, "labels": {smoke.OWNER_LABEL: smoke.OWNER}}},
                     [_DELETE, _SCRATCH, _DELETE], id="leftover"),
    ],
)
def test_the_scratch_namespace_is_made_and_removed(tmp_path: Path, existing: dict | None, changes: list) -> None:
    """platform-smoke isn't labelled verify's and core's layer, outlives the run, or a leftover of verify's survives."""
    cluster = Cluster()
    cluster.namespace = existing
    ctx = _ctx(tmp_path, cluster)
    smoke.open_scratch(ctx)
    smoke.close_scratch(ctx)
    assert (cluster.changes, cluster.namespace) == (changes, None)


def test_a_namespace_that_is_not_verifys_is_left_alone(tmp_path: Path) -> None:
    """smoke deletes platform-smoke only when it carries verify's owner label."""
    cluster = Cluster()
    cluster.namespace = {"metadata": {"name": smoke.NAMESPACE, "labels": {}}}
    ctx = _ctx(tmp_path, cluster)
    with pytest.raises(CheckError) as raised:
        smoke.open_scratch(ctx)
    smoke.close_scratch(ctx)
    assert str(raised.value) == ("namespace platform-smoke exists and is not jarvis verify's (label jarvis.io/owner); "
                                 "nothing was changed")
    assert (cluster.changes, cluster.namespace) == ([], {"metadata": {"name": smoke.NAMESPACE, "labels": {}}})


def test_the_certificate_probe_waits_for_ready_and_gives_up(tmp_path: Path) -> None:
    """The probe's Certificate, from ClusterIssuer internal-ca, must become Ready within the wait."""
    cluster = Cluster()
    cluster.ready_after = 3
    smoke.probe_certificate(_ctx(tmp_path, cluster))
    certificate = {"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
                   "metadata": {"name": "smoke", "namespace": smoke.NAMESPACE},
                   "spec": {"secretName": "smoke-tls", "dnsNames": [f"smoke-{TOKEN}.test.example"],
                            "issuerRef": {"name": "internal-ca", "kind": "ClusterIssuer"}}}
    assert (cluster.changes, cluster.reads) == ([certificate], 3)
    cluster.reads, cluster.ready_after = 0, 10**6
    with pytest.raises(CheckError) as raised:
        smoke.probe_certificate(_ctx(tmp_path / "again", cluster))
    assert str(raised.value) == "Certificate platform-smoke/smoke from internal-ca was not Ready within 180 s"


HOST = f"smoke-{TOKEN}.test.example"


def test_the_app_dns_probe_wants_traefiks_address_for_the_new_name(tmp_path: Path, monkeypatch) -> None:
    """The App DNS probe passes before every edge address answers the new route's name with Traefik's, or stops asking."""
    asked: list[tuple[str, str]] = []
    answers = [None, EDGES, [], EDGES[:1]]
    monkeypatch.setattr(app_dns, "resolve", lambda server, name: asked.append((server, name)) or answers.pop(0))
    cluster = Cluster()
    app_dns.probe_app_dns(_ctx(tmp_path, cluster))
    metadata = {"name": "smoke", "namespace": smoke.NAMESPACE}
    service = {"apiVersion": "v1", "kind": "Service", "metadata": metadata, "spec": {"ports": [{"name": "http", "port": 80}]}}
    route = {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute", "metadata": metadata,
             "spec": {"parentRefs": [{"name": "jarvis", "namespace": "platform-gateway", "sectionName": "core"}],
                      "hostnames": [HOST], "rules": [{"backendRefs": [{"name": "smoke", "port": 80}]}]}}
    assert (cluster.changes, asked) == ([service, route], [(server, HOST) for server in EDGES for _ in range(2)])
    monkeypatch.setattr(app_dns, "resolve", lambda server, name: EDGES if server == EDGES[0] else ["192.0.2.1"])
    with pytest.raises(CheckError) as raised:
        app_dns.probe_app_dns(_ctx(tmp_path / "again", cluster))
    assert str(raised.value) == f"App DNS at {EDGES[1]} did not answer {HOST} with Traefik's {', '.join(EDGES)} within 180 s"


def test_the_app_dns_probe_refuses_a_route_the_core_door_does_not_accept(tmp_path: Path, monkeypatch) -> None:
    """The App DNS probe asks for a route's name before the core door reads the route Accepted (App DNS answers either way)."""
    asked: list[str] = []
    monkeypatch.setattr(app_dns, "resolve", lambda server, name: asked.append(name) or EDGES)
    cluster = Cluster()
    cluster.route_accepted = {"type": "Accepted", "status": "False", "reason": "NotAllowedByListeners"}
    with pytest.raises(CheckError) as raised:
        app_dns.probe_app_dns(_ctx(tmp_path, cluster))
    assert (str(raised.value), asked) == ("HTTPRoute platform-smoke/smoke was not Accepted on platform-gateway/jarvis "
                                          "section core (last: Accepted=False (NotAllowedByListeners)) within 180 s", [])


@pytest.mark.parametrize(
    ("container", "risky"),
    [
        pytest.param({}, {"privileged": True, "allowPrivilegeEscalation": True}, id="no-security-context"),
        # privileged beside allowPrivilegeEscalation false is an invalid pod, refused before any policy runs.
        pytest.param({"securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True}},
                     {"allowPrivilegeEscalation": True, "readOnlyRootFilesystem": True, "privileged": True},
                     id="restricted-pod"),
    ],
)
def test_admission_admits_the_copy_and_refuses_the_risky_one(tmp_path: Path, container: dict, risky: dict) -> None:
    """A probe's copy differs from the pod's spec by more than its node, owner and one ungranted item, or the tenant's Service writes go untried."""
    cluster = Cluster()
    cluster.container = container
    app_verify.probe_admission(_ctx(tmp_path, cluster, APPS))
    assert cluster.dry_runs == [_copy("app-hello-web", **container), _copy("app-hello-web", securityContext=risky),
                                _copy("app-hello-web", **container, resources={"limits": {"nvidia.com/gpu": "1"}})]
    assert cluster.tenant_runs == [(TENANT, "app-hello-web", "ClusterIP"), (TENANT, "app-hello-web", "LoadBalancer")]


@pytest.mark.parametrize(
    ("probe", "change", "message"),
    [
        pytest.param(app_verify.probe_admission, {"bad_rc": 0},
                     "app-hello-web admitted a pod with privileged, which the env does not grant it", id="risky-admitted"),
        pytest.param(app_verify.probe_admission, {"bad_stderr": "denied: some other rule"},
                     "app-hello-web refused the privileged pod, but not for the grant: denied: some other rule",
                     id="refused-for-another-rule"),
        pytest.param(app_verify.probe_admission, {"plain_rc": 1},
                     "a copy of running pod app-hello-web/hello-web-abc was refused: denied: other", id="copy-refused"),
        # A gone App's answer, which is no API server still starting: one dry run, not a wait.
        pytest.param(app_verify.probe_admission, {"refusals": [NO_PARAMS]},
                     f"a copy of running pod app-hello-web/hello-web-abc was refused: {NO_PARAMS}", id="copy-refused-for-no-app"),
        pytest.param(app_verify.probe_admission, {"gpu_rc": 0},
                     "app-hello-web admitted a pod asking for nvidia.com/gpu outside core's claim", id="gpu-admitted"),
        pytest.param(app_verify.probe_admission, {"gpu_stderr": "denied: some other rule"},
                     "app-hello-web refused the nvidia.com/gpu pod, but not app-file: denied: some other rule", id="gpu-refused-for-another-rule"),
        pytest.param(app_verify.probe_admission, {"tenant_rc": {"ClusterIP": 0, "LoadBalancer": 0}},
                     "app-hello-web's tenant was admitted a LoadBalancer, which only core makes", id="tenant-loadbalancer-admitted"),
        pytest.param(app_verify.probe_admission, {"tenant_stderr": "denied: other"},
                     "app-hello-web refused its tenant's LoadBalancer, but not for its type: denied: other",
                     id="tenant-loadbalancer-refused-for-another-rule"),
        pytest.param(app_verify.probe_admission, {"tenant_rc": {"ClusterIP": 1, "LoadBalancer": 1}},
                     f"app-hello-web's tenant was refused a ClusterIP Service: {TENANT_REFUSAL}", id="tenant-cluster-ip-refused"),
        pytest.param(smoke.probe_core_admission, {"refusals": [""]},
                     "platform-testapp still admitted the unpinned copy within 180 s", id="core-unpinned-admitted"),
        pytest.param(smoke.probe_core_admission, {"refusals": ["", "denied: other"]},
                     "platform-testapp refused the unpinned copy, but not for it: denied: other",
                     id="core-refused-for-another-rule"),
    ],
)
def test_admission_fails_when_the_policies_do_not_hold(tmp_path: Path, probe, change: dict, message: str) -> None:
    """An admission probe passes when a copy it wants refused is admitted or refused for another rule, or the plain copy is refused."""
    cluster = Cluster()
    vars(cluster).update(copy.deepcopy(change))
    with pytest.raises(CheckError) as raised:
        probe(_ctx(tmp_path, cluster, APPS))
    assert str(raised.value) == message


# app-file's answer in an API server's first minute, before it has read the App kind.
UNSET = ("ValidatingAdmissionPolicy 'app-file' denied request: failed to configure policy: "
         "failed to find resource referenced by paramKind: 'hosting.jarvis.io/v1alpha1, Kind=App'")


def test_admission_waits_for_the_api_server_to_set_up_its_policies(tmp_path: Path) -> None:
    """In an API server's first minute the probe fails on a copy app-file refuses before it reads the App kind, or never gives up."""
    cluster = Cluster()
    cluster.refusals = [UNSET, UNSET, "", cluster.bad_stderr]
    app_verify.probe_admission(_ctx(tmp_path, cluster, APPS))
    plain = _copy("app-hello-web")
    assert cluster.dry_runs == [plain] * 3 + [_copy("app-hello-web", securityContext={"privileged": True, "allowPrivilegeEscalation": True}),
                                              _copy("app-hello-web", resources={"limits": {"nvidia.com/gpu": "1"}})]
    cluster = Cluster()
    cluster.refusals = [UNSET] * 40
    with pytest.raises(CheckError) as raised:
        app_verify.probe_admission(_ctx(tmp_path / "never", cluster, APPS))
    assert (str(raised.value), len(cluster.dry_runs)) == (f"the API server had not set up admission (last: {UNSET}) within 180 s", 37)


def test_admission_picks_a_risk_the_env_does_not_grant(tmp_path: Path) -> None:
    """The risky copy takes a risk the env does not grant the app; an app holding every grant warns."""
    cluster = Cluster()
    app_verify.probe_admission(_ctx(tmp_path, cluster, APPS + "    grants:\n      - privileged\n"))
    plain, risky, _gpu = cluster.dry_runs
    assert risky == {**plain, "spec": {**plain["spec"], "hostNetwork": True}}
    every = APPS + "    grants:\n" + "".join(f"      - {grant}\n" for grant, _ in app_verify.RISKY)
    cluster = Cluster()
    with pytest.raises(CheckWarning) as raised:
        app_verify.probe_admission(_ctx(tmp_path / "all", cluster, every))
    assert (str(raised.value), cluster.dry_runs) == ("app hello-web holds every risky grant; no refusal to prove", [])


PINS = "admission webhook denied the request: policy images-pinned failed: image not pinned by digest: web"
PSA = 'pods "x" is forbidden: violates PodSecurity "restricted:latest": privileged'


def test_core_admission_wants_each_copy_refused_for_its_own_reason(tmp_path: Path) -> None:
    """In platform-testapp a copy is refused for the wrong reason (images-pinned, Pod Security), or a refusal still loading isn't waited for."""
    cluster = Cluster()
    cluster.refusals = ["", "", PINS, PSA]
    smoke.probe_core_admission(_ctx(tmp_path, cluster))
    unpinned = _copy("platform-testapp", image="x")
    privileged = _copy("platform-testapp", securityContext={"privileged": True, "allowPrivilegeEscalation": True})
    assert cluster.dry_runs == [_copy("platform-testapp"), unpinned, unpinned, privileged]


@pytest.mark.parametrize(
    ("listed", "labels"),
    [
        pytest.param([], [], id="core-only"),
        # Alerts brings no probe.
        pytest.param(["alerts", "app-dns"], ["smoke: a new HTTPRoute name answers at App DNS"], id="app-dns"),
        pytest.param(["app-hosting"], ["smoke: app admission admits a running pod's copy and refuses an ungranted risk, a GPU outside"
                                       " a claim and a tenant LoadBalancer"], id="app-hosting"),
    ],
)
def test_a_listed_feature_brings_its_probe(tmp_path: Path, listed: list[str], labels: list[str]) -> None:
    """core's probes always run, then each listed feature's, through its row, in their order."""
    probes = run._checks([smoke.platform_probes], listed, "smoke", _ctx(tmp_path, Cluster()))
    assert [label for label, _ in probes] == [
        "smoke: Certificate from internal-ca Ready",
        "smoke: core admission admits testapp's copy and refuses it unpinned or privileged",
        "smoke: a new pod under default-deny is cut off from kube-dns's metrics port",
        *labels,
    ]


def test_verify_smoke_removes_the_namespace_even_when_a_probe_fails(tmp_path: Path, capsys) -> None:
    """platform-smoke is deleted after the probes, whatever they found."""
    cluster = Cluster()
    cluster.ready_after, cluster.refusals = 10**6, ["", PINS, PSA]
    assert run._run_smoke(_ctx(tmp_path, cluster), []) == 1
    assert capsys.readouterr().out == (
        "FAIL smoke: Certificate from internal-ca Ready: Certificate platform-smoke/smoke from internal-ca was not Ready "
        "within 180 s\nPASS smoke: core admission admits testapp's copy and refuses it unpinned or privileged\n"
        "PASS smoke: a new pod under default-deny is cut off from kube-dns's metrics port\n"
        "PASS smoke: namespace platform-smoke removed\n"
    )
    assert cluster.namespace is None


def test_the_default_deny_probe_tries_kube_dns_metrics_from_a_pod_under_default_deny(tmp_path: Path) -> None:
    """The probe pod is not under default-deny, not in platform-smoke, or not aimed at kube-dns's metrics port from its first try."""
    cluster = Cluster()
    cluster.container = {"volumeMounts": [{"name": "html", "mountPath": "/html"}], "readinessProbe": {"httpGet": {"port": 8080}}}
    cluster.spec = {"volumes": [{"name": "html", "configMap": {"name": "testapp"}}]}
    assert smoke.probe_default_deny(_ctx(tmp_path, cluster)) is None
    deny, pod = cluster.changes
    assert (deny["kind"], deny["metadata"]["namespace"], deny["spec"]) == (
        "NetworkPolicy", "platform-smoke", {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
    container = pod["spec"]["containers"][0]
    assert (pod["metadata"]["namespace"], pod["spec"]["restartPolicy"], container["image"]) == ("platform-smoke", "Never", IMAGE)
    assert container["command"][:2] == ["sh", "-c"] and container["command"][-2:] == ["10.43.0.10", "9153"]
    # testapp's ConfigMap is its own namespace's: a copied mount would hold the pod in ContainerCreating.
    assert "volumes" not in pod["spec"] and "volumeMounts" not in container and "readinessProbe" not in container


@pytest.mark.parametrize(
    ("log", "answer"),
    [
        pytest.param("first open\nlast closed\n", "its first try got through before default-deny reached it, the network plugin's gap;"
                     " app pods wait in network-hold", id="first-through"),
        pytest.param("first open\nlast open\n", CheckError("a pod under default-deny still reached kube-dns 10.43.0.10:9153 after 5 s:"
                                                            " the network plugin enforces no NetworkPolicy"), id="not-enforced"),
        pytest.param("first closed\n", CheckError("the default-deny probe gave no answer: 'first closed'"), id="no-answer"),
    ],
)
def test_the_default_deny_probe_notes_the_gap_and_fails_an_unenforced_policy(tmp_path: Path, log: str, answer) -> None:
    """A first try that got through fails verify, or a pod still connected after 5 s, or one with no answer, passes."""
    cluster = Cluster()
    cluster.deny_log = log
    if isinstance(answer, CheckError):
        with pytest.raises(CheckError) as raised:
            smoke.probe_default_deny(_ctx(tmp_path, cluster))
        assert str(raised.value) == str(answer)
    else:
        assert smoke.probe_default_deny(_ctx(tmp_path, cluster)) == answer
