"""jarvis verify's hosted-app component, against a stubbed kubectl (read-only calls only)."""

from __future__ import annotations

import pytest

from jarvis.verify.apps import check_app_backups, check_app_baseline, check_copies, check_declared_unbacked
from jarvis.verify.common import CheckError, CheckWarning
from support import completed

SUFFIX = "env-test.example"
ENV = {"notes": {"version": "v0.1.0", "grants": ["lan-port http 8443", "internet"]}}
# The env's grants for notes that admission reads, as its namespace's annotations carry them.
GRANTS = {"apps-domain": f"apps.{SUFFIX}", "privileged": "false", "root": "false", "host-network": "false", "host-path": "false"}
COPIED = {"hosting.jarvis.io/copied-from": "app-notes/notes:80/TCP"}


def _item(kind: str, namespace: str, name: str, **body: object) -> dict:
    return {"kind": kind, "metadata": {"namespace": namespace, "name": name}, **body}


class Cluster:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.namespaces = [{"metadata": {"name": "app-notes", "labels": {"hosting.jarvis.io/app": "notes"},
                                         "annotations": {f"hosting.jarvis.io/{key}": value for key, value in GRANTS.items()}}}]
        self.policies = [_item("NetworkPolicy", "app-notes", name) for name in ("default-deny", "cluster-dns", "same-namespace")]
        self.ranges = [_item("LimitRange", "app-notes", "app")]
        self.bindings = [{"metadata": {"name": "app-file"}}, {"metadata": {"name": "app-grants"}}]
        self.hosts = [f"notes.apps.{SUFFIX}"]
        self.routes = [_item("HTTPRoute", "app-notes", "app-web", spec={"hostnames": self.hosts})]
        self.apps = [_item("App", "app-notes", "notes", spec={"network": {"web": [{"service": "notes", "port": 80}]},
                                                             "volumes": [{"name": "cache", "backup": False}, {"name": "data", "backup": True}]})]
        self.pvcs = [_item("PersistentVolumeClaim", "app-notes", "cache", metadata={"namespace": "app-notes", "name": "cache", "annotations": {"backup": "none"}})]
        self.sources: list[dict] = []
        self.services = [_item("Service", "app-notes", "notes", spec={"selector": {"app": "notes"}, "ports": [{"port": 80, "targetPort": "http"}]})]

    def kubectl(self, args, input=None):
        argv = list(args)
        self.calls.append(argv)
        lists = {
            "namespaces": self.namespaces, "networkpolicies": self.policies, "limitranges": self.ranges,
            "validatingadmissionpolicybindings": self.bindings, "apps.hosting.jarvis.io": self.apps, "pvc": self.pvcs,
            "replicationsource": self.sources, "services": self.services,
            "httproutes.gateway.networking.k8s.io": self.routes,
        }
        if argv[0] == "get" and argv[1] in lists and argv[2:] == ["-A", "-o", "json"]:
            return completed(argv, {"items": lists[argv[1]]})
        return completed(argv, returncode=1, stderr="NotFound")


def test_listed_app_with_its_baseline_and_grants_passes() -> None:
    """Rule: a listed app's namespace with its baseline and the env's grants, under the
    cluster-wide bindings, passes, read-only."""
    cluster = Cluster()
    check_app_baseline(cluster.kubectl, data=ENV, dns_suffix=SUFFIX)
    assert {call[0] for call in cluster.calls} == {"get"}


@pytest.mark.parametrize(
    ("seed", "expected"),
    [
        (lambda c: c.policies.pop(0), "app-notes: no NetworkPolicy default-deny"),
        (lambda c: c.policies.pop(1), "app-notes: no NetworkPolicy cluster-dns"),
        (lambda c: c.policies.pop(2), "app-notes: no NetworkPolicy same-namespace"),
        (lambda c: c.namespaces[0]["metadata"].update(labels={}), "app-notes: label hosting.jarvis.io/app is not notes"),
        (lambda c: c.bindings.pop(0), "no ValidatingAdmissionPolicyBinding app-file"),
        (lambda c: c.bindings.pop(1), "no ValidatingAdmissionPolicyBinding app-grants"),
        (lambda c: c.namespaces[0]["metadata"]["annotations"].update({"hosting.jarvis.io/privileged": "true"}),
         "app-notes: annotation hosting.jarvis.io/privileged is 'true', not the env's 'false'"),
        (lambda c: c.namespaces[0]["metadata"].pop("annotations"),
         "; ".join(f"app-notes: annotation hosting.jarvis.io/{key} is None, not the env's {value!r}" for key, value in GRANTS.items())),
        (lambda c: c.hosts.append(f"grafana.{SUFFIX}"),
         "app-notes/app-web: hostname 'grafana.env-test.example' is not a web entry's"),
        (lambda c: c.hosts.append("notes.example.org"), "app-notes/app-web: hostname 'notes.example.org' is not a web entry's"),
        (lambda c: c.ranges.clear(), "app-notes: no LimitRange app"),
        (lambda c: c.routes.clear(), "app-notes: no HTTPRoute app-web"),
    ],
    ids=["no-default-deny", "no-cluster-dns", "no-same-namespace", "unlabelled", "no-file-binding", "no-grants-binding",
         "grant-without-line", "no-annotations", "host-outside-apps", "custom-host", "no-limitrange",
         "no-core-route"],
)
def test_app_namespace_off_its_baseline_fails(seed, expected: str) -> None:
    """Rule: each missing baseline object, a grant the env did not give, a host that is no web
    entry's and a web entry without core's route fail."""
    cluster = Cluster()
    seed(cluster)
    with pytest.raises(CheckError) as raised:
        check_app_baseline(cluster.kubectl, data=ENV, dns_suffix=SUFFIX)
    assert str(raised.value) == expected


def test_app_namespace_the_env_dropped_is_reported() -> None:
    """Rule: a namespace app hosting's label names an app the env no longer lists is reported, not failed; one with no
    such label is core's backup check's, whatever its name."""
    cluster = Cluster()
    cluster.namespaces += [{"metadata": {"name": "app-old", "labels": {"hosting.jarvis.io/app": "old"}}},
                           {"metadata": {"name": "app-hand-made"}}]
    with pytest.raises(CheckWarning) as raised:
        check_app_baseline(cluster.kubectl, data=ENV, dns_suffix=SUFFIX)
    assert str(raised.value) == ("app-old: the env no longer lists these apps; delete what each left with jarvis app remove old "
                                 "(docs/add-a-hosted-app.md, Turn it off)")


def test_declared_unbacked_volume_is_reported_and_an_undeclared_one_fails() -> None:
    """Rule: a PVC the app file declares backup: false passes with a note that names it; backup: none on
    any other PVC of a listed app fails. An unlisted app's namespace is core's backup check's."""
    cluster = Cluster()
    cluster.pvcs.append(_item("PersistentVolumeClaim", "app-old", "data", metadata={"namespace": "app-old", "name": "data", "annotations": {"backup": "none"}}))
    assert check_declared_unbacked(cluster.kubectl, {"app-notes"}) == "declared not backed up by the app file: app-notes/cache"
    cluster.pvcs.append(_item("PersistentVolumeClaim", "app-notes", "data", metadata={"namespace": "app-notes", "name": "data", "annotations": {"backup": "none"}}))
    with pytest.raises(CheckError) as raised:
        check_declared_unbacked(cluster.kubectl, {"app-notes"})
    assert str(raised.value) == "app-notes/data: annotated backup: none, and the app file does not declare them backup: false"


def test_an_app_volume_with_backups_on_needs_its_source() -> None:
    """Rule: a bound app volume with no ReplicationSource fails while its app's backups are on,
    passes with one, and is not checked while they are off."""
    cluster = Cluster()
    cluster.pvcs.append(_item("PersistentVolumeClaim", "app-notes", "data", spec={"volumeName": "pv-1"}))
    check_app_backups(cluster.kubectl, on=[])
    with pytest.raises(CheckError) as raised:
        check_app_backups(cluster.kubectl, on=["app-notes"])
    assert str(raised.value) == "app-notes/data: the app's backups are on, and no ReplicationSource"
    cluster.sources.append(_item("ReplicationSource", "app-notes", "data"))
    check_app_backups(cluster.kubectl, on=["app-notes"])


def _copies(cluster: Cluster) -> None:
    """notes' named port http on the LAN at 8443, and given to hello-web's files need, as the render copies it."""
    cluster.services.append(_item("Service", "app-notes", "lan-http", metadata={"namespace": "app-notes", "name": "lan-http", "annotations": COPIED},
                                  spec={"type": "LoadBalancer", "selector": {"app": "notes"}, "ports": [{"port": 8443, "targetPort": "http"}]},
                                  status={"loadBalancer": {"ingress": [{"ip": "192.0.2.10"}]}}))
    cluster.policies += [
        _item("NetworkPolicy", "app-notes", "lan-http", metadata={"namespace": "app-notes", "name": "lan-http", "annotations": COPIED},
              spec={"podSelector": {"matchLabels": {"app": "notes"}}, "ingress": [{"ports": [{"port": "http"}]}]}),
        _item("NetworkPolicy", "app-hello-web", "env-need-files", metadata={"namespace": "app-hello-web", "name": "env-need-files", "annotations": COPIED},
              spec={"podSelector": {}, "egress": [{"to": [{"podSelector": {"matchLabels": {"app": "notes"}}}], "ports": [{"port": "http"}]}]}),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("seed", "error", "warning"),
    [
        pytest.param(lambda c: None, None, None, id="copies-match"),
        pytest.param(lambda c: c.services[0]["spec"].update(selector={"app": "notes-v2"}), (
            "Service app-notes/lan-http: selects {'app': 'notes'} on http, and Service app-notes/notes selects {'app': 'notes-v2'} on http;"
            " run jarvis render, and if they still differ, the app's chart renders differently on the cluster; NetworkPolicy"
            " app-notes/lan-http: selects {'app': 'notes'} on http, and Service app-notes/notes selects {'app': 'notes-v2'} on http; run"
            " jarvis render, and if they still differ, the app's chart renders differently on the cluster; NetworkPolicy"
            " app-hello-web/env-need-files: selects {'app': 'notes'} on http, and Service app-notes/notes selects {'app': 'notes-v2'} on"
            " http; run jarvis render, and if they still differ, the app's chart renders differently on the cluster"), None,
                     id="provider-selector-changed"),
        pytest.param(lambda c: c.policies[-1]["spec"]["egress"][0]["ports"][0].update(port=8080), (
            "NetworkPolicy app-hello-web/env-need-files: selects {'app': 'notes'} on 8080, and Service app-notes/notes selects"
            " {'app': 'notes'} on http; run jarvis render, and if they still differ, the app's chart renders differently on the cluster"),
                     None, id="need-target-differs"),
        pytest.param(lambda c: c.policies[-2]["spec"].update(podSelector={}), (
            "NetworkPolicy app-notes/lan-http: selects {} on http, and Service app-notes/notes selects {'app': 'notes'} on http; run"
            " jarvis render, and if they still differ, the app's chart renders differently on the cluster"), None, id="lan-allow-differs"),
        pytest.param(lambda c: c.services[0]["spec"]["ports"][0].update(port=81), "; ".join(
            f"{where}: copied from app-notes/notes:80/TCP, where the cluster has Service notes has no port 80/TCP"
            for where in ("Service app-notes/lan-http", "NetworkPolicy app-notes/lan-http", "NetworkPolicy app-hello-web/env-need-files")),
                     None, id="provider-port-gone"),
        pytest.param(lambda c: c.services.append(_item("Service", "app-notes", "notes-admin", spec={"type": "ClusterIP"}, metadata={
            "namespace": "app-notes", "name": "notes-admin", "annotations": {"hosting.jarvis.io/copied-from": "x"}})), None, None,
                     id="tenant-service-annotation-not-read"),
        pytest.param(lambda c: c.services[-1].pop("status"), None,
                     "Service app-notes/lan-http has no address yet: ServiceLB places port 8443/TCP once no other LoadBalancer holds it",
                     id="loadbalancer-without-address"),
    ],
)  # fmt: skip
def test_each_copy_selects_what_its_service_does_and_each_loadbalancer_gets_an_address(seed, error: str | None, warning: str | None) -> None:
    """Rule: a LoadBalancer or allow the render copied from a named port's Service fails once it no longer selects what the
    live Service does, on its target port, naming both; a LoadBalancer with no address yet warns; a Service or allow with
    no copy is not read."""
    cluster = Cluster()
    _copies(cluster)
    seed(cluster)
    if error is None and warning is None:
        check_copies(cluster.kubectl)
        return
    with pytest.raises(CheckError if error else CheckWarning) as raised:
        check_copies(cluster.kubectl)
    assert str(raised.value) == (error or warning)
