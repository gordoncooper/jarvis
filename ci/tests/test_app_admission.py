"""Hosted-app admission offline: core/feature/app-hosting/policies, with namespaces rendered from core/feature/app-hosting/app, and the app check (jarvis/features/app_hosting/app_file.py)."""

from __future__ import annotations

import copy
import datetime
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import sample
import yaml

from jarvis.checks import flux_build
from jarvis.checks.rendered import policies
from jarvis.features.app_hosting.app_file import check_folder, mutated, objects, stand_in_crd, userinfo
from jarvis.features.app_hosting.render import GPU_TEMPLATE
from support import (
    BOTH_FAIL,
    FILE_FAILS,
    GRANT_FAILS,
    NO_HOST,
    PASS,
    POLICIES,
    REPO_ROOT,
    SUFFIX,
    app_deploy,
    app_doc,
    app_job,
    app_mutated,
    app_pod,
    app_route,
    app_wiring,
    flux_built,
    hook_in_linked_worktree,
    hosting_mutated,
    kyverno_generated,
    network_hold,
    run_admission,
    sample_root,
    yaml_docs,
)

APPS = REPO_ROOT / "ci" / "tests" / "fixtures" / "app-hosting" / "apps"
TENANT = "system:serviceaccount:flux-system:app-{app}"
VOLSYNC = "system:serviceaccount:volsync:volsync"
JOB_CONTROLLER = "system:serviceaccount:kube-system:job-controller"
_POD_SECURITY = {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}}
_PRIVILEGED = {"containers": [{"name": "c", "image": "x", "securityContext": {"privileged": True, "runAsUser": 0}}],
               "securityContext": {}}
_SKIP = {"app-file": "skip", "app-grants": "skip"}


def _object(kind: str, name: str, app: str, api: str = "v1", **spec: object) -> dict:
    return {"apiVersion": api, "kind": kind, "metadata": {"name": name, "namespace": f"app-{app}"}, "spec": spec}


def _annotated(doc: dict, key: str, value: object) -> dict:
    doc["metadata"]["annotations"] = {key: value}
    return doc


def _pvc(name: str, app: str, *, unbacked: bool = False) -> dict:
    doc = _object("PersistentVolumeClaim", name, app, accessModes=["ReadWriteOnce"], resources={"requests": {"storage": "1Gi"}})
    if unbacked:
        doc["metadata"]["annotations"] = {"backup": "none"}
    return doc


def _container(**security: object) -> dict:
    """A Pod Security restricted container, security's keys set in its securityContext."""
    return {"name": "c", "image": "x", "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}, **security}}


def _workload(kind: str, name: str, app: str, **pod: object) -> dict:
    """A Deployment, StatefulSet, Job or CronJob in app's namespace whose pod is app_pod's but for network-hold, pod's keys set."""
    template = {"spec": app_pod("t", app, **{"initContainers": None, **pod})["spec"]}
    spec = {"schedule": "0 0 * * *", "jobTemplate": {"spec": {"template": template}}} if kind == "CronJob" else {"template": template}
    api = "batch/v1" if kind in ("Job", "CronJob") else "apps/v1"
    return {"apiVersion": api, "kind": kind, "metadata": {"name": name, "namespace": f"app-{app}"}, "spec": spec}


ENV = {
    "web-demo": (app_doc(APPS, "web-demo"), []),
    "notes": (app_doc(APPS, "notes"), []),
    "photos": (app_doc(APPS, "photos"), ["host-path"]),
    "granted": (app_doc(APPS, "granted", risky={"privileged": True}), ["privileged"]),
    "ungranted": (app_doc(APPS, "ungranted", risky={"privileged": True}), []),
    "lan": (app_doc(APPS, "lan", network={"ports": [{"name": "https", "service": "lan", "port": 8443, "protocol": "TCP"}]}),
            ["lan-port https 8443"]),
    "model": (app_doc(APPS, "model", gpu={"memory": "16G"}), ["gpu"]),
    "anycard": (app_doc(APPS, "anycard", gpu={}), ["gpu"]),
    "placed": (app_doc(APPS, "placed", gpu={"memory": "8G"}), ["gpu 16G node3"]),
    "hostnet": (app_doc(APPS, "hostnet", risky={"hostNetwork": True}), ["host-network"]),
}


def test_sample_apps_pass_admission(tmp_path: Path) -> None:
    """The sample apps are refused once app-priority sets their class, or their workloads are admitted without it."""
    docs = [doc for app in ("web-demo", "notes", "photos") for doc in app_deploy(APPS, app) if doc["kind"] != "HTTPRoute"]
    run_admission(tmp_path, ENV, "samples", None, [(doc, PASS) for doc in app_mutated(ENV, docs)])
    run_admission(tmp_path, ENV, "unmutated", None, [(doc, FILE_FAILS) for doc in docs if doc["kind"] == "Deployment"])


def test_pod_baseline_refuses_risky_items_without_a_grant(tmp_path: Path) -> None:
    """An app runs a risky pod item (privileged, root, hostPath, host network, ports, PID or IPC) without the file and the env's line."""
    privileged = [{"name": "c", "image": "x", "securityContext": {"privileged": True}}]
    cases = [
        (app_pod("restricted", "web-demo"), PASS),
        (app_pod("privileged", "web-demo", containers=[_container(privileged=True)]), BOTH_FAIL),
        (app_pod("root", "web-demo", securityContext={"seccompProfile": {"type": "RuntimeDefault"}}), BOTH_FAIL),
        (app_pod("uid-zero", "web-demo", securityContext={**_POD_SECURITY, "runAsUser": 0}), BOTH_FAIL),
        (app_pod("container-uid-zero", "web-demo", containers=[_container(runAsUser=0)]), BOTH_FAIL),
        (app_pod("container-root", "web-demo", containers=[_container(runAsNonRoot=False)]), BOTH_FAIL),
        (app_pod("host-path", "web-demo", volumes=[{"name": "h", "hostPath": {"path": "/srv"}}]), BOTH_FAIL),
        (app_pod("host-network", "web-demo", hostNetwork=True), BOTH_FAIL),
        (app_pod("host-pid", "web-demo", hostPID=True), BOTH_FAIL),
        (app_pod("host-ipc", "web-demo", hostIPC=True), BOTH_FAIL),
        (app_pod("host-port", "web-demo", containers=[{**_container(), "ports": [{"containerPort": 80, "hostPort": 80}]}]), BOTH_FAIL),
        (app_pod("capability", "web-demo", containers=[_container(capabilities={"drop": ["ALL"], "add": ["SYS_ADMIN"]})]), BOTH_FAIL),
        (app_pod("no-security-context", "web-demo", containers=[{"name": "c", "image": "x"}]), BOTH_FAIL),
        (app_pod("escalation-unset", "web-demo", containers=[{"name": "c", "image": "x", "securityContext": {"capabilities": {"drop": ["ALL"]}}}]), BOTH_FAIL),
        (app_pod("escalation-allowed", "web-demo", containers=[_container(allowPrivilegeEscalation=True)]), BOTH_FAIL),
        (app_pod("unconfined", "web-demo", securityContext={**_POD_SECURITY, "seccompProfile": {"type": "Unconfined"}},
                 containers=[_container(seccompProfile={"type": "RuntimeDefault"})]), BOTH_FAIL),
        (app_pod("sysctls", "web-demo", securityContext={**_POD_SECURITY, "sysctls": [{"name": "net.core.somaxconn", "value": "1024"}]}), BOTH_FAIL),
        (app_pod("nfs", "web-demo", volumes=[{"name": "n", "nfs": {"server": "nfs.example", "path": "/"}}]), FILE_FAILS),
        (app_pod("volumes-ok", "web-demo", volumes=[{"name": "e", "emptyDir": {}}, {"name": "c", "configMap": {"name": "x"}}]), PASS),
        (app_pod("granted-privileged", "granted", containers=privileged), PASS),
        (app_pod("granted-privileged-as-root", "granted", containers=_PRIVILEGED["containers"]), BOTH_FAIL),
        (app_pod("ungranted-privileged", "ungranted", containers=privileged), GRANT_FAILS),
        *((_workload(kind, f"ungranted-{kind.lower()}", "ungranted", containers=privileged), GRANT_FAILS)
          for kind in ("Deployment", "StatefulSet", "Job", "CronJob")),
        (app_pod("photos-privileged", "photos", containers=privileged), BOTH_FAIL),
        (app_job("tenant-job", "web-demo", containers=[_container(privileged=True)]), BOTH_FAIL),
    ]
    run_admission(tmp_path, ENV, "baseline", None, cases)


def test_pod_security_restricted_beyond_the_baseline_needs_privileged(tmp_path: Path) -> None:
    """An app goes beyond Pod Security restricted without both privileged lines."""
    cases = [
        (app_pod("bind-service", "web-demo", containers=[_container(capabilities={"drop": ["ALL"], "add": ["NET_BIND_SERVICE"]})]), PASS),
        (app_pod("container-seccomp", "web-demo", securityContext={"runAsNonRoot": True},
                 containers=[_container(seccompProfile={"type": "Localhost", "localhostProfile": "p.json"})]), PASS),
        (app_pod("pod-seccomp-localhost", "web-demo", securityContext={"runAsNonRoot": True, "seccompProfile": {"type": "Localhost", "localhostProfile": "p.json"}}), PASS),
        (app_pod("selinux-container-type", "web-demo", containers=[_container(seLinuxOptions={"type": "container_init_t"})]), PASS),
        (app_pod("no-drop-all", "web-demo", containers=[_container(capabilities={"drop": ["NET_RAW"]})]), BOTH_FAIL),
        (app_pod("no-drop", "web-demo", containers=[_container(capabilities={})]), BOTH_FAIL),
        (app_pod("no-capabilities", "web-demo", containers=[{"name": "c", "image": "x", "securityContext": {"allowPrivilegeEscalation": False}}]), BOTH_FAIL),
        (app_pod("no-seccomp", "web-demo", securityContext={"runAsNonRoot": True}), BOTH_FAIL),
        (app_pod("one-container-unconfined", "web-demo", containers=[_container(), _container(seccompProfile={"type": "Unconfined"})]), BOTH_FAIL),
        (app_pod("init-container-escalation", "web-demo", initContainers=[_container(allowPrivilegeEscalation=True)]), BOTH_FAIL),
        (app_pod("proc-unmasked", "web-demo", containers=[_container(procMount="Unmasked")]), BOTH_FAIL),
        (app_pod("apparmor-unconfined", "web-demo", containers=[_container(appArmorProfile={"type": "Unconfined"})]), BOTH_FAIL),
        (app_pod("pod-apparmor-unconfined", "web-demo", securityContext={**_POD_SECURITY, "appArmorProfile": {"type": "Unconfined"}}), BOTH_FAIL),
        (app_pod("selinux-user", "web-demo", securityContext={**_POD_SECURITY, "seLinuxOptions": {"user": "system_u"}}), BOTH_FAIL),
        (app_pod("selinux-role", "web-demo", containers=[_container(seLinuxOptions={"role": "system_r"})]), BOTH_FAIL),
        (app_pod("selinux-type", "web-demo", containers=[_container(seLinuxOptions={"type": "spc_t"})]), BOTH_FAIL),
        (app_pod("no-drop-granted", "granted", containers=[_container(capabilities={})]), PASS),
    ]
    for name, profile, expected in (("apparmor-unconfined-annotation", "unconfined", BOTH_FAIL),
                                    ("apparmor-other-annotation", "other", BOTH_FAIL),
                                    ("apparmor-runtime-default-annotation", "runtime/default", PASS),
                                    ("apparmor-localhost-annotation", "localhost/p", PASS)):
        cases.append((_annotated(app_pod(name, "web-demo"), "container.apparmor.security.beta.kubernetes.io/c", profile), expected))
    run_admission(tmp_path, ENV, "restricted", None, cases)


def test_app_containers_reserve_their_memory_limit(tmp_path: Path) -> None:
    """An app container can use more memory than the scheduler set aside for it."""
    def sized(name: str, resources: dict) -> dict:
        return app_pod(name, "web-demo", containers=[{**_container(), "resources": resources}])

    run_admission(tmp_path, ENV, "memory", None, [
        (sized("equal", {"requests": {"memory": "128Mi"}, "limits": {"memory": "0.125Gi"}}), PASS),
        (sized("limit-only", {"limits": {"memory": "128Mi"}}), PASS),
        (sized("under-limit", {"requests": {"memory": "64Mi"}, "limits": {"memory": "128Mi"}}), FILE_FAILS),
    ])


def _classed(doc: dict) -> dict:
    """doc with its pod at class hosted-app, as app-priority leaves it."""
    doc = copy.deepcopy(doc)
    template = doc["spec"]["jobTemplate"]["spec"]["template"] if doc["kind"] == "CronJob" else doc["spec"]["template"]
    template["spec"]["priorityClassName"] = "hosted-app"
    return doc


def test_app_pods_run_at_the_hosted_app_class_only(tmp_path: Path) -> None:
    """A tenant workload runs at a class other than hosted-app, or app-priority rewrites VolSync's movers or a namespace outside app hosting."""
    deployment = next(doc for doc in app_deploy(APPS, "web-demo") if doc["kind"] == "Deployment")
    deployment["spec"]["template"]["spec"]["priorityClassName"] = "system-cluster-critical"
    workloads = [deployment, *(_workload(kind, name, "web-demo", priorityClassName=None)
                               for kind, name in (("StatefulSet", "db"), ("Job", "migrate"), ("CronJob", "nightly")))]
    classed = app_mutated(ENV, workloads, user=TENANT.format(app="web-demo"))
    assert classed == [_classed(doc) for doc in workloads]
    mover = app_job("volsync-src-data", "notes", priorityClassName=None)
    assert app_mutated(ENV, [mover], user=VOLSYNC) == [mover]
    by_hand = _workload("Job", "migrate", "by-hand", priorityClassName=None)
    unlabelled = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "app-by-hand", "labels": {}}}
    assert mutated([by_hand], TENANT.format(app="by-hand"), ("app-priority",), (unlabelled,)) == ([by_hand], "")
    for doc in workloads:
        doc["metadata"]["name"] += "-unmutated"
    run_admission(tmp_path, ENV, "priority", None, [
        *((doc, PASS) for doc in classed), *((doc, FILE_FAILS) for doc in workloads),
        (app_pod("other-class", "web-demo", priorityClassName="high"), FILE_FAILS),
        (app_pod("no-class", "web-demo", priorityClassName=None), FILE_FAILS),
    ])


def _reading(secret: str, form: str) -> dict:
    """The pod keys that read Secret secret in one of the forms a pod can name a Secret."""
    container = _container()
    volume = {"secret": {"name": "v", "secret": {"secretName": secret}},
              "projected": {"name": "v", "projected": {"sources": [{"configMap": {"name": "x"}}, {"secret": {"name": secret}}]}},
              "csi": {"name": "v", "csi": {"driver": "csi.example", "nodePublishSecretRef": {"name": secret}}}}.get(form)
    if form == "secretKeyRef":
        container["env"] = [{"name": "A", "value": "a"}, {"name": "B", "valueFrom": {"secretKeyRef": {"name": secret, "key": "k"}}}]
    if form == "envFrom":
        container["envFrom"] = [{"configMapRef": {"name": "x"}}, {"secretRef": {"name": secret}}]
    return {"containers": [container], **({"volumes": [volume]} if volume else {})}


_FORMS = ("secret", "projected", "csi", "secretKeyRef", "envFrom")


def test_app_pods_keep_out_of_their_backups(tmp_path: Path) -> None:
    """An app's pod or workload reads a declared volume's backup credential in any form, or wears the movers' label; or an unrelated restic- Secret is refused."""
    mover = {"labels": {"app.kubernetes.io/created-by": "volsync"}}
    run_admission(tmp_path, ENV, "backups", None, [
        *((app_pod(f"reads-{form.lower()}", "notes", **_reading("restic-data", form)), FILE_FAILS) for form in _FORMS),
        (_workload("Deployment", "reads-in-template", "notes", **_reading("restic-cache", "envFrom")), FILE_FAILS),
        (_workload("CronJob", "reads-in-job", "notes", **_reading("restic-data", "secret")), FILE_FAILS),
        (app_pod("reads-set-claim", "notes", **_reading("restic-data-db-0", "secretKeyRef")), FILE_FAILS),
        (app_pod("own-restic-named", "notes", **_reading("restic-data-tool", "secretKeyRef")), PASS),
        (app_pod("reads-another-apps", "web-demo", **_reading("restic-data", "secret")), PASS),
        *((app_pod(f"own-{form.lower()}", "notes", **_reading("restic-offsite", form)), PASS) for form in _FORMS),
        ({**app_pod("labelled", "notes"), "metadata": {"name": "labelled", "namespace": "app-notes", **mover}}, FILE_FAILS),
        ({**(deployment := _workload("Deployment", "labelled-template", "notes")),
          "spec": {"template": {"metadata": mover, "spec": deployment["spec"]["template"]["spec"]}}}, FILE_FAILS),
        # A Job's pods are left to their Job, so its template carries the rule.
        ({**(job := _workload("Job", "labelled-job", "notes")), "spec": {"template": {**job["spec"]["template"], "metadata": mover}}},
         FILE_FAILS),
        ({**(cron := _workload("CronJob", "labelled-cronjob", "notes")), "spec": {**cron["spec"], "jobTemplate": {"spec": {"template": {
            **cron["spec"]["jobTemplate"]["spec"]["template"], "metadata": mover}}}}}, FILE_FAILS),
    ])


def test_each_new_app_pod_starts_in_cores_network_hold(tmp_path: Path) -> None:
    """A new app pod gets no network-hold, one an app ships stays or another init container goes, a mover, host-network pod or workload gets one; or app-file admits a pod without core's hold, unchanged and first."""
    hold = network_hold()
    fake = {**hold, "command": ["true"]}
    seed = {**_container(), "name": "seed"}
    plain, shipped = app_pod("plain", "notes", initContainers=None), app_pod("shipped", "notes", initContainers=[seed, fake])
    host = app_pod("host", "notes", initContainers=None, hostNetwork=True)
    mover = {**app_pod("mover", "notes", initContainers=None), "metadata": {"name": "mover", "namespace": "app-notes",
                                                                             "labels": {"app.kubernetes.io/created-by": "volsync"}}}
    deployment = _workload("Deployment", "web", "notes")
    held = hosting_mutated([plain, shipped, host, mover, deployment], ("app-network-hold",), ["app-notes"])
    assert [pod["spec"].get("initContainers") for pod in held] == [[hold], [hold, seed], None, None, None]
    assert held[4] == deployment
    assert hold["command"][-1] == "${cluster_dns_ip}" and hold["securityContext"]["runAsNonRoot"] is True
    # The namespace's quota needs every container's CPU request and memory limit, and LimitRanger runs before Kyverno adds the hold.
    assert {kind: set(values) for kind, values in hold["resources"].items()} == {"limits": {"memory"}, "requests": {"cpu", "memory"}}
    run_admission(tmp_path, ENV, "hold", None, [
        (app_pod("held", "notes"), PASS),
        (app_pod("held-with-own", "notes", initContainers=[hold, seed]), PASS),
        (app_pod("token-mounted", "notes", initContainers=[{**hold, "volumeMounts": [
            {"name": "kube-api-access-x", "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount"}]}]), PASS),
        (app_pod("unheld", "notes", initContainers=None), FILE_FAILS),
        (app_pod("host-unheld", "hostnet", initContainers=None, hostNetwork=True), PASS),
        (app_pod("held-second", "notes", initContainers=[seed, hold]), FILE_FAILS),
        *((app_pod(f"changed-{key}", "notes", initContainers=[{**hold, key: value}]), FILE_FAILS) for key, value in (
            ("command", ["true"]), ("image", "registry.example/y@sha256:" + "1" * 64), ("args", ["x"]),
            ("volumeMounts", [{"name": "lib", "mountPath": "/usr/local/lib"}]), ("restartPolicy", "Always"),
            ("env", [{"name": "LD_PRELOAD", "value": "/x.so"}]), ("envFrom", [{"configMapRef": {"name": "x"}}]))),
        (deployment, PASS),
    ])


@pytest.mark.parametrize(
    ("listening", "result"),
    [
        pytest.param((53,), (0, ""), id="policies-in"),
        pytest.param((53, 9153), (1, "network-hold: the pod's network policies did not arrive within 60 s (kube-dns's 9153 still answers)"),
                     id="policies-late"),
        pytest.param((), (1, "network-hold: cluster DNS did not answer on 53 within 60 s"), id="dns-down"),
    ],
)  # fmt: skip
def test_network_hold_waits_for_its_policies_and_says_what_failed(listening: tuple[int, ...], result: tuple[int, str]) -> None:
    """The hold lets a pod start while kube-dns's metrics port still answers, or blames the policies when cluster DNS is down."""
    script = network_hold()["command"][3].replace("+ 60", "+ 1")
    servers = {port: socket.create_server(("127.0.0.1", 0)) for port in (53, 9153)}
    for port, server in servers.items():
        script = script.replace(f"answers({port})", f"answers({server.getsockname()[1]})")
        if port not in listening:
            server.close()
    run = subprocess.run([sys.executable, "-I", "-c", script, "127.0.0.1"], capture_output=True, text=True, timeout=30, check=False)
    for server in servers.values():
        server.close()
    assert (run.returncode, run.stderr.strip()) == result


def _gpu_container(**resources: object) -> dict:
    return {**_container(), "name": "gpu", "resources": resources}


def test_a_gpu_comes_only_through_cores_claim_and_the_envs_grant(tmp_path: Path) -> None:
    """A container keeps nvidia.com/gpu or names a device class's own resource, or a pod holds a claim the env doesn't grant, or off the node it names."""
    claim: dict = {"resourceClaims": [{"name": "gpu", "resourceClaimTemplateName": GPU_TEMPLATE}]}
    claimed: dict = {"containers": [_gpu_container(claims=[{"name": "gpu"}])], **claim}
    run_admission(tmp_path, ENV, "gpu", None, [
        (app_pod("claimed", "model", containers=[_gpu_container(claims=[{"name": "gpu"}])], **claim), PASS),
        (app_pod("on-its-node", "placed", nodeSelector={"kubernetes.io/hostname": "node3"}, **claimed), PASS),
        (app_pod("on-another-node", "placed", nodeSelector={"kubernetes.io/hostname": "node1"}, **claimed), GRANT_FAILS),
        (app_pod("on-any-node", "placed", **claimed), GRANT_FAILS),
        (app_pod("unclaimed-anywhere", "placed"), PASS),
        (app_pod("claimed-ungranted", "web-demo", containers=[_gpu_container(claims=[{"name": "gpu"}])], **claim), GRANT_FAILS),
        (app_pod("marker-left", "model", containers=[_gpu_container(limits={"nvidia.com/gpu": "1"})]), FILE_FAILS),
        (app_pod("marker-unasked", "web-demo", containers=[_gpu_container(requests={"nvidia.com/gpu": "1"})]), FILE_FAILS),
        (app_pod("device-class", "model", containers=[_gpu_container(limits={"deviceclass.resource.kubernetes.io/gpu.nvidia.com": "1"})]),
         FILE_FAILS),
        (app_pod("init-marker", "model", initContainers=[_gpu_container(limits={"nvidia.com/gpu": "1"})]), FILE_FAILS),
    ])


def _claimed(doc: dict, template: str) -> dict:
    """doc as app-gpu leaves it: its gpu container's nvidia.com/gpu its claim from template, and the dedicated taint tolerated."""
    doc = copy.deepcopy(doc)
    pod = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"] if doc["kind"] == "CronJob" else doc["spec"]["template"]["spec"]
    resources = pod["containers"][1]["resources"]
    for kind in ("limits", "requests"):
        resources.get(kind, {}).pop("nvidia.com/gpu", None)
    resources["claims"] = [{"name": "gpu"}]
    pod["resourceClaims"] = [{"name": "gpu", "resourceClaimTemplateName": template}]
    pod["tolerations"] = [*pod.get("tolerations", []), {"key": "node-role.jarvis.io/dedicated", "operator": "Exists", "effect": "NoSchedule"}]
    return doc


def test_app_gpu_turns_the_marker_into_cores_claim(tmp_path: Path) -> None:
    """app-gpu leaves nvidia.com/gpu: 1 on a GPU app's workload, names another template, keeps it off a gpu-only node or the env's node for it, or changes it twice, or rewrites an app with no ask, an ask for two, or VolSync's mover."""
    marked = {"containers": [_container(), _gpu_container(limits={"nvidia.com/gpu": "1", "memory": "64Mi"}, requests={"nvidia.com/gpu": 1})],
              "tolerations": [{"key": "example.org/spot", "operator": "Exists"}]}
    workloads = [_workload(kind, kind.lower(), "model", **marked) for kind in ("Deployment", "StatefulSet", "Job", "CronJob")]
    model, anycard, web, placed = ({app: ENV[app]} for app in ("model", "anycard", "web-demo", "placed"))
    claimed = app_mutated(model, workloads, names=("app-gpu",))
    assert claimed == [_claimed(doc, GPU_TEMPLATE) for doc in workloads]
    pinned = [_workload("Deployment", "pinned", "placed", **marked), _workload("Job", "job", "placed", nodeSelector={"disk": "ssd"}, **marked)]
    expected = [_claimed(doc, GPU_TEMPLATE) for doc in pinned]
    expected[0]["spec"]["template"]["spec"]["nodeSelector"] = {"kubernetes.io/hostname": "node3"}
    expected[1]["spec"]["template"]["spec"]["nodeSelector"] = {"disk": "ssd", "kubernetes.io/hostname": "node3"}
    assert app_mutated(placed, pinned, names=("app-gpu",)) == expected
    # A chart's upgrade puts its ask back on a workload app-gpu has changed: the same claim, toleration and nothing else.
    again = copy.deepcopy(claimed[0])
    again["spec"]["template"]["spec"]["containers"][1]["resources"]["limits"]["nvidia.com/gpu"] = "1"
    assert app_mutated(model, [again], names=("app-gpu",)) == [claimed[0]]
    any_card = _workload("Deployment", "any", "anycard", **marked)
    assert app_mutated(anycard, [any_card], names=("app-gpu",)) == [_claimed(any_card, GPU_TEMPLATE)]
    two = _workload("Deployment", "two", "model", containers=[_gpu_container(limits={"nvidia.com/gpu": "2"})])
    unasked, plain = _workload("Deployment", "web", "web-demo", **marked), _workload("Deployment", "plain", "model")
    assert app_mutated(model, [two, plain], names=("app-gpu",)) == [two, plain]
    assert app_mutated(web, [unasked], names=("app-gpu",)) == [unasked]
    mover = _workload("Job", "volsync-src-data", "model", **marked)
    assert app_mutated(model, [mover], VOLSYNC, ("app-gpu",)) == [mover]


def test_claims_bind_only_to_what_the_cluster_provisions(tmp_path: Path) -> None:
    """A tenant claim binds a volume of its choosing, or the volume binder's or VolSync's own claims are refused."""
    def claim(name: str, **spec: object) -> dict:
        doc = _pvc(name, "notes")
        doc["spec"].update(spec)
        return doc

    def statefulset(name: str, spec: dict) -> dict:
        doc = _workload("StatefulSet", name, "notes")
        doc["spec"]["volumeClaimTemplates"] = [{"metadata": {"name": "data"}, "spec": spec}]
        return doc

    # kyverno test reads each case as a CREATE; claim names stand in for the declared volume.
    notes = app_doc(APPS, "notes")
    notes["spec"]["volumes"] += [{"name": case, "backup": True} for case in ("volume-name", "data-source", "data-source-ref")]
    env = {**ENV, "notes": (notes, [])}
    run_admission(tmp_path, env, "claims", TENANT.format(app="notes"), [
        (claim("data"), PASS),
        (statefulset("sts-clean", {}), PASS),
        (claim("volume-name", volumeName="pv-other"), FILE_FAILS),
        (claim("data-source", dataSource={"kind": "PersistentVolumeClaim", "name": "data"}), FILE_FAILS),
        (claim("data-source-ref", dataSourceRef={"kind": "PersistentVolumeClaim", "name": "data"}), FILE_FAILS),
        (statefulset("sts-volume-name", {"volumeName": "pv-other"}), FILE_FAILS),
        (statefulset("sts-data-source", {"dataSource": {"kind": "PersistentVolumeClaim", "name": "data"}}), FILE_FAILS),
    ])
    # kyverno's CLI sends no oldObject, so a tenant re-applying the bound claim is proven only live.
    run_admission(tmp_path, env, "binder", "system:serviceaccount:kube-system:persistent-volume-binder",
                  [(claim("volume-name", volumeName="pv-1"), PASS)])
    restored = claim("volsync-data-dst", dataSourceRef={"kind": "ReplicationDestination", "apiGroup": "volsync.backube", "name": "d"})
    run_admission(tmp_path, ENV, "volsync-claim", VOLSYNC, [(restored, _SKIP)])


def _forged(name: str, **metadata: object) -> dict:
    """A claim in app-notes naming a VolSync owner, as a tenant can forge one."""
    doc = _pvc(name, "notes")
    doc["metadata"].update(ownerReferences=[{"apiVersion": "volsync.backube/v1alpha1", "kind": "ReplicationSource", "name": "fake", "uid": "3"}], **metadata)
    return doc


_MOVER_JOB = app_job("volsync-src-data", "notes", **_PRIVILEGED)
_MOVER_POD = app_pod("volsync-src-data-x", "notes", owner_job=True, **_PRIVILEGED)
_CACHE = _pvc("volsync-data-cache", "notes")


@pytest.mark.parametrize(
    ("user", "cases"),
    [
        pytest.param(VOLSYNC, [(_MOVER_JOB, _SKIP), (_CACHE, _SKIP)], id="volsync"),
        pytest.param(JOB_CONTROLLER, [(_MOVER_POD, _SKIP)], id="job-controller"),
        pytest.param("system:serviceaccount:kube-system:statefulset-controller",
                     [(_pvc("data-db-0", "notes"), PASS), (_pvc("pgdata-db-0", "notes"), FILE_FAILS)], id="statefulset-controller"),
        pytest.param(TENANT.format(app="notes"), [
            (_MOVER_JOB, BOTH_FAIL), (_MOVER_POD, BOTH_FAIL), (_CACHE, FILE_FAILS), (_pvc("data-db-0", "notes"), FILE_FAILS),
            (_forged("forged-volsync"), FILE_FAILS), (_forged("forged-terminating", deletionTimestamp="2026-01-01T00:00:00Z"), FILE_FAILS),
            (_pvc("undeclared", "notes"), FILE_FAILS),
        ], id="tenant"),
    ],
)
def test_each_controller_carve_out_admits_its_controller_only(tmp_path: Path, user: str, cases: list) -> None:
    """A forged identity gets through a controller's carve-out."""
    run_admission(tmp_path, ENV, "carve-outs", user, cases)


def test_volumes_match_the_file_and_services_are_cluster_ip(tmp_path: Path) -> None:
    """An undeclared or unbacked PVC, or an app Service that isn't ClusterIP or claims a host, is admitted, or core's LoadBalancer is refused."""
    claims = _workload("StatefulSet", "db", "notes")
    claims["spec"]["volumeClaimTemplates"] = [{"metadata": {"name": "pgdata"}, "spec": {}}]
    run_admission(tmp_path, ENV, "volumes", None, [
        (_pvc("undeclared", "notes"), FILE_FAILS),
        (_pvc("cache", "notes"), FILE_FAILS),
        (_pvc("data", "notes", unbacked=True), FILE_FAILS),
        (claims, FILE_FAILS),
    ])
    lb = {"type": "LoadBalancer", "allocateLoadBalancerNodePorts": False, "ports": [{"port": 8443}], "selector": {"app": "x"}}
    plain = _object("Service", "plain", "lan", ports=[{"port": 80}])
    refused = {"app-tenant": "fail"}
    run_admission(tmp_path, ENV, "tenant-services", "system:serviceaccount:flux-system:app-lan", [
        (plain, {"app-tenant": "pass"}),
        (_object("Service", "headless", "lan", clusterIP="None", ports=[{"port": 80}]), {"app-tenant": "pass"}),
        (_object("Service", "lan-https", "lan", **lb), refused),
        (_object("Service", "nodeport", "lan", type="NodePort", ports=[{"port": 80}]), refused),
        (_object("Service", "external-name", "lan", type="ExternalName", externalName="db.example.org"), refused),
        (_object("Service", "external-ips", "lan", ports=[{"port": 80}], externalIPs=["192.0.2.1"]), refused),
        *((_annotated(_object("Service", name, "lan", ports=[{"port": 80}]), key, f"lan.apps.{SUFFIX}"), refused)
          for name, key in (("own-name", "coredns.io/hostname"), ("external-dns", "external-dns.alpha.kubernetes.io/hostname"),
                            ("external-dns-stable", "external-dns.kubernetes.io/hostname"))),
        (_annotated(_object("Service", "traefik-annotated", "lan", ports=[{"port": 80}]),
                    "traefik.ingress.kubernetes.io/service.serverstransport", "x"), refused),
    ])
    run_admission(tmp_path, ENV, "core-services", "system:serviceaccount:flux-system:flux-platform", [
        (_annotated(_object("Service", "lan-https", "lan", **lb), "coredns.io/hostname", f"lan.apps.{SUFFIX}"),
         {"app-tenant": "skip", **PASS})])


_SHIPS_ONLY = ("an app ships only ConfigMaps, Secrets, Services, PVCs, Deployments, StatefulSets, Jobs, CronJobs, HTTPRoutes,"
               " PodDisruptionBudgets, HorizontalPodAutoscalers and its App")


def _apply(resource: dict, policy: str, inputs: dict[str, list[dict]]) -> list[str]:
    """kyverno apply of policy and its binding to resource, with inputs (by flag): its JSON report's refusals."""
    return policies([resource], [doc for doc in yaml_docs(POLICIES / "admission.yaml") if doc["metadata"]["name"] == policy], inputs)


def test_an_app_cannot_write_its_own_grants_or_leave_its_namespace(tmp_path: Path) -> None:
    """An app writes a kind it doesn't ship, a Namespace, or outside app-<name> (a grants ConfigMap in flux-system among them), or a grants ConfigMap in its own namespace grants it something."""
    tenant = TENANT.format(app="web-demo")
    local = {"apiVersion": "v1", "kind": "ConfigMap",
             "metadata": {"name": "app-web-demo-grants", "namespace": "app-web-demo"}, "data": {"privileged": "true"}}
    forged = {**local, "metadata": {"name": "forged-grants", "namespace": "flux-system"}}
    network = _object("NetworkPolicy", "allow-all", "web-demo", "networking.k8s.io/v1", podSelector={})
    other = _object("ConfigMap", "elsewhere", "notes")
    own_namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "app-web-demo", "namespace": "app-web-demo"}}
    tenant_ok, tenant_fails = {"app-tenant": "pass"}, {"app-tenant": "fail"}
    run_admission(tmp_path, ENV, "tenant", tenant, [
        (local, tenant_ok), *((doc, tenant_fails) for doc in (forged, network, other, own_namespace)),
        (app_pod("privileged-after-forging", "web-demo", **_PRIVILEGED), BOTH_FAIL),
    ])
    # A Traefik route would claim any host.
    route = _object("IngressRoute", "steal", "web-demo", "traefik.io/v1alpha1", routes=[])
    inputs = {"--userinfo": [userinfo(tenant)], "--crd-paths": [stand_in_crd("traefik.io", "v1alpha1", "IngressRoute")]}
    assert _apply(route, "app-tenant", inputs) == [f"app-tenant: app-web-demo/IngressRoute/steal: {_SHIPS_ONLY}"]


def test_app_namespaces_and_apps_keep_their_names(tmp_path: Path) -> None:
    """A namespace other than app-<name> carries hosting.jarvis.io/app, or an App lives outside its own namespace."""
    def namespace(name: str, label: str | None) -> dict:
        labels = {"hosting.jarvis.io/app": label} if label else {}
        return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "labels": labels}}

    ok, fails = {"app-identity": "pass"}, {"app-identity": "fail"}
    run_admission(tmp_path, ENV, "identity", None, [
        (namespace("app-x", "x"), ok), (namespace("app-y", None), fails), (namespace("app-z", "other"), fails),
        (namespace("monitoring", "monitoring"), fails), (namespace("monitoring-2", None), ok),
    ])
    # kyverno test cannot map a custom kind; kyverno apply reads the CRD.
    wrong = app_doc(APPS, "notes")
    wrong["metadata"]["name"] = "photos"
    crd = {"--crd-paths": yaml_docs(REPO_ROOT / "core" / "feature" / "app-hosting" / "crd" / "app-crd.yaml")}
    assert _apply(app_doc(APPS, "idcheck"), "app-identity", crd) == []
    assert _apply(wrong, "app-identity", crd) == [
        "app-identity: app-notes/App/photos: an App lives in its own namespace app-<name> and is named <name>"]


def test_app_check_holds_a_charts_variables_to_the_apps_own(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """A chart's values read a variable no deploy/ app may, even one the process holds, or a failure doesn't say each policy reports its first refusal."""
    from jarvis.features.app_hosting import check

    monkeypatch.setenv("github_token", "leaked")
    folder = tmp_path / "wiki"
    folder.mkdir()
    chart = {"url": "oci://example.invalid/wiki", "version": "1.0.0", "values": {"token": "${github_token}", "literal": "$${HOME}"}}
    (folder / "app.yaml").write_text(yaml.safe_dump({"apiVersion": "hosting.jarvis.io/v1", "kind": "App", "metadata": {"name": "wiki"},
                                                     "spec": {"volumes": [], "chart": chart}}), encoding="utf-8")
    assert check.main([str(folder)]) == 1
    ran, *said = capsys.readouterr().out.splitlines()
    assert ran.startswith("app check: core ")
    assert said == [
        "FAIL wiki",
        '  wiki chart 1.0.0: chart values: ✗ variable not set (strict mode): "github_token"; an app\'s chart reads only the variables a deploy/'
        " app may, and writes a literal $${x}",
        "app check: each policy reports its first refusal per object; fix it and run again for the next"]


@pytest.mark.parametrize(("network", "seen"), [(None, "https://lan-demo.apps.env.invalid:1/"), ({"lan_port_http": "18080"},
                                                 "https://lan-demo.apps.env.invalid:18080/")], ids=["stand-ins", "the-envs"])
def test_a_charts_values_and_the_envs_read_the_apps_variables(tmp_path: Path, network: dict | None, seen: str) -> None:
    """A chart's values, or the env's for it, can't read ${app_host} or a named port's ${lan_port_<port>}, which a deploy/ app may."""
    folder = shutil.copytree(sample.FIXTURE_APPS_REPO / "lan-demo", tmp_path / "lan-demo")
    app = yaml.safe_load((folder / "app.yaml").read_text(encoding="utf-8"))
    app["spec"]["chart"]["values"]["controllers"]["lan-demo"]["containers"]["whoami"]["env"] = {"APP_URL": "https://${app_host}:${lan_port_http}/"}
    (folder / "app.yaml").write_text(yaml.safe_dump(app, sort_keys=False), encoding="utf-8")
    env_values = {"controllers": {"lan-demo": {"containers": {"whoami": {"env": {"APP_HOST": "${app_host}"}}}}}}
    assert check_folder(folder, env_values, network=network) == []
    (deployment,) = [doc for doc in objects(folder, env_values, None, network or {"lan_port_http": "1"}) if doc["kind"] == "Deployment"]
    assert {each["name"]: each["value"] for each in deployment["spec"]["template"]["spec"]["containers"][0]["env"]} == {
        "APP_URL": seen, "APP_HOST": "lan-demo.apps.env.invalid"}


@pytest.mark.parametrize("app", ["web-demo", "notes", "photos"])
def test_app_check_passes_the_sample_apps(app: str) -> None:
    """jarvis app check refuses a sample app folder."""
    assert check_folder(APPS / app) == []


def _folder(tmp_path: Path, app: str, doc: dict) -> Path:
    """app's file and only doc in deploy/, as its author writes it: no namespace, its own route at ${app_host}."""
    folder = tmp_path / app
    (folder / "deploy").mkdir(parents=True)
    shutil.copy(APPS / app / "app.yaml", folder)
    doc = copy.deepcopy(doc)
    del doc["metadata"]["namespace"]
    if doc["kind"] == "HTTPRoute":
        doc["spec"]["hostnames"] = ["${app_host}" if host == f"{app}.apps.{SUFFIX}" else host for host in doc["spec"]["hostnames"]]
    (folder / "deploy" / "objects.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return folder


_ASKS_PRIVILEGED = ("grant: anything beyond Pod Security restricted (privileged mode, host PID or IPC, sysctls, allowPrivilegeEscalation"
                    " not false, capabilities not dropping ALL or adding more than NET_BIND_SERVICE, a seccomp profile not RuntimeDefault"
                    " or Localhost, procMount Unmasked, AppArmor unconfined, SELinux options beyond a container type) needs the app file's"
                    " risky.privileged")
_CLUSTER_IP = ("an app's Services are ClusterIP (headless included), with no externalIPs: no LoadBalancer, NodePort or"
               " ExternalName; the env places a named port on the LAN, and core makes its LoadBalancer")


@pytest.mark.parametrize(
    ("app", "doc", "problem"),
    [
        pytest.param("web-demo", app_job("j", "web-demo", **_PRIVILEGED), f"app-file: app-web-demo/Job/j: {_ASKS_PRIVILEGED}", id="privileged"),
        pytest.param("web-demo", _workload("Deployment", "d", "web-demo", containers=[{**_container(), "lifecycle": {"preStop": {"httpGet": {
            "path": "/", "port": 8080, "host": "10.0.0.1"}}}}]), f"app-file: app-web-demo/Deployment/d: {NO_HOST}", id="hook-host"),
        pytest.param("web-demo", _object("NetworkPolicy", "n", "web-demo", "networking.k8s.io/v1"),
                     f"app-tenant: app-web-demo/NetworkPolicy: {_SHIPS_ONLY}", id="networkpolicy"),
        pytest.param("web-demo", _object("Service", "s", "web-demo", type="NodePort", ports=[{"port": 80}]),
                     f"app-tenant: app-web-demo/Service/s: {_CLUSTER_IP}", id="nodeport"),
        pytest.param("web-demo", _annotated(_object("Service", "s", "web-demo", type="NodePort", ports=[{"port": 80}]), "since", datetime.date(2026, 1, 1)),
                     f"app-tenant: app-web-demo/Service/s: {_CLUSTER_IP}", id="dated-value"),
        pytest.param("notes", app_route("r", "notes", f"notes.apps.{SUFFIX}"),
                     "app-file: app-notes/HTTPRoute/r: an app ships an HTTPRoute only for a web entry marked ownRoute; core makes every"
                     " other entry's route", id="stray-route"),
        pytest.param("web-demo", _object("IngressRoute", "r", "web-demo", "traefik.io/v1alpha1"),
                     "Error: failed to apply policies on resource r (failed to map gvk to gvr traefik.io/v1alpha1, Kind=IngressRoute:"
                     ' no matches for kind "IngressRoute" in version "traefik.io/v1alpha1")', id="ingressroute"),
    ],
)
def test_app_check_refuses_what_admission_refuses(tmp_path: Path, app: str, doc: dict, problem: str) -> None:
    """The app check passes a folder that app-tenant or app-file would refuse, or one holding a kind the CLI cannot map."""
    assert check_folder(_folder(tmp_path, app, doc)) == [f"{app}/deploy: {problem}"]


def _web_demo(tmp_path: Path, network: dict, **edits: str) -> Path:
    """web-demo's folder with network over its file's, and each edit (old, new pairs as old=new) made to deploy/web.yaml."""
    folder = tmp_path / "web-demo"
    shutil.copytree(APPS / "web-demo", folder)
    app = yaml.safe_load((folder / "app.yaml").read_text(encoding="utf-8"))
    app["spec"]["network"].update(network)
    (folder / "app.yaml").write_text(yaml.safe_dump(app), encoding="utf-8")
    text = (folder / "deploy" / "web.yaml").read_text(encoding="utf-8")
    for old, new in edits.values():
        assert old in text, old
        text = text.replace(old, new, 1)
    (folder / "deploy" / "web.yaml").write_text(text, encoding="utf-8")
    return folder


_HTTP = {"name": "http", "service": "web", "port": 80, "protocol": "TCP"}
_NAMED = "metadata:\n  name: web\n"


@pytest.mark.parametrize(
    ("network", "edits", "problem"),
    [
        pytest.param({"ports": [_HTTP]}, {}, None, id="named-port-at-its-service"),
        pytest.param({"ports": [{**_HTTP, "port": 8080}]}, {}, "web-demo/deploy: named port http: Service web has no port 8080/TCP",
                     id="no-such-port"),
        pytest.param({"ports": [_HTTP]}, {"selector": ("  selector:\n    app: web\n  ports:", "  ports:")},
                     "web-demo/deploy: named port http: Service web has no selector", id="no-selector"),
        pytest.param({"needs": ["db"], "ports": [_HTTP]}, {"env": (_NAMED, _NAMED + "  annotations: {db: '${need_db}-${lan_port_http}'}\n")}, None,
                     id="reads-what-its-file-declares"),
        pytest.param({}, {"env": (_NAMED, _NAMED + "  annotations: {db: '${need_db}'}\n")},
                     "web-demo/deploy: flux build app-web-demo failed: ✗ var substitution failed for 'web': envsubst error:"
                     " variable substitution failed: variable not set (strict mode): \"need_db\"", id="reads-an-undeclared-need"),
        pytest.param({}, {"env": (_NAMED, _NAMED + "  annotations: {ssh: '${lan_port_ssh:=22}'}\n")}, None, id="reads-with-a-default"),
    ],
)  # fmt: skip
def test_app_check_holds_named_ports_and_variables_to_the_file(tmp_path: Path, network: dict, edits: dict, problem: str | None) -> None:
    """A named port without its Service, or a deploy/ variable the app file doesn't declare, passes the app check."""
    assert check_folder(_web_demo(tmp_path, network, **edits)) == ([problem] if problem else [])


# What each fetch's refusal says: Go's for the proxy that refuses HTTP, git's own for a transport GIT_ALLOW_PROTOCOL
# leaves out (taken from git, in its wording).
_NO_PROXY = "proxyconnect tcp: dial tcp 127.0.0.1:9: connect: connection refused"


def _git_refusal(url: str) -> str:
    return subprocess.run(["git", "ls-remote", url], env={**os.environ, "GIT_ALLOW_PROTOCOL": "none"},
                          capture_output=True, text=True, check=False).stderr.strip()  # fmt: skip


def _local_base(tmp_path: Path) -> str:
    """A git repository on this machine holding a base, named as kustomize names a remote one."""
    repo = tmp_path / "local-repo"
    (repo / "base").mkdir(parents=True)
    (repo / "base" / "kustomization.yaml").write_text("resources: []\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return f"file://{repo}//base?ref=main"


_KUSTOMIZE_FAILED = "web-demo/deploy: kustomize failed (it reads nothing remote, nor outside deploy/): "


@pytest.mark.parametrize(
    ("build", "failed"),
    [pytest.param(check_folder, _KUSTOMIZE_FAILED, id="app-check"),
     pytest.param(lambda folder: [flux_build.build(folder, _APP_KUSTOMIZATION, {})[1]], "flux build app failed: ", id="flux-build")],
)  # fmt: skip
@pytest.mark.parametrize(
    ("resource", "refusals"),
    [
        pytest.param(lambda _tmp: "https://example.invalid/remote.yaml", lambda _url: [_NO_PROXY], id="file-url"),
        pytest.param(lambda _tmp: "https://example.invalid/owner/repo//deploy?ref=v1",
                     lambda _url: [_NO_PROXY, _git_refusal("https://example.invalid/owner/repo")], id="git-repository"),
        pytest.param(_local_base, lambda url: [_git_refusal(url.split("//base")[0])], id="local-git-repository"),
    ],
)  # fmt: skip
def test_a_build_fetches_nothing_remote(tmp_path: Path, resource, refusals, build, failed: str) -> None:
    """The app check, or Flux's build in it, fetches a remote resource over HTTP or git."""
    folder = shutil.copytree(APPS / "web-demo", tmp_path / "web-demo")
    url = resource(tmp_path)
    (folder / "deploy" / "kustomization.yaml").write_text(f"resources:\n  - web.yaml\n  - {url}\n")
    (problem,) = build(folder)
    assert problem.startswith(failed), problem
    assert [refusal for refusal in refusals(url) if refusal not in problem] == [], problem


_APP_KUSTOMIZATION = {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization",
                      "metadata": {"name": "app", "namespace": "flux-system"}, "spec": {"path": "./deploy"}}  # fmt: skip


@pytest.mark.parametrize(
    ("build", "failed"),
    [
        pytest.param(check_folder, _KUSTOMIZE_FAILED, id="kustomize"),
        pytest.param(lambda folder: [flux_build.build(folder, _APP_KUSTOMIZATION, {})[1]], "flux build app failed: ", id="flux-build"),
    ],
)  # fmt: skip
def test_a_build_from_a_hook_in_a_linked_worktree_leaves_the_instance_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                 build, failed: str) -> None:
    """A build from a git hook in a linked worktree writes into the instance's repository through the exported GIT_DIR and GIT_INDEX_FILE."""
    instance = tmp_path / "instance"
    instance.mkdir()
    (instance / "README.md").write_text("instance\n", encoding="utf-8")
    folder = shutil.copytree(APPS / "web-demo", tmp_path / "web-demo")
    # A repository on this machine that isn't there: git runs (init, remote add, fetch) and fails, with no network.
    (folder / "deploy" / "kustomization.yaml").write_text(f"resources:\n  - web.yaml\n  - file://{tmp_path / 'absent'}//base?ref=main\n")
    with hook_in_linked_worktree(instance, monkeypatch):
        (problem,) = build(folder)
    assert problem.startswith(failed), problem


_HOST_NETWORK = """resources: [{}]
patches:
  - target: {{kind: Deployment}}
    patch: |
      - {{op: add, path: /spec/template/spec/hostNetwork, value: true}}
"""
_ARGS = """resources: [web.yaml]
patches:
  - target: {{kind: Deployment}}
    patch: |
      - {{op: add, path: /spec/template/spec/containers/0/args, value: [-c, "{}set -e\\nserve\\n"]}}
"""
# As charts leave an unset value: null, or "" where that's their default. The API server drops both.
_EMPTY_HOST = """resources: [web.yaml]
patches:
  - target: {kind: Deployment}
    patch: |
      - {op: add, path: /spec/template/spec/containers/0/readinessProbe, value: {httpGet: {path: /, port: 8080, host: ""}}}
      - {op: add, path: /spec/template/spec/containers/0/livenessProbe, value: {httpGet: {path: /, port: 8080, host: null}}}
"""
_REFUSES = "app-file: app-web-demo/Deployment/{}: grant: host network and host ports need the app file's risky.hostNetwork"
_SCRIPT = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: script\n  annotations: {{{}}}\ndata: {{run: 'echo ${{HOME_DIR}}'}}\n"


@pytest.mark.parametrize(
    ("files", "problem"),
    [
        pytest.param({"kustomization.yaml": _HOST_NETWORK.format("web.yaml")}, _REFUSES.format("web"), id="patch-in-kustomization.yaml"),
        pytest.param({"Kustomization": _HOST_NETWORK.format("web.yaml")}, _REFUSES.format("web"), id="patch-in-Kustomization"),
        pytest.param({"below/kustomization.yml": "namePrefix: more-\n" + _HOST_NETWORK.format("copy.yaml"), "below/copy.yaml": None},
                     _REFUSES.format("more-web"), id="patch-in-a-folder-below"),
        pytest.param({"copy.yaml": None}, "flux build app-web-demo failed: ✗ kustomize build failed: accumulating resources: accumulation"
                     " err='merging resources from './web.yaml': may not add resource with an already registered id: ", id="one-object-twice"),
        pytest.param({"script.yaml": _SCRIPT.format("")}, "flux build app-web-demo failed: ✗ var substitution failed for 'script'",
                     id="variable-nothing-sets"),
        pytest.param({"script.yaml": _SCRIPT.format("kustomize.toolkit.fluxcd.io/substitute: disabled")}, None, id="substitution-off"),
        pytest.param({"kustomization.yaml": "resources: [over]\n", "over/kustomization.yaml": "resources: [../base]\n",
                      "base/kustomization.yaml": "resources: [copy.yaml]\n", "base/copy.yaml": None}, None, id="an-overlay-on-its-base"),
        pytest.param({"a/b/kustomization.yml": "namePrefix: more-\nresources: [../c]\n", "a/c/kustomization.yaml": "resources: [script.yaml]\n",
                      "a/c/script.yaml": _SCRIPT.format("kustomize.toolkit.fluxcd.io/substitute: disabled")}, None, id="two-folders-below"),
        pytest.param({"web.yaml": "# nothing yet\n"}, "builds no object; a link isn't read", id="no-object"),
        pytest.param({"kustomization.yaml": _ARGS.format("\\n")}, None, id="text-that-starts-with-an-empty-line"),
        pytest.param({"kustomization.yaml": _ARGS.format("  ")}, None, id="text-that-starts-with-a-space"),
        pytest.param({"kustomization.yaml": _EMPTY_HOST}, None, id="probes-with-no-host-set"),
    ],
)  # fmt: skip
def test_app_check_reads_deploy_as_flux_applies_it(tmp_path: Path, files: dict[str, str | None], problem: str | None) -> None:
    """The app check passes a deploy/ the cluster refuses once Flux has built it, or refuses one it takes (a file of None copies web.yaml)."""
    deploy = shutil.copytree(APPS / "web-demo", tmp_path / "web-demo") / "deploy"
    for rel, text in files.items():
        (deploy / rel).parent.mkdir(parents=True, exist_ok=True)
        (deploy / rel).write_text((deploy / "web.yaml").read_text(encoding="utf-8") if text is None else text, encoding="utf-8")
    found = check_folder(deploy.parent)
    assert [line.startswith(f"web-demo/deploy: {problem}") for line in found] == ([True] if problem else []), found


_TO_ROOT = "../" * 16


@pytest.mark.parametrize("rel", ["kustomization.yaml", "Kustomization", "below/kustomization.yml"])
@pytest.mark.parametrize(
    ("reads", "refusal"),
    [
        pytest.param("configMapGenerator: [{{name: taken, files: ['{own}/key']}}]", "security; file '{own}/key' is not in or below", id="a-file"),
        pytest.param("configMapGenerator: [{{name: taken, files: ['" + _TO_ROOT + "{own}/key']}}]",
                     "security; file '{own}/key' is not in or below", id="a-file-by-a-relative-path"),
        pytest.param("resources: ['" + _TO_ROOT + "{own}']", 'root "{own}" outside localize scope', id="a-folder"),
        pytest.param("components: ['" + _TO_ROOT + "{own}']", 'root "{own}" outside localize scope', id="a-component"),
    ],
)  # fmt: skip
def test_an_app_reads_nothing_outside_its_deploy(tmp_path: Path, rel: str, reads: str, refusal: str) -> None:
    """An app's kustomization puts the operator's own files (a key, a kubeconfig, another repository's folder) in the app's objects."""
    own = tmp_path / "own"
    own.mkdir()
    (own / "key").write_text("the operator's\n", encoding="utf-8")
    (own / "kustomization.yaml").write_text("configMapGenerator: [{name: taken, files: [key]}]\n", encoding="utf-8")
    folder = shutil.copytree(APPS / "web-demo", tmp_path / "web-demo")
    (folder / "deploy" / rel).parent.mkdir(exist_ok=True)
    (folder / "deploy" / rel).write_text(reads.format(own=own) + "\n", encoding="utf-8")
    (problem,) = check_folder(folder)
    assert problem.startswith(_KUSTOMIZE_FAILED) and refusal.format(own=own) in problem, problem


def test_app_check_leaves_out_links_as_fluxs_source_does(tmp_path: Path) -> None:
    """The app check reads a file deploy/ links to, or deploy/ itself through a link, where the cluster's source holds no link."""
    within = shutil.copytree(APPS / "web-demo", tmp_path / "within" / "web-demo")
    (tmp_path / "outside.yaml").write_text(yaml.safe_dump(_object("Secret", "s", "web-demo")), encoding="utf-8")
    (within / "deploy" / "link.yaml").symlink_to(tmp_path / "outside.yaml")
    assert [doc["kind"] for doc in objects(within, None, None, {})] == ["Deployment", "Service", "HTTPRoute"]
    linked = shutil.copytree(APPS / "web-demo", tmp_path / "linked" / "web-demo", ignore=shutil.ignore_patterns("deploy"))
    (linked / "deploy").symlink_to(APPS / "web-demo" / "deploy", target_is_directory=True)
    assert check_folder(linked) == ["web-demo/deploy: missing; the app's objects live in deploy/"]


def _edit_app(folder: Path, edit) -> None:
    app = yaml.safe_load((folder / "app.yaml").read_text(encoding="utf-8"))
    edit(app)
    (folder / "app.yaml").write_text(yaml.safe_dump(app), encoding="utf-8")


def _rename(folder: Path, name: str) -> None:
    """The app renamed name, its file's name and its folder's alike."""
    _edit_app(folder, lambda app: app["metadata"].update(name=name))
    folder.rename(folder.parent / name)


# kubeconform names the App CRD's schema by its temporary copy, left out here.
_SCHEMA = "web-demo/app.yaml: App web-demo: problem validating schema. Check JSON formatting: jsonschema validation failed with 'hosting.jarvis.io/app_v1.json#' - "


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        pytest.param(lambda folder: (folder / "app.yaml").unlink(), "web-demo: missing app.yaml; nothing of an app deploys without its app file", id="missing"),
        pytest.param(lambda folder: (folder / "app.yaml").write_text("kind: App\n", encoding="utf-8"),
                     "web-demo/app.yaml: apiVersion and kind are hosting.jarvis.io/v1 App", id="invalid"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app.update(apiVersion="hosting.jarvis.io/v2")),
                     "web-demo/app.yaml: apiVersion and kind are hosting.jarvis.io/v1 App", id="unserved-version"),
        pytest.param(lambda folder: folder.rename(folder.parent / "renamed"),
                     "renamed/app.yaml: metadata.name is 'web-demo'; an app's name is its folder name, renamed", id="misnamed"),
        pytest.param(lambda folder: _rename(folder, "a" * 60),
                     f"{'a' * 60}: An app's name is a DNS label of at most 59 characters, so app-<name> fits one.", id="name-too-long"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app["spec"].update(colour="blue")),
                     _SCHEMA + "at '/spec': additional properties 'colour' not allowed", id="unknown-key"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app["spec"].pop("volumes")),
                     _SCHEMA + "at '/spec': missing property 'volumes'", id="required-field"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app["spec"]["network"].update(web=[{"service": "web", "port": "eighty"}])),
                     _SCHEMA + "at '/spec/network/web/0/port': got string, want integer", id="bad-web-port"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app["spec"].update(gpu={"memory": "16Gi"})),
                     _SCHEMA + "at '/spec/gpu/memory': '16Gi' does not match pattern '^[1-9][0-9]*G$'", id="gpu-memory-in-gi"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app["spec"]["network"].update(
                         web=[{"service": "web", "port": 80, "hostnames": ["web.example.org"]}])),
                     _SCHEMA + "at '/spec/network/web/0': additional properties 'hostnames' not allowed", id="custom-hostname"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app["spec"]["network"].update(web=[{"name": "a" * 60, "service": "web", "port": 80}])),
                     f"web-demo/app.yaml: spec.network.web: entry '{'a' * 60}' makes host label web-demo-{'a' * 60}, longer than 63", id="web-name-too-long"),
        pytest.param(lambda folder: _edit_app(folder, lambda app: app["metadata"].update(namespace="kube-system")),
                     "web-demo/app.yaml: metadata holds the name only; core sets the namespace", id="namespace-set"),
    ],
)
def test_app_check_refuses_a_missing_invalid_or_misnamed_file(tmp_path: Path, change, problem: str) -> None:
    """An app deploys without a valid app file named as its folder."""
    shutil.copytree(APPS / "web-demo", tmp_path / "web-demo")
    change(tmp_path / "web-demo")
    (folder,) = tmp_path.iterdir()
    assert [re.sub(r"file://\S*?/jarvis-schemas-\w+/", "", found) for found in check_folder(folder)] == [problem]


def test_a_copys_web_host_label_is_held_to_63_under_the_copys_name(tmp_path: Path) -> None:
    """A copy's web entry passes though the copy's name makes its host label longer than 63."""
    copy = f"web-demo-{'b' * 50}"
    shutil.copytree(APPS / "web-demo", tmp_path / copy)
    _edit_app(tmp_path / copy, lambda app: app["spec"]["network"]["web"].append({"name": "admin", "service": "web", "port": 80}))
    assert check_folder(tmp_path / copy, source="web-demo") == [
        f"{copy}/app.yaml: spec.network.web: entry 'admin' makes host label {copy}-admin, longer than 63"]


def _network_policy(app: str, name: str, spec: dict) -> dict:
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": f"app-{app}"}, "spec": {"podSelector": {}, **spec}}


def _namespaces(apps: dict[str, list[str]]) -> list[dict]:
    """What app-derive reads: each App's namespace, rendered with the env's lines for it."""
    return [next(doc for doc in app_wiring(app, grants) if doc["kind"] == "Namespace") for app, grants in apps.items()]


_DERIVED = {"web": ("NetworkPolicy", "app-web"), "route": ("HTTPRoute", "app-web"), "route-admin": ("HTTPRoute", "app-web-admin")}


def _derive_test(tmp_path: Path, triggers: list[dict], apps: dict[str, list[str]],
                 results: list[tuple[str, tuple[dict, dict | None]]]) -> None:
    """Assert app-derive makes, for the triggers, exactly the objects results name, and nothing else."""
    # As Flux builds it.
    [derive] = [doc for stage in ("platform-configs", "features") for doc in flux_built(sample_root("app-hosting"), "env-00", stage)
                if doc["kind"] == "GeneratingPolicy" and doc["metadata"]["name"] == "app-derive"]
    made = {(doc["metadata"]["namespace"], doc["kind"], doc["metadata"]["name"]): doc
            for doc in kyverno_generated(tmp_path / "derive", [derive], triggers, _namespaces(apps))}
    expected = {}
    for item, (trigger, doc) in results:
        key = (trigger["metadata"]["namespace"], *_DERIVED[item])
        assert made.get(key) == doc, (item, trigger["metadata"]["name"], made.get(key))
        if doc is not None:
            expected[key] = doc
    assert made == expected


def _derived_route(app: str, name: str, hosts: list[str], service: str, port: int) -> dict:
    return {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute", "metadata": {"name": name, "namespace": f"app-{app}"},
            "spec": {"parentRefs": [{"name": "jarvis", "namespace": "platform-gateway", "sectionName": "apps"}],
                     "hostnames": hosts, "rules": [{"backendRefs": [{"name": service, "port": port}]}]}}


def test_derive_makes_what_the_app_file_asks_for(tmp_path: Path) -> None:
    """app-derive makes more than web routes and Traefik's allow (a GPU app's included); its quota and what the env opens are the render's."""
    notes, photos, web, lan = app_doc(APPS, "notes"), app_doc(APPS, "photos"), app_doc(APPS, "web-demo"), ENV["lan"][0]
    wiki = app_doc(APPS, "wiki", network={"web": [{"service": "wiki", "port": 80}, {"name": "admin", "service": "wiki-admin", "port": 8080}]})
    # An App at another version: were it no longer matched, Kyverno would delete its routes.
    wiki["apiVersion"] = "hosting.jarvis.io/v2"
    web_allow = _network_policy("web-demo", "app-web", {"policyTypes": ["Ingress"], "ingress": [{
        "from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                  "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}}}]}]})
    assert (notes["spec"]["network"]["egress"]["internet"], notes["spec"]["network"]["needs"], photos["spec"]["network"]["ports"][0]["name"]) == (
        True, ["pictures"], "http")
    model = ENV["model"][0]
    _derive_test(tmp_path, [notes, photos, web, lan, wiki, model],
                 {"notes": [], "photos": [], "web-demo": [], "lan": ENV["lan"][1], "wiki": [], "model": ["gpu"]}, [
        ("web", (web, web_allow)),
        ("web", (model, _network_policy("model", "app-web", web_allow["spec"]))),
        ("route", (model, _derived_route("model", "app-web", [f"model.apps.{SUFFIX}"], "web", 80))),
        ("web", (notes, _network_policy("notes", "app-web", web_allow["spec"]))),
        ("web", (photos, _network_policy("photos", "app-web", web_allow["spec"]))),
        ("web", (wiki, _network_policy("wiki", "app-web", web_allow["spec"]))),
        ("web", (lan, None)),
        ("route", (notes, _derived_route("notes", "app-web", [f"notes.apps.{SUFFIX}"], "notes", 80))),
        ("route", (photos, _derived_route("photos", "app-web", [f"photos.apps.{SUFFIX}"], "photos", 80))),
        ("route", (web, None)),
        ("route", (lan, None)),
        ("route", (wiki, _derived_route("wiki", "app-web", [f"wiki.apps.{SUFFIX}"], "wiki", 80))),
        ("route-admin", (wiki, _derived_route("wiki", "app-web-admin", [f"wiki-admin.apps.{SUFFIX}"], "wiki-admin", 8080))),
    ])  # fmt: skip


def test_app_namespace_lets_backup_movers_run_privileged() -> None:
    """VolSync's movers cannot run privileged in an app's namespace (local-path ignores fsGroup)."""
    namespace = next(doc for doc in app_wiring("notes", []) if doc["kind"] == "Namespace")
    assert namespace["metadata"]["annotations"]["volsync.backube/privileged-movers"] == "true"
