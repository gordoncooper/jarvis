"""Hosted-app admission on a throwaway kube-apiserver: the cluster-wide app-file and app-grants bindings, whose selector paramRef the kyverno CLI cannot resolve."""

from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import sys
from typing import Any

import pytest
from apiserver import Api as _Api
from apiserver import eventually, serve, token

from jarvis.features.app_hosting import render
from jarvis.features.app_hosting.app_file import stand_in_crd
from support import (
    NO_HOST,
    POLICIES,
    REPO_ROOT,
    SUFFIX,
    app_doc,
    app_job,
    app_pod,
    app_route,
    app_wiring,
    hosting_built,
    load_script,
    yaml_docs,
)

VOLSYNC = "system:serviceaccount:volsync:volsync"
SCHEDULER = "system:kube-scheduler"
BINDER = "system:serviceaccount:kube-system:persistent-volume-binder"
PVC_PROTECTION = "system:serviceaccount:kube-system:pvc-protection-controller"
TENANT_NOTES = "system:serviceaccount:flux-system:app-notes"
TENANT_OWN = "system:serviceaccount:flux-system:app-own"
TENANT_LAN = "system:serviceaccount:flux-system:app-lan"
# The cloud controller's cleanup of a pruned LoadBalancer, as any account but an app's tenant writes it.
SERVICE_CONTROLLER = "system:serviceaccount:kube-system:service-controller"
CLEANUP = "service.kubernetes.io/load-balancer-cleanup"
RS_CONTROLLER = "system:serviceaccount:kube-system:replicaset-controller"
REVOKER = "system:serviceaccount:platform-app-hosting:app-grant-revoke"
SELECTED_NODE = "volume.kubernetes.io/selected-node"
PROTECTION, HOLD = "kubernetes.io/pvc-protection", "example.test/hold"
VOLSYNC_OWNER = {"apiVersion": "volsync.backube/v1alpha1", "kind": "ReplicationSource", "name": "data",
                 "uid": "a1111111-1111-1111-1111-111111111111"}
# What VolSync's claim of a snapshot is made from; its cache is made from nothing.
SNAPSHOT = {"dataSource": {"apiGroup": "snapshot.storage.k8s.io", "kind": "VolumeSnapshot", "name": "volsync-data-src"}}

APPS = REPO_ROOT / "ci" / "tests" / "fixtures" / "app-hosting" / "apps"
CRD = REPO_ROOT / "core" / "feature" / "app-hosting" / "crd" / "app-crd.yaml"
BASELINE = REPO_ROOT / "core" / "feature" / "app-hosting" / "app" / "baseline.yaml"
GRANT_REVOKE = REPO_ROOT / "core" / "feature" / "app-hosting" / "grant-revoke.yaml"
WIRING_BINDING = REPO_ROOT / "core" / "feature" / "app-hosting" / "app" / "grant-revoke.yaml"
PRIVILEGED: dict = {"containers": [{"name": "c", "image": "x", "securityContext": {"privileged": True}}]}
PATHS = {
    "Namespace": "/api/v1/namespaces",
    "CustomResourceDefinition": "/apis/apiextensions.k8s.io/v1/customresourcedefinitions",
    "ValidatingAdmissionPolicy": "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies",
    "ValidatingAdmissionPolicyBinding": "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings",
    "App": "/apis/hosting.jarvis.io/v1/namespaces/{namespace}/apps",
    "Deployment": "/apis/apps/v1/namespaces/{namespace}/deployments",
    "ReplicaSet": "/apis/apps/v1/namespaces/{namespace}/replicasets",
    "ClusterRole": "/apis/rbac.authorization.k8s.io/v1/clusterroles",
    "ClusterRoleBinding": "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings",
    "PriorityClass": "/apis/scheduling.k8s.io/v1/priorityclasses",
    "RoleBinding": "/apis/rbac.authorization.k8s.io/v1/namespaces/{namespace}/rolebindings",
    "Pod": "/api/v1/namespaces/{namespace}/pods",
    "Job": "/apis/batch/v1/namespaces/{namespace}/jobs",
    "Service": "/api/v1/namespaces/{namespace}/services",
    "HTTPRoute": "/apis/gateway.networking.k8s.io/v1/namespaces/{namespace}/httproutes",
    "NetworkPolicy": "/apis/networking.k8s.io/v1/namespaces/{namespace}/networkpolicies",
    "PersistentVolumeClaim": "/api/v1/namespaces/{namespace}/persistentvolumeclaims",
    "LimitRange": "/api/v1/namespaces/{namespace}/limitranges",
    "ResourceQuota": "/api/v1/namespaces/{namespace}/resourcequotas",
}


def _denied(policy: str, message: str, binding: str = "") -> str:
    """A policy's refusal as the API server gives it, through binding (default: the policy's own)."""
    return f"ValidatingAdmissionPolicy '{policy}' with binding '{binding or policy}' denied request: {message}"


NO_APP = _denied("app-file", "failed to configure binding: no params found for policy binding with `Deny` parameterNotFoundAction")
UNDECLARED = _denied("app-file", "every PVC (and StatefulSet claim template, whose claims the StatefulSet controller names "
                     "<volume>-<set>-<n>) is a volume the app file declares; one declared backup: false carries annotation "
                     "backup: none, one declared backup: true does not")
ASK = ("grant: anything beyond Pod Security restricted (privileged mode, host PID or IPC, sysctls, allowPrivilegeEscalation "
       "not false, capabilities not dropping ALL or adding more than NET_BIND_SERVICE, a seccomp profile not RuntimeDefault "
       "or Localhost, procMount Unmasked, AppArmor unconfined, SELinux options beyond a container type) needs the app file's "
       "risky.privileged")
GRANT = "grant: anything beyond Pod Security restricted (see app-file) needs the env's grant privileged"
FILE_HOSTS = _denied("app-file", "an app's HTTPRoute hostname is one of its web entries': <name>[-<entry>].apps.<dns suffix>")
GRANT_HOSTS = _denied("app-grants", "an app's HTTPRoute names its hostnames, each one label under apps.<dns suffix>")


class Api(_Api):
    def create(self, doc: dict, *, as_user: str | None = None) -> dict:
        status, answer = self.request("POST", _collection(doc), doc, as_user=as_user)
        assert status == 201, answer
        return json.loads(answer)

    def get(self, doc: dict) -> Any:
        """doc as the server holds it, or None once it is gone."""
        status, answer = self.request("GET", _path(doc))
        assert status in (200, 404), answer
        return json.loads(answer) if status == 200 else None

    def update(self, doc: dict, *, as_user: str | None = None) -> None:
        status, answer = self.request("PUT", _path(doc), doc, as_user=as_user)
        assert status == 200, answer

    def delete(self, doc: dict) -> None:
        status, answer = self.request("DELETE", _path(doc))
        assert status == 200, answer

    def refusal(self, doc: dict, *, as_user: str | None = None, method: str = "POST") -> str:
        """Why the server refuses doc's dry-run CREATE (or PUT): each cause, with its field if it names one; '' when it admits doc."""
        path = _collection(doc) if method == "POST" else _path(doc)
        status, answer = self.request(method, f"{path}?dryRun=All", doc, as_user=as_user)
        if status in (200, 201):
            return ""
        body = json.loads(answer)
        causes = body.get("details", {}).get("causes", [])
        return "\n".join(f"{cause['field']}: {cause['message']}" if "field" in cause else cause["message"]
                         for cause in causes) or body["message"]

    def names(self, kind: str, namespace: str) -> set[str]:
        status, answer = self.request("GET", PATHS[kind].format(namespace=namespace))
        assert status == 200, answer
        return {item["metadata"]["name"] for item in json.loads(answer)["items"]}


def _collection(doc: dict) -> str:
    return PATHS[doc["kind"]].format(namespace=doc["metadata"].get("namespace"))


def _path(doc: dict) -> str:
    return f"{_collection(doc)}/{doc['metadata']['name']}"


def _pvc(namespace: str = "app-notes", owner: dict | None = None, **metadata: object) -> dict:
    """A 1Gi claim in namespace, owned by owner if given, metadata's keys set; with no name the server names it."""
    if owner:
        metadata["ownerReferences"] = [owner]
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
            "metadata": {"generateName": "claim-", "namespace": namespace, **metadata},
            "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}}


def _deployment(app: str, **pod: object) -> dict:
    return {
        "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "web", "namespace": f"app-{app}"},
        "spec": {"selector": {"matchLabels": {"app": "web"}},
                 "template": {"metadata": {"labels": {"app": "web"}}, "spec": app_pod("t", app, **{"initContainers": None, **pod})["spec"]}},
    }


def _namespace(app: str, grants: list[str], *, without: str = "") -> dict:
    """The namespace the app's wiring renders, less one annotation if asked."""
    namespace = next(doc for doc in app_wiring(app, grants) if doc["kind"] == "Namespace")
    namespace["metadata"]["annotations"].pop(without, None)
    return namespace


def _old_binding(policy: str, app: str, params: dict) -> dict:
    """A per-app binding as earlier wiring wrote it; prune stays off, so a live env keeps it."""
    return {"apiVersion": "admissionregistration.k8s.io/v1", "kind": "ValidatingAdmissionPolicyBinding",
            "metadata": {"name": f"{policy}-{app}"},
            "spec": {"policyName": policy, "validationActions": ["Deny"], "paramRef": {**params, "parameterNotFoundAction": "Deny"},
                     "matchResources": {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": f"app-{app}"}}}}}


@pytest.fixture(scope="module")
def api():
    admin, revoke_token = token(), token()
    with serve({admin: "test-admin,test-admin,system:masters", revoke_token: f"{REVOKER},app-grant-revoke"}) as (port, work):
        server = Api(port, admin)
        server.account = work / "account"
        server.account.mkdir()
        (server.account / "token").write_text(revoke_token, encoding="utf-8")
        shutil.copy(work / "certs" / "apiserver.crt", server.account / "ca.crt")
        server.create(yaml_docs(CRD)[0])
        # k3s's Gateway API CRDs stand in schemaless: the policies read only the route's fields.
        server.create(stand_in_crd("gateway.networking.k8s.io", "v1", "HTTPRoute"))
        server.create(yaml_docs(CRD.parents[1] / "priority.yaml")[0])
        for doc in yaml_docs(GRANT_REVOKE):
            if doc["kind"] in ("ClusterRole", "ClusterRoleBinding"):
                server.create(doc)
        # The identities the cases write as: admission, not RBAC, is what they meet.
        server.create({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding", "metadata": {"name": "writers"},
                       "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cluster-admin"},
                       "subjects": [{"kind": "User", "name": user, "apiGroup": "rbac.authorization.k8s.io"} for user in
                                    (VOLSYNC, SCHEDULER, BINDER, PVC_PROTECTION, TENANT_NOTES, TENANT_OWN, TENANT_LAN, RS_CONTROLLER,
                                     SERVICE_CONTROLLER)]})
        # The old per-app bindings, then the policies, app-identity last: once it refuses a namespace, the server holds
        # every one before it. The grants binding names a ConfigMap that does not exist, as one the operator has
        # deleted would not.
        own = {(doc["kind"], doc["metadata"]["name"]) for doc in yaml_docs(POLICIES / "admission.yaml")}
        built = [doc for doc in hosting_built("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")
                 if (doc["kind"], doc["metadata"]["name"]) in own or doc["metadata"]["name"] == "app-grant-revoke"]
        policies = sorted(built, key=lambda doc: doc["metadata"]["name"] == "app-identity")
        for doc in (_old_binding("app-grants", "upgraded", {"name": "app-upgraded-grants", "namespace": "flux-system"}),
                    _old_binding("app-file", "upgraded", {"name": "upgraded", "namespace": "app-upgraded"}), *policies):
            server.create(doc)
        unlabelled = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "app-unlabelled"}}
        identity = _denied("app-identity", "a namespace is named app-<name> exactly when it carries label hosting.jarvis.io/app: <name>")
        eventually(lambda: server.refusal(unlabelled) == identity, "the policies to be in effect")
        for namespace in (_namespace("wired", []), _namespace("no-app", []), _namespace("granted", ["privileged"]),
                          _namespace("annotation-gone", ["privileged"], without="hosting.jarvis.io/privileged"),
                          _namespace("upgraded", []), _namespace("notes", []), _namespace("own", [])):
            server.create(namespace)

        def served() -> bool:
            return all(server.request("GET", PATHS[kind].format(namespace="app-wired"))[0] == 200 for kind in ("App", "HTTPRoute"))

        eventually(served, "the App and HTTPRoute CRDs to be served")
        for app in (app_doc(APPS, "wired"), app_doc(APPS, "granted", risky={"privileged": True}),
                    app_doc(APPS, "annotation-gone", risky={"privileged": True}), app_doc(APPS, "upgraded"), app_doc(APPS, "notes"),
                    app_doc(APPS, "own", network={"web": [{"service": "own", "port": 80, "ownRoute": True}]})):
            server.create(app)
        # app-file's informer gets the Apps in the order they were made: once app-own (the last) admits a workload, it holds them all.
        eventually(lambda: not server.refusal(_deployment("own")), "app-file to read every App")
        yield server


def test_a_labelled_namespace_with_no_app_refuses_what_a_wired_one_admits(api: Api) -> None:
    """With no per-app binding, a workload beside its App is refused, or one in a labelled namespace with no App is admitted."""
    assert api.refusal(_deployment("no-app")) == NO_APP
    assert api.refusal(_deployment("wired")) == ""


def test_an_app_file_at_v1alpha1_is_held_as_one_at_v1(api: Api) -> None:
    """An App applied at v1alpha1, as an old tag's is, is refused, cluster-read's feed leaves it out or gives it at v1alpha1, or app-file doesn't hold the app to it as it does at v1."""
    old = {**app_doc(APPS, "old", risky={"privileged": True}), "apiVersion": "hosting.jarvis.io/v1alpha1"}
    at_v1alpha1 = lambda path: path.replace("/v1/", "/v1alpha1/")  # noqa: E731
    api.create(_namespace("old", ["privileged"]))
    status, answer = api.request("POST", at_v1alpha1(_collection(old)), old)
    assert status == 201, answer
    eventually(lambda: not api.refusal(_deployment("old", **PRIVILEGED)), "app-file to read the App")
    live = api.get(app_doc(APPS, "old"))
    assert live["apiVersion"] == "hosting.jarvis.io/v1"
    # The feed reads a path the API server doesn't serve as an empty list, with no error.
    server = load_script("core/feature/cluster-read/server.py")
    [path] = [path for path in server.RESOURCE_PATHS if path.startswith("/apis/hosting.jarvis.io/")]
    feed = server.KubeClient(api.url, api.token, ssl.create_default_context(cafile=str(api.account / "ca.crt"))).list_items(path)
    assert ("hosting.jarvis.io/v1", "old") in {(item["apiVersion"], item["metadata"]["name"]) for item in feed}
    old["metadata"]["resourceVersion"] = live["metadata"]["resourceVersion"]
    del old["spec"]["risky"]
    status, answer = api.request("PUT", at_v1alpha1(_path(old)), old)
    assert status == 200, answer
    eventually(lambda: api.refusal(_deployment("old", **PRIVILEGED)) == _denied("app-file", ASK), "app-file to refuse what the App no longer asks for")


def test_an_apps_cpu_is_capped_by_its_requests_alone(api: Api) -> None:
    """A container that sets no CPU limit gets one, or no request; one's own limit goes, or counts against the app's cap; or requests above the cap pass."""
    def container(name: str, **resources: dict) -> dict:
        return {**app_pod("t", "sized")["spec"]["containers"][0], "name": name, "resources": resources}

    _running(api, "sized", [], [_deployment("sized")])
    [limits] = [doc for doc in yaml_docs(BASELINE) if doc["kind"] == "LimitRange"]
    api.create({**limits, "metadata": {**limits["metadata"], "namespace": "app-sized"}})
    [quota] = render.resources_documents({"sized": {"version": "v0.1.0"}}, "sized", {})
    # No controller runs here to count what the quota holds.
    hard = quota["spec"]["hard"]
    status, answer = api.request("PUT", f"{_path(quota)}/status", {**api.create(quota), "status": {"hard": hard, "used": dict.fromkeys(hard, "0")}})
    assert status == 200, answer
    over = app_pod("over", "sized", containers=[container("big", requests={"cpu": "600m"})])
    eventually(lambda: api.refusal(over) == 'pods "over" is forbidden: exceeded quota: env-quota, requested: requests.cpu=600m,'
               " used: requests.cpu=0, limited: requests.cpu=500m", "the quota to refuse requests above the cap")
    status, answer = api.request("POST", f"{_collection(over)}?dryRun=All", app_pod("fits", "sized", containers=[
        container("plain"), container("own", requests={"cpu": "200m"}, limits={"cpu": "4"})]))
    assert status == 201, answer
    assert {each["name"]: each["resources"] for each in json.loads(answer)["spec"]["containers"]} == {
        "plain": {"requests": {"cpu": "50m", "memory": "128Mi"}, "limits": {"memory": "128Mi"}},
        "own": {"requests": {"cpu": "200m", "memory": "128Mi"}, "limits": {"cpu": "4", "memory": "128Mi"}}}


def test_while_the_app_kind_is_not_served_app_file_refuses_only_in_an_apps_namespace(api: Api) -> None:
    """While the API server can't resolve app-file's App kind, as for a minute after it starts, a pod outside an app's namespace is refused, or one in it admitted."""
    shipped = {doc["kind"]: doc for doc in yaml_docs(POLICIES / "admission.yaml") if doc["metadata"]["name"] == "app-file"}
    policy, binding = shipped["ValidatingAdmissionPolicy"], shipped["ValidatingAdmissionPolicyBinding"]
    # app-file as the API server holds it before discovery: a param kind it can't find.
    unserved = {**policy, "metadata": {"name": "app-file-unserved"},
                "spec": {**policy["spec"], "paramKind": {"apiVersion": "hosting.jarvis.io/v1", "kind": "Unserved"}}}
    bound = {**binding, "metadata": {"name": "app-file-unserved"}, "spec": {**binding["spec"], "policyName": "app-file-unserved"}}
    core = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "platform-unserved", "labels": {"jarvis.io/layer": "platform"}}}
    probe = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "probe", "namespace": "platform-unserved"},
             "spec": {"containers": [{"name": "c", "image": "x"}]}}
    unresolved = "failed to find resource referenced by paramKind"
    api.create(core)
    api.create(unserved)
    api.create(bound)
    try:
        eventually(lambda: unresolved in api.refusal(_deployment("wired")), "app-file-unserved to be in effect")
        assert api.refusal(probe) == ""
    finally:
        api.delete(bound)
        api.delete(unserved)
        eventually(lambda: api.refusal(_deployment("wired")) == "", "app-file-unserved to be gone")


def test_a_risky_item_needs_the_namespace_annotation(api: Api) -> None:
    """A risky item the App asks for is admitted without the namespace's grant annotation, or refused with it."""
    assert api.refusal(_deployment("annotation-gone", **PRIVILEGED)) == _denied("app-grants", GRANT)
    assert api.refusal(_deployment("granted", **PRIVILEGED)) == ""


@pytest.mark.parametrize(("field", "hook"), [
    pytest.param("livenessProbe", None, id="liveness"), pytest.param("readinessProbe", None, id="readiness"),
    pytest.param("startupProbe", None, id="startup"), pytest.param("lifecycle", "postStart", id="post-start"),
    pytest.param("lifecycle", "preStop", id="pre-stop"),
])
def test_no_probe_or_hook_names_a_host_whatever_the_grants(api: Api, field: str, hook: str | None) -> None:
    """A container's or a sidecar's probe or hook names a host in an app granted beyond Pod Security, or one with an empty host or a Host header is refused."""
    def calls(action: dict, containers: str = "containers", **sidecar: str) -> str:
        container = {**app_pod("t", "granted")["spec"]["containers"][0], "name": "calls", **sidecar, field: {hook: action} if hook else action}
        return api.refusal(_deployment("granted", **{containers: [container]}))

    http = {"path": "/", "port": 8080}
    assert {
        "http": calls({"httpGet": {**http, "host": "10.0.0.1"}}),
        "tcp": calls({"tcpSocket": {"port": 8080, "host": "10.0.0.1"}}),
        "sidecar": calls({"httpGet": {**http, "host": "10.0.0.1"}}, "initContainers", restartPolicy="Always"),
        "empty": calls({"httpGet": {**http, "host": ""}}),
        "header": calls({"httpGet": {**http, "httpHeaders": [{"name": "Host", "value": "myapp.example"}]}}),
    } == {**dict.fromkeys(("http", "tcp", "sidecar"), _denied("app-file", NO_HOST)), "empty": "", "header": ""}


@pytest.mark.parametrize(("name", "app", "hostnames", "user", "refusals"), [
    pytest.param("app-web", "notes", [f"notes.apps.{SUFFIX}"], None, {""}, id="core-route"),
    pytest.param("app-web", "notes", [f"notes.apps.{SUFFIX}"], TENANT_NOTES, {_denied("app-file", (
        "an app ships an HTTPRoute only for a web entry marked ownRoute; core makes every other entry's route"))}, id="stray-route"),
    pytest.param("own", "own", [f"own.apps.{SUFFIX}"], TENANT_OWN, {""}, id="own-route"),
    pytest.param("core-host", "notes", [f"grafana.{SUFFIX}"], None, {FILE_HOSTS, GRANT_HOSTS}, id="core-host"),
    pytest.param("other-app-host", "notes", [f"wired.apps.{SUFFIX}"], None, {FILE_HOSTS}, id="other-app-host"),
    pytest.param("no-such-entry", "notes", [f"notes-admin.apps.{SUFFIX}"], None, {FILE_HOSTS}, id="no-such-entry"),
    pytest.param("deeper-host", "notes", [f"x.notes.apps.{SUFFIX}"], None, {FILE_HOSTS, GRANT_HOSTS}, id="deeper-host"),
    pytest.param("two-labels", "notes", [f"notes.apps.x.apps.{SUFFIX}"], None, {GRANT_HOSTS}, id="two-labels-under-the-apps-domain"),
    pytest.param("look-alike-host", "notes", [f"notes.apps.{SUFFIX}.evil.example"], None, {GRANT_HOSTS}, id="look-alike-host"),
    pytest.param("second-host", "notes", [f"notes.apps.{SUFFIX}", f"wired.apps.{SUFFIX}"], None, {FILE_HOSTS}, id="second-host"),
    pytest.param("no-hostnames", "notes", [], None, {GRANT_HOSTS}, id="no-hostnames"),
    pytest.param("custom-host", "notes", ["notes.example.org"], None, {FILE_HOSTS, GRANT_HOSTS}, id="custom-host"),
])
def test_an_apps_routes_name_only_its_web_entries_hostnames(api: Api, name: str, app: str, hostnames: list[str],
                                                            user: str | None, refusals: set[str]) -> None:
    """An app's route claims a hostname outside its web entries, or core's app-web route is refused."""
    assert api.refusal(app_route(name, app, *hostnames), as_user=user) in refusals


def test_only_core_makes_an_apps_loadbalancer_and_its_cleanup_passes_once_the_app_is_gone(api: Api) -> None:
    """An app's tenant writes a LoadBalancer, or core's LoadBalancer, or its cleanup once the App is gone, is refused."""
    _running(api, "lan", [], [_deployment("lan")])
    service = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "web", "namespace": "app-lan"},
               "spec": {"selector": {"app": "web"}, "ports": [{"port": 8443, "targetPort": 8443}]}}
    balancer = {**service, "metadata": {"name": "lan-https", "namespace": "app-lan"},
                "spec": {**service["spec"], "type": "LoadBalancer", "allocateLoadBalancerNodePorts": False}}  # fmt: skip
    named = {**service, "metadata": {**service["metadata"], "annotations": {"coredns.io/hostname": f"lan.apps.{SUFFIX}"}}}
    assert [api.refusal(doc, as_user=TENANT_LAN) for doc in (service, balancer, named)] == [
        "", _denied("app-tenant", "an app's Services are ClusterIP (headless included), with no externalIPs: no LoadBalancer, NodePort"
                    " or ExternalName; the env places a named port on the LAN, and core makes its LoadBalancer"),
        _denied("app-tenant", "an app's Service names no hostname (coredns.io/hostname, external-dns); App DNS names an app by its"
                    " web and LAN ports")]
    api.create({**balancer, "metadata": {**balancer["metadata"], "finalizers": [CLEANUP],
                                         "annotations": {"coredns.io/hostname": f"lan.apps.{SUFFIX}"}}})
    api.delete(app_doc(APPS, "lan"))
    eventually(lambda: api.refusal(_deployment("lan")) == NO_APP, "app-file to refuse with no App")
    api.delete(balancer)
    pruned = api.get(balancer)
    pruned["metadata"]["finalizers"] = []
    api.update(pruned, as_user=SERVICE_CONTROLLER)
    assert api.get(balancer) is None


def test_old_per_app_bindings_a_live_env_keeps_change_nothing(api: Api) -> None:
    """The old per-app bindings Flux leaves behind widen or break admission."""
    risky = {_denied(policy, message, binding) for policy, message in (("app-file", ASK), ("app-grants", GRANT))
             for binding in (policy, f"{policy}-upgraded")}
    assert api.refusal(_deployment("upgraded", **PRIVILEGED)) in risky
    assert api.refusal(_deployment("upgraded")) == ""


def _claim(api: Api, owner: dict | None, *finalizers: str, deleted: bool = True, source: dict | None = None) -> dict:
    """An undeclared claim in app-notes as VolSync made it, its spec with source's keys; deleted, it stays Terminating, as no controller runs here."""
    made = _pvc(owner=owner, finalizers=list(finalizers))
    made["spec"].update(source or {})
    claim = api.create(made, as_user=VOLSYNC)
    if deleted:
        api.delete(claim)
        claim = api.get(claim)
        assert "deletionTimestamp" in claim["metadata"] and claim["metadata"]["finalizers"] == [*finalizers, PROTECTION], claim
    return claim


_EACH_VOLSYNC_CLAIM = pytest.mark.parametrize("source", [pytest.param({}, id="cache"), pytest.param(SNAPSHOT, id="snapshot")])


@_EACH_VOLSYNC_CLAIM
@pytest.mark.parametrize(("user", "owner", "metadata", "spec", "refusal"), [
    pytest.param(SCHEDULER, VOLSYNC_OWNER, {"annotations": {SELECTED_NODE: "worker-1"}}, {}, "", id="scheduler-on-a-volsync-claim"),
    pytest.param(SCHEDULER, {**VOLSYNC_OWNER, "kind": "ReplicationDestination"}, {"annotations": {SELECTED_NODE: "worker-1"}}, {},
                 "", id="scheduler-on-a-volsync-restore-claim"),
    pytest.param(SCHEDULER, None, {"annotations": {SELECTED_NODE: "worker-1"}}, {}, UNDECLARED, id="scheduler-on-another-claim"),
    pytest.param(BINDER, VOLSYNC_OWNER, {}, {"volumeName": "pv-volsync-1"}, "", id="binder-on-a-volsync-claim"),
    pytest.param(BINDER, None, {}, {"volumeName": "pv-other-1"}, UNDECLARED, id="binder-on-another-claim"),
    pytest.param(TENANT_NOTES, None, {"ownerReferences": [VOLSYNC_OWNER]}, {}, UNDECLARED, id="tenant-forging-a-volsync-owner"),
])
def test_scheduler_prebind_update_on_a_volsync_claim(api: Api, user: str, owner: dict | None, metadata: dict, spec: dict,
                                                     refusal: str, source: dict) -> None:
    """The scheduler's or binder's prebind UPDATE on an undeclared VolSync claim (kubernetes v1.36.5 binder.go:450→565) is refused, so no backup runs, or passes on another claim, as the tenant or as a CREATE."""
    live, made = _claim(api, owner, deleted=False, source=source), _pvc(owner=owner)
    for claim in (live, made):
        claim["metadata"].update(metadata)
        claim["spec"].update({**source, **spec})
    assert api.refusal(live, as_user=user, method="PUT") == refusal
    assert api.refusal(made, as_user=user) == UNDECLARED


@_EACH_VOLSYNC_CLAIM
def test_a_terminating_volsync_claim_can_finish_deleting(api: Api, source: dict) -> None:
    """A terminating VolSync claim cannot drop kubernetes.io/pvc-protection, so its delete never finishes, and with a snapshot's no later backup runs."""
    claim = _claim(api, VOLSYNC_OWNER, source=source)
    claim["metadata"]["finalizers"] = []
    assert api.refusal(claim, as_user=TENANT_NOTES, method="PUT") == ""
    api.update(claim, as_user=PVC_PROTECTION)
    assert api.get(claim) is None

    held = _claim(api, VOLSYNC_OWNER, HOLD)
    held["metadata"]["finalizers"] = [HOLD]
    api.update(held, as_user=TENANT_NOTES)
    assert api.refusal(api.get(held), as_user=TENANT_NOTES, method="PUT") == UNDECLARED


@pytest.mark.parametrize(("owner", "deleted", "finalizers", "metadata", "spec"), [
    pytest.param(VOLSYNC_OWNER, False, (), {"finalizers": []}, {}, id="not-terminating"),
    pytest.param(None, True, (), {"finalizers": []}, {}, id="no-owner"),
    pytest.param(None, True, (), {"finalizers": [], "ownerReferences": [VOLSYNC_OWNER]}, {}, id="owner-forged-in-the-write"),
    pytest.param({"apiVersion": "apps/v1", "kind": "Deployment", "name": "web", "uid": "a7777777-7777-7777-7777-777777777777"},
                 True, (), {"finalizers": []}, {}, id="another-owner"),
    pytest.param({**VOLSYNC_OWNER, "apiVersion": "volsync.example/v1alpha1"}, True, (), {"finalizers": []}, {}, id="look-alike-owner"),
    pytest.param({**VOLSYNC_OWNER, "kind": "ReplicationSchedule"}, True, (), {"finalizers": []}, {}, id="volsync-owner-of-another-kind"),
    pytest.param(VOLSYNC_OWNER, True, (), {"finalizers": [], "labels": {"seeded": "x"}}, {}, id="labels-changed"),
    pytest.param(VOLSYNC_OWNER, True, (), {"finalizers": [], "annotations": {"seeded": "x"}}, {}, id="annotations-changed"),
    pytest.param(VOLSYNC_OWNER, True, (), {"finalizers": [], "ownerReferences": [{**VOLSYNC_OWNER, "name": "other"}]}, {},
                 id="owner-changed"),
    pytest.param(VOLSYNC_OWNER, True, (), {"finalizers": []}, {"volumeName": "pv-seeded"}, id="volume-named"),
    pytest.param(VOLSYNC_OWNER, True, (HOLD,), {"finalizers": [PROTECTION]}, {}, id="another-finalizer-removed"),
    pytest.param(VOLSYNC_OWNER, True, (HOLD,), {"finalizers": []}, {}, id="both-finalizers-removed"),
])
def test_only_the_finalizer_on_a_terminating_volsync_claim_is_released(api: Api, owner: dict | None, deleted: bool,
                                                                       finalizers: tuple[str, ...], metadata: dict,
                                                                       spec: dict) -> None:
    """The pvc-protection carve-out lets a write do more than release that one finalizer from a terminating VolSync claim."""
    claim = _claim(api, owner, *finalizers, deleted=deleted)
    claim["metadata"].update(metadata)
    claim["spec"].update(spec)
    assert api.refusal(claim, as_user=TENANT_NOTES, method="PUT") == UNDECLARED


def test_a_statefulsets_claim_is_written_by_any_account_but_the_tenant(api: Api) -> None:
    """A StatefulSet's claim can't bind, or be made again by a restore; or a tenant writes one, or a claim of another shape passes as one."""
    made = {name: _pvc(name=name, generateName=None, **metadata) for name, metadata in {
        "data-db-0": {}, "data-db": {}, "other-db-0": {}, "data-db-1": {"annotations": {"backup": "none"}}}.items()}
    assert {name: api.refusal(claim) for name, claim in made.items()} == {
        "data-db-0": "", "data-db": UNDECLARED, "other-db-0": UNDECLARED, "data-db-1": UNDECLARED}
    assert api.refusal(made["data-db-0"], as_user=TENANT_NOTES) == UNDECLARED
    claim = api.create(made["data-db-0"])
    placed = {**claim, "metadata": {**claim["metadata"], "annotations": {SELECTED_NODE: "worker-1"}}}
    bound = {**claim, "spec": {**claim["spec"], "volumeName": "pv-db-0"}}
    assert [api.refusal(placed, as_user=SCHEDULER, method="PUT"), api.refusal(bound, as_user=BINDER, method="PUT"),
            api.refusal(placed, as_user=TENANT_NOTES, method="PUT")] == ["", "", UNDECLARED]


def test_a_removed_apps_namespace_finishes_deleting_once_its_label_goes(api: Api) -> None:
    """A removed app's namespace never finishes deleting, or a live one can drop or change its label."""
    _running(api, "removed", [], [_pvc("app-removed", name="data", annotations={"backup": "none"})],
             volumes=[{"name": "data", "backup": False}])
    claim = api.get(_pvc("app-removed", name="data"))
    api.delete(claim)
    claim = api.get(claim)
    claim["metadata"]["finalizers"] = []
    api.delete(app_doc(APPS, "removed"))
    eventually(lambda: api.refusal(claim, as_user=PVC_PROTECTION, method="PUT") == NO_APP, "app-file to refuse with no App")
    unlabelled = api.get(_namespace("removed", []))
    del unlabelled["metadata"]["labels"]["hosting.jarvis.io/app"]
    named = _denied("app-identity", "a namespace is named app-<name> exactly when it carries label hosting.jarvis.io/app: <name>")
    assert api.refusal(unlabelled, method="PUT") == named

    api.delete(unlabelled)
    terminating = api.get(unlabelled)
    labels = terminating["metadata"]["labels"]
    relabelled = {**terminating, "metadata": {**terminating["metadata"], "labels": {**labels, "hosting.jarvis.io/app": "other"}}}
    assert api.refusal(relabelled, method="PUT") == named
    del labels["hosting.jarvis.io/app"]
    api.update(terminating)
    eventually(lambda: not api.refusal(claim, as_user=PVC_PROTECTION, method="PUT"), "the app bindings to let the namespace go")
    api.update(claim, as_user=PVC_PROTECTION)
    assert api.get(claim) is None


# Asked for and granted at first, then revoked.
REVOCABLE = ["privileged"]
ASKS = {"risky": {"privileged": True}, "volumes": [{"name": "data", "backup": False}], "network": {"web": [{"service": "web", "port": 80}]}}


def _running(api: Api, app: str, grants: list[str], docs: list[dict], **asks: object) -> None:
    """app's namespace with the env's grants and its App asking for asks, then docs, once admission admits the first."""
    api.create(_namespace(app, grants))
    api.create(app_doc(APPS, app, **asks))
    eventually(lambda: not api.refusal(docs[0]), f"the App and grants to admit {app}'s objects")
    for doc in docs:
        api.create(doc)


def _wire_revoker(api: Api, app: str, role: str = "") -> dict:
    """The binding the app's wiring holds (to role instead, if given), once the reconciler's account can use it."""
    binding = yaml_docs(WIRING_BINDING)[0]
    binding["metadata"]["namespace"] = f"app-{app}"
    binding["roleRef"]["name"] = role or binding["roleRef"]["name"]
    api.create(binding)
    paths = ("/api/v1/namespaces", f"/api/v1/namespaces/app-{app}/pods?limit=1")
    eventually(lambda: all(api.request("GET", path, as_user=REVOKER)[0] == 200 for path in paths),
               f"the reconciler's rights in app-{app}")
    return binding


def _reconcile(api: Api, *, succeeds: bool = True) -> str:
    """One run of the script the CronJob runs, as its account, against this server. Its output."""
    script = next(doc for doc in yaml_docs(GRANT_REVOKE) if doc["kind"] == "ConfigMap")["data"]["revoke.py"]
    env = {"PATH": os.environ["PATH"], "KUBERNETES_SERVICE_HOST": "127.0.0.1", "KUBERNETES_SERVICE_PORT": str(api.port),
           "SERVICE_ACCOUNT_DIR": str(api.account)}
    # Without site-packages, as in the CronJob's plain Python image.
    run = subprocess.run([sys.executable, "-S", "-c", script], env=env, capture_output=True, text=True, timeout=120)
    assert (run.returncode == 0) == succeeds, run.stdout + run.stderr
    return run.stdout


def _grant(api: Api, app: str, grants: list[str]) -> None:
    """What the wiring writes when the env's exception lines for the app become grants."""
    wanted = _namespace(app, grants)
    namespace = api.get(wanted)
    namespace["metadata"]["annotations"].update(wanted["metadata"]["annotations"])
    api.update(namespace)


def _lan_policy(namespace: str, name: str, **spec: object) -> dict:
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": name, "namespace": namespace},
            "spec": {"podSelector": {}, **spec}}


def test_a_revoked_grant_stops_what_runs_on_it_and_keeps_the_data(api: Api) -> None:
    """Revoking a grant leaves what runs on it running, or loses the workload, the volume or core's objects; a second run changes something."""
    app, ns = "revoked", "app-revoked"
    replicas = [{"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "web-1", "uid": "1", "controller": True}]
    risky, replacement = (app_pod(name, app, **PRIVILEGED) for name in ("web-1-a", "web-1-b"))
    risky["metadata"]["ownerReferences"] = replacement["metadata"]["ownerReferences"] = replicas
    mover = app_job("volsync-src-data", app, restartPolicy="Never", **PRIVILEGED)
    mover["metadata"]["ownerReferences"] = [VOLSYNC_OWNER]
    task_pod = app_pod("task-pod", app, owner_job=True, **PRIVILEGED)
    task_pod["metadata"]["ownerReferences"][0]["name"] = "task"
    # Core's LoadBalancer for a named port the env places on the LAN, as the app's wiring applies it.
    service = {"apiVersion": "v1", "kind": "Service",
               "metadata": {"name": "lan-https", "namespace": ns, "annotations": {"coredns.io/hostname": f"{app}.apps.{SUFFIX}"}},
               "spec": {"type": "LoadBalancer", "allocateLoadBalancerNodePorts": False, "selector": {"a": "b"},
                        "ports": [{"port": 8443, "targetPort": 8443, "protocol": "TCP"}]}}
    _running(api, app, REVOCABLE, [
        _deployment(app, **PRIVILEGED), risky, app_pod("clean", app), _pvc(ns, name="data", annotations={"backup": "none"}),
        app_job("task", app, restartPolicy="Never", **PRIVILEGED), mover, app_pod("mover-pod", app, owner_job=True, **PRIVILEGED),
        task_pod, service,
        _lan_policy(ns, "app-web", policyTypes=["Ingress"], ingress=[{"ports": [{"port": 8080, "protocol": "TCP"}]}]),
        _lan_policy(ns, "lan-https", policyTypes=["Ingress"], ingress=[{"ports": [{"port": 8443, "protocol": "TCP"}]}]),
    ], **ASKS)
    # Refused by a rule no grant decides, so a run leaves it: only a grant's denial stops anything.
    odd = app_pod("odd-memory", app, containers=[{
        "name": "c", "image": "x", "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
        "resources": {"requests": {"memory": "64Mi"}, "limits": {"memory": "128Mi"}}}])
    assert api.refusal(odd) == _denied(
        "app-file", "a hosted app's container sets a memory limit equal to its memory request (or a limit alone)")
    api.create(odd, as_user=VOLSYNC)
    _wire_revoker(api, app)
    kinds = ("Pod", "Job", "Service", "HTTPRoute", "NetworkPolicy", "Deployment", "PersistentVolumeClaim")
    held = lambda: {kind: api.names(kind, ns) for kind in kinds}  # noqa: E731
    kept = held()

    assert "stopping" not in (out := _reconcile(api)), out
    assert held() == kept
    _grant(api, app, [])
    eventually(lambda: api.refusal(replacement, as_user=RS_CONTROLLER) == _denied("app-grants", GRANT),
               "the revoke to refuse the replacement")
    assert "stopping" in (out := _reconcile(api)), out
    assert held() == {**kept, "Pod": {"clean", "mover-pod", "odd-memory"}, "Job": {"volsync-src-data"}}
    assert "stopping" not in (out := _reconcile(api)), out

    _grant(api, app, REVOCABLE)
    eventually(lambda: not api.refusal(replacement, as_user=RS_CONTROLLER), "the restored grant to admit the replacement")


def test_a_moved_gpu_node_lets_an_older_replicaset_scale_down_and_holds_each_new_pod(api: Api) -> None:
    """Naming the grant's node refuses scaling down a ReplicaSet made before it, so Recreate never starts the new one; or admits a pod off it."""
    app, node = "moved", _denied("app-grants", "grant: a pod with a resource claim runs on the node the env's grant gpu names"
                                 " (nodeSelector kubernetes.io/hostname)")
    claimed: dict = {"resourceClaims": [{"name": "gpu", "resourceClaimTemplateName": "env-gpu"}],
               "containers": [{**app_pod("t", app)["spec"]["containers"][0], "resources": {"claims": [{"name": "gpu"}]}}]}
    replicas = {"apiVersion": "apps/v1", "kind": "ReplicaSet", "metadata": {"name": "web-1", "namespace": f"app-{app}"},
                "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}}, "template": {
                    "metadata": {"labels": {"app": "web"}}, "spec": app_pod("t", app, **{"initContainers": None, **claimed})["spec"]}}}
    _running(api, app, ["gpu"], [replicas], gpu={"memory": "8G"})
    _grant(api, app, ["gpu 16G node3"])
    eventually(lambda: api.refusal(app_pod("off-node", app, **claimed)) == node, "the grant's node to refuse a pod off it")
    assert api.refusal(app_pod("on-node", app, nodeSelector={"kubernetes.io/hostname": "node3"}, **claimed)) == ""
    scaled, changed = api.get(replicas), api.get(replicas)
    scaled["spec"]["replicas"] = 0
    changed["spec"]["template"]["metadata"]["labels"]["rev"] = "2"
    assert (api.refusal(scaled, method="PUT"), api.refusal(changed, method="PUT")) == ("", node)


def test_the_reconciler_writes_only_by_dry_run(api: Api) -> None:
    """The reconciler's account changes a pod for real, or loses its dry run or its delete."""
    _running(api, "dry", [], [app_pod("web", "dry")], volumes=[])
    _wire_revoker(api, "dry")
    path, probe = "/api/v1/namespaces/app-dry/pods/web", {"metadata": {"annotations": {"hosting.jarvis.io/grant-check": "dry-run"}}}
    status, answer = api.request("PATCH", path, probe, as_user=REVOKER, content_type="application/merge-patch+json")
    assert status == 422 and _denied("app-grant-revoke", "app-grant-revoke writes only by dry run; it deletes what a removed grant"
                                     " no longer admits") in json.loads(answer)["message"], answer
    assert api.request("PATCH", f"{path}?dryRun=All", probe, as_user=REVOKER, content_type="application/merge-patch+json")[0] == 200
    assert api.request("DELETE", path, as_user=REVOKER)[0] == 200


def test_an_app_cannot_keep_a_grant_by_dropping_its_ask(api: Api) -> None:
    """An app keeps a revoked grant by dropping its ask first."""
    pod = app_pod("web", "retracted", **PRIVILEGED)
    _running(api, "retracted", ["privileged"], [pod], risky={"privileged": True})
    _wire_revoker(api, "retracted")
    app = api.get(app_doc(APPS, "retracted"))
    del app["spec"]["risky"]
    api.update(app)
    eventually(lambda: api.refusal({**pod, "metadata": {"name": "next", "namespace": "app-retracted"}}) == _denied("app-file", ASK),
               "app-file to refuse")
    _reconcile(api)
    assert api.names("Pod", "app-retracted") == set()


@pytest.mark.parametrize(("name", "field", "value", "message"), [
    pytest.param("mover-look-alike", "ownerReferences", [VOLSYNC_OWNER], "an app's Job names no owner", id="a-volsync-owner"),
    pytest.param("held", "finalizers", [HOLD], "an app adds no finalizer to its Jobs, Services and HTTPRoutes", id="a-finalizer"),
])
def test_a_tenants_job_names_no_owner_and_adds_no_finalizer(api: Api, name: str, field: str, value: list, message: str) -> None:
    """A tenant's Job names an owner or adds a finalizer, so the reconciler leaves it or cannot delete it."""
    job = app_job(name, "notes", restartPolicy="Never")
    assert api.refusal(job, as_user=TENANT_NOTES) == ""
    job["metadata"][field] = value
    assert api.refusal(job, as_user=TENANT_NOTES) == _denied("app-tenant", message)


def test_a_pods_own_grace_period_does_not_outlast_the_revoke(api: Api) -> None:
    """A stopped pod outlasts the revoke on its manifest's own grace period."""
    decade = 315360000
    pods = [app_pod(name, "slow", nodeName="node-1", terminationGracePeriodSeconds=decade, **PRIVILEGED) for name in ("fresh", "begun")]
    _running(api, "slow", ["privileged"], pods, risky={"privileged": True})
    _wire_revoker(api, "slow")
    api.delete(pods[1])
    _grant(api, "slow", [])
    eventually(lambda: api.refusal({**pods[0], "metadata": {"name": "next", "namespace": "app-slow"}}) == _denied("app-grants", GRANT),
               "the revoke to refuse")
    _reconcile(api)
    assert [api.get(pod)["metadata"]["deletionGracePeriodSeconds"] for pod in pods] == [30, 30]


def test_a_deleted_app_keeps_nothing_running(api: Api) -> None:
    """Deleting an App leaves its pods running, which could hide a revoke."""
    pod = app_pod("web", "app-gone", **PRIVILEGED)
    _running(api, "app-gone", ["privileged"], [pod], risky={"privileged": True})
    _wire_revoker(api, "app-gone")
    api.delete(app_doc(APPS, "app-gone"))
    eventually(lambda: api.refusal({**pod, "metadata": {"name": "next", "namespace": "app-app-gone"}}) == NO_APP,
               "the bindings to refuse")
    # The server reports one denial in no set order, so app-file's must stop the pod too; the grant stays, so app-file is the only refusal.
    _reconcile(api)
    assert api.names("Pod", "app-app-gone") == set()


def test_a_probe_with_no_policy_answer_fails_the_run(api: Api) -> None:
    """A run that cannot ask the API server about an object stops it or passes as healthy."""
    api.create({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole", "metadata": {"name": "revoke-test-read-only"},
                "rules": [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["get", "list"]}]})
    _running(api, "unasked", [], [app_pod("web", "unasked")])
    binding = _wire_revoker(api, "unasked", "revoke-test-read-only")
    out = _reconcile(api, succeeds=False)
    assert ('app-unasked: PATCH /api/v1/namespaces/app-unasked/pods/web: 403 pods "web" is forbidden: User '
            f'"{REVOKER}" cannot patch resource "pods" in API group "" in the namespace "app-unasked"') in out.splitlines(), out
    api.delete(binding)
    eventually(lambda: api.request("GET", "/api/v1/namespaces/app-unasked/pods?limit=1", as_user=REVOKER)[0] == 403,
               "the binding to go")
    assert "skipping app-unasked: not a listed app" in _reconcile(api).splitlines()
