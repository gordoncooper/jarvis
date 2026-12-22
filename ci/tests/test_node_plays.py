"""jarvis node's plays (prep.yml, update.yml), with the node wait (roles/k3s/tasks/ready.yml) and drain (tasks/drain.yml) against a loopback API server."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import apiserver
import pytest
from ansible_role_proof import LOCALHOST, Run, failed_task, fake_tool, load_ansible, local_play, playbook, said
from conftest import require_cli


def _named(tasks: list[dict], name: str) -> dict:
    [task] = [task for task in tasks if task.get("name") == name]
    return task


_REBOOT = _named(load_ansible("tasks/update-node.yml"), "Reboot or restart k3s, and wait for this node")["block"]
_WAIT = _named(_REBOOT, "Wait for this node, then verify")
_SELF_REBOOT = "Warn of a reboot of this controller's own node among others"
_LEFT = "Leave this controller's own node for after the run"


def _inventory(tmp_path: Path, hosts: tuple[str, ...]) -> Path:
    path = tmp_path / "hosts.yml"
    path.write_text(json.dumps({"all": {"hosts": {host: {"ansible_connection": "local"} for host in hosts}}}), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("hosts", "warns"),
    [pytest.param(("cp-1", "wk-1"), True, id="among-other-nodes"), pytest.param(("cp-1",), False, id="the-only-node")],
)
def test_a_reboot_of_this_controller_among_other_nodes_warns_and_is_left_for_after_the_run(
    tmp_path: Path, hosts: tuple[str, ...], warns: bool
) -> None:
    """A reboot of this controller among other nodes cuts another node's update instead of being left for after the run with a WARN, or the only node skips its reboot."""
    require_cli("ansible-playbook")
    left = _REBOOT[: _REBOOT.index(_named(_REBOOT, _LEFT)) + 1]
    tasks = [*left, {"name": "The rest of this node's steps", "ansible.builtin.debug": {"msg": "went on"}}]
    play = local_play(tmp_path, "".join(f"    - {json.dumps(task)}\n" for task in tasks), hosts="all")
    run = playbook(play, "-i", _inventory(tmp_path, hosts), "-e", json.dumps({"update_reboot": True, "jarvis_env": "env-00"}),
                   json=True)
    assert (run.returncode, failed_task(run)) == (0, None), run.output
    assert said(run, _SELF_REBOOT) == {host: (
        f"WARN {host} is this controller and needs a reboot, which would end this run while other nodes wait: its updates are"
        " installed, and it is neither drained nor rebooted. Going on with the other nodes. After the run, reboot it, then"
        " run jarvis verify --env env-00.") if warns else "skipped" for host in hosts}
    assert said(run, "The rest of this node's steps") == ({} if warns else {"cp-1": "went on"}), run.output


# jarvis verify, as python -m jarvis.verify.run finds it first on PYTHONPATH: each run prints the next scripted lines and
# exits with their code.
_FAKE_VERIFY = """
import json, os, sys
from pathlib import Path
script = Path(os.environ["FAKE_VERIFY"])
runs = json.loads(script.read_text(encoding="utf-8"))
lines, code = runs.pop(0)
script.write_text(json.dumps(runs), encoding="utf-8")
print("\\n".join(lines))
sys.exit(code)
"""
_GATE = "Run jarvis verify before the next node"
_STILL = "Warn of a jarvis verify FAIL from before this run"
_NODES = "FAIL nodes Ready: cp-1 runs k3s v1.36.5+k3s1, and the env pins v1.36.6+k3s1: run jarvis up --env env-00"
_CORE = "FAIL core workloads available: deployment/traefik in kube-system: timed out waiting for the condition"
_GPUS = "FAIL GPUs: gpu node {} publishes no GPU: its driver isn't loaded"
_ROLLOUT = ('FAIL core workloads available: DaemonSet platform-gpu/plugin: Waiting for daemon set "plugin" rollout to finish: {}'
            " of 3 updated pods are available... error: timed out waiting for the condition ({})")


@pytest.mark.parametrize(
    ("before", "after", "stops", "warned"),
    [
        pytest.param((["PASS nodes Ready"], 0), (["PASS nodes Ready"], 0), False, "skipped", id="passes"),
        pytest.param(([_NODES], 1), ([_NODES], 1), False, "WARN jarvis verify still fails after localhost as it did before the"
                     " first node: nodes Ready. Going on: this node's update brought no new FAIL.", id="a-fail-from-before"),
        pytest.param(([_NODES], 1), ([_NODES, _CORE], 1), True, None, id="a-new-fail-beside-it"),
        # The same check, failing for more than it did: this node's own workloads, not back yet.
        pytest.param(([_CORE], 1), ([_CORE + "; deployment/coredns in kube-system: timed out waiting for the condition"], 1),
                     True, None, id="the-same-check-failing-more"),
        # GPUs failing for fewer nodes, and a rollout's count and its pods moving, as nodes come back.
        pytest.param(([_GPUS.format("node2") + "; " + _GPUS.format("node3")[11:]], 1), ([_GPUS.format("node3")], 1), False,
                     "WARN jarvis verify still fails after localhost as it did before the first node: GPUs. Going on: this"
                     " node's update brought no new FAIL.", id="the-same-check-failing-less"),
        pytest.param(([_ROLLOUT.format(1, "node2: not Ready since 2026-12-19T06:20:00Z, node3: Pending")], 1),
                     ([_ROLLOUT.format(2, "node3: CrashLoopBackOff")], 1), False, "WARN jarvis verify still fails after localhost"
                     " as it did before the first node: core workloads available. Going on: this node's update brought no new FAIL.",
                     id="a-failures-detail-moving"),
        pytest.param((["PASS nodes Ready"], 0), ([_NODES], 1), True, None, id="a-new-fail"),
        pytest.param(([_NODES], 1), (["Traceback (most recent call last):"], 1), True, None, id="no-fail-line"),
    ],
)
def test_the_gate_between_nodes_stops_only_for_a_fail_this_run_brought(
    tmp_path: Path, before: tuple[list[str], int], after: tuple[list[str], int], stops: bool, warned: str | None
) -> None:
    """jarvis node update's gate between nodes stops for a FAIL from before the run, or goes on past one this run brought or a failed run with no FAIL line."""
    require_cli("ansible-playbook")
    fake = tmp_path / "fake" / "jarvis" / "verify"
    fake.mkdir(parents=True)
    for package in (fake.parent, fake):
        (package / "__init__.py").write_text("", encoding="utf-8")
    (fake / "run.py").write_text(_FAKE_VERIFY, encoding="utf-8")
    (script := tmp_path / "verify.json").write_text(json.dumps([before, after]), encoding="utf-8")
    first = _named(load_ansible("update.yml"), "Read jarvis verify before the first node")
    gate = [_named(_WAIT["block"], name) for name in (_GATE, "Show jarvis verify", _STILL)]
    plays = [{**first, "hosts": "localhost"},
             {"hosts": "localhost", "gather_facts": False, "tasks": [{"name": "Verify", "vars": _WAIT["vars"], "block": gate}]}]
    (play := tmp_path / "play.yml").write_text(json.dumps(plays), encoding="utf-8")
    # One try: a gate that would wait does not here.
    extra = {"jarvis_env": "env-00", "update_verify_timeout": 0}
    run = playbook(play, *LOCALHOST, "-e", json.dumps(extra), json=True,
                   env={"PYTHONPATH": str(fake.parent.parent), "FAKE_VERIFY": str(script)})
    assert (run.returncode != 0, (failed_task(run) or ("",))[0], json.loads(script.read_text(encoding="utf-8"))) == (
        stops, _GATE if stops else "", []), run.output
    assert said(run, _STILL) == ({} if stops else {"localhost": warned}), run.output


# apt-get and apt-mark on PATH, each call logged to $APT_LOG; an upgrade exits with $UPGRADE_RC.
_APT = """
import os, sys
from pathlib import Path
with Path(os.environ["APT_LOG"]).open("a", encoding="utf-8") as log:
    log.write(" ".join([Path(sys.argv[0]).name, *sys.argv[1:]]) + "\\n")
if sys.argv[1:2] == ["-s"]:
    print("".join(f"Inst {name} [1] (2 Ubuntu:26.04/resolute-updates [amd64])\\n" for name in sys.argv[5:]), end="")
sys.exit(int(os.environ["UPGRADE_RC"]) if sys.argv[1:2] == ["upgrade"] else 0)
"""
_LIFTED = ["apt-mark -o DPkg::Lock::Timeout=600 unhold linux-generic nvidia-utils-580-server", "apt-get upgrade",
           "apt-mark -o DPkg::Lock::Timeout=600 hold linux-generic nvidia-utils-580-server"]


@pytest.mark.parametrize(("flags", "upgrade_rc", "calls", "told"), [
    pytest.param((), 0, {"held-1": _LIFTED, "plain-1": ["apt-get upgrade"]},
                 {"held-1": "held-1: updated; no reboot", "plain-1": "plain-1: updated; no reboot"}, id="upgrades"),
    pytest.param((), 100, {"held-1": _LIFTED, "plain-1": ["apt-get upgrade"]}, {}, id="a-failed-upgrade"),
    pytest.param(("--check",), 0, {"held-1": ["apt-get -s --allow-change-held-packages install --only-upgrade linux-generic"
                                              " nvidia-utils-580-server"], "plain-1": []},
                 {"held-1": "held-1: linux-generic, nvidia-utils-580-server; no reboot", "plain-1": "plain-1: no updates; no reboot"},
                 id="check"),
])
def test_node_update_lifts_jarviss_holds_for_its_upgrade_and_puts_them_back(
    tmp_path: Path, flags: tuple[str, ...], upgrade_rc: int, calls: dict[str, list[str]], told: dict[str, str]
) -> None:
    """node update upgrades a held package, leaves it unheld after a failed upgrade, touches a host that holds nothing, or under --check changes a hold or hides what the holds keep back."""
    require_cli("ansible-playbook")
    for tool in ("apt-get", "apt-mark"):
        fake_tool(tmp_path / "bin", tool, f"#!{sys.executable}\n{_APT}")
    for host in calls:
        (tmp_path / host).mkdir()
        (tmp_path / host / "apt.log").write_text("", encoding="utf-8")
    (tmp_path / "held-1" / "holds").write_text("linux-generic\nnvidia-utils-580-server\n", encoding="utf-8")
    tasks = load_ansible("tasks/update-node.yml")
    upgrade = _named(tasks, "Install the release's pending updates, and hold again what jarvis held")
    # The apt module reads python-apt, not apt-get, so the upgrade is the fake's.
    fake_upgrade = {"name": "Install the release's pending updates", "ansible.builtin.command": {"argv": ["apt-get", "upgrade"]},
                    "register": "update_apt"}
    steps = [*tasks[tasks.index(_named(tasks, "Read the packages jarvis holds")):tasks.index(upgrade)],
             {**upgrade, "block": [fake_upgrade]}, _named(tasks, "Say what this node gets")]
    at = f"{tmp_path}/{{{{ inventory_hostname }}}}/"
    (play := tmp_path / "play.yml").write_text(json.dumps([{
        "hosts": "all", "gather_facts": False, "environment": {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "APT_LOG": f"{at}apt.log"},
        "tasks": steps}]).replace("/etc/jarvis/", at), encoding="utf-8")
    extra = {"apt_lock_timeout": 600, "update_reboot": False, "update_renew": []}
    run = playbook(play, "-i", "held-1,plain-1,", "-e", "ansible_connection=local", "-e", json.dumps(extra), *flags, json=True,
                   env={"UPGRADE_RC": str(upgrade_rc)})
    assert run.returncode == (2 if upgrade_rc else 0), run.output
    assert {host: (tmp_path / host / "apt.log").read_text(encoding="utf-8").splitlines() for host in calls} == calls
    assert said(run, "Say what this node gets") == told, run.output


@pytest.mark.parametrize(
    ("address", "route", "reported", "warned"),
    [
        pytest.param({}, "", "skipped", "WARN node-1 did not report a primary address. Going on: prep only shows it.",
                     id="no-address"),
        pytest.param({"address": "192.0.2.10", "prefix": "24", "interface": "eth0"}, "default via 192.0.2.1 proto dhcp",
                     "Primary address 192.0.2.10/24 on eth0 came from DHCP. Warning: this address must stay stable (for example,"
                     " a router DHCP reservation). k3s breaks when the address changes.", "skipped", id="from-dhcp"),
        pytest.param({"address": "192.0.2.10", "prefix": "24", "interface": "eth0"}, "default via 192.0.2.1",
                     "Primary address 192.0.2.10/24 on eth0 is static.", "skipped", id="static"),
    ],
)
def test_prep_shows_the_nodes_address_and_warns_without_one(tmp_path: Path, address: dict[str, str], route: str,
                                                           reported: str, warned: str) -> None:
    """prep hides the node's primary address or whether DHCP set it, or stops for a node that reports none."""
    require_cli("ansible-playbook")
    [prep] = load_ansible("prep.yml")
    shown = [_named(prep["tasks"], name) for name in ("Report the node's address", "Warn of a node with no primary address")]
    play = local_play(tmp_path, "".join(f"    - {json.dumps(task)}\n" for task in shown), hosts="all")
    facts = {"ansible_facts": {"default_ipv4": address}, "prep_route": {"stdout": route}}
    run = playbook(play, "-i", "node-1,", "-e", "ansible_connection=local", "-e", json.dumps(facts), json=True)
    assert (run.returncode, failed_task(run)) == (0, None), run.output
    assert (said(run, "Report the node's address"), said(run, "Warn of a node with no primary address")) == (
        {"node-1": reported}, {"node-1": warned}), run.output


def _write(api: apiserver.Api, method: str, path: str, doc: dict) -> dict:
    status, answer = api.request(method, path, doc)
    assert status in (200, 201), answer
    return json.loads(answer)


@pytest.fixture(scope="module")
def cluster():
    """A loopback API server holding Node cp-1, with a kubeconfig for it alone."""
    admin = apiserver.token()
    with apiserver.serve({admin: "proof,proof,system:masters"}) as (port, work):
        api = apiserver.Api(port, admin)
        api.config = api.kubeconfig(work / "kubeconfig")
        _write(api, "POST", "/api/v1/nodes", {"apiVersion": "v1", "kind": "Node", "metadata": {"name": "cp-1"}})
        apiserver.eventually(lambda: api.request("GET", "/api/v1/namespaces/default")[0] == 200, "namespace default")
        yield api


def _on_cp_1(tmp_path: Path, cluster: apiserver.Api, tasks: list[dict], extra: dict) -> Run:
    """tasks on cp-1, the control plane, with the venv's Python (kubernetes.core's client) reaching only cluster."""
    require_cli("ansible-playbook")
    play = local_play(tmp_path, "".join(f"    - {json.dumps(task)}\n" for task in tasks), hosts="all")
    inventory = tmp_path / "hosts.yml"
    inventory.write_text(json.dumps({"all": {"children": {"control_plane": {"hosts": {
        "cp-1": {"ansible_connection": "local", "ansible_python_interpreter": sys.executable}}}}}}), encoding="utf-8")
    reach = {"K8S_AUTH_KUBECONFIG": str(cluster.config), "KUBECONFIG": str(cluster.config),
             **{key: None for key in os.environ if key.lower() in ("https_proxy", "http_proxy", "all_proxy")}}
    return playbook(play, "-i", inventory, "-e", json.dumps({"k3s_kubeconfig_path": str(cluster.config), **extra}),
                    json=True, env=reach)


# One retry, at once: the waits' own delays are for a real node.
_READY = load_ansible("roles/k3s/tasks/ready.yml")
_READY[0]["block"][0]["delay"] = 0


@pytest.mark.parametrize(("boot", "kubelet", "ready", "extra", "stopped"), [
    pytest.param("boot-2", "v1.36.5+k3s1", "True", {"k3s_ready_boot_id": "boot-2"}, "", id="this-boot"),
    pytest.param("boot-1", "v1.36.5+k3s1", "True", {"k3s_ready_boot_id": "boot-2"}, "from this boot", id="the-boot-before"),
    pytest.param("boot-2", "v1.36.5+k3s1", "False", {"k3s_ready_boot_id": "boot-2"}, "from this boot", id="this-boot-not-ready"),
    pytest.param("boot-1", "v1.37.3+k3s1", "True", {}, "", id="the-pinned-release"),
    pytest.param("boot-1", "v1.36.5+k3s1", "True", {}, "on k3s v1.37.3+k3s1", id="the-release-before"),
])
def test_a_node_is_back_only_when_ready_from_this_boot_or_on_the_pinned_release(
    cluster: apiserver.Api, tmp_path: Path, boot: str, kubelet: str, ready: str, extra: dict, stopped: str
) -> None:
    """The wait after a restart passes for a node not Ready since that restart (this boot, or else the pinned release), or stops without saying which."""
    node = json.loads(cluster.request("GET", "/api/v1/nodes/cp-1")[1])
    node["status"] = {"nodeInfo": {"bootID": boot, "kubeletVersion": kubelet, "machineID": "", "systemUUID": "", "kernelVersion": "",
                                   "osImage": "", "containerRuntimeVersion": "", "kubeProxyVersion": "", "operatingSystem": "linux",
                                   "architecture": "amd64"},
                      "conditions": [{"type": "Ready", "status": ready}]}
    _write(cluster, "PUT", "/api/v1/nodes/cp-1/status", node)
    run = _on_cp_1(tmp_path, cluster, _READY, {"k3s_ready_timeout": 5, "k3s_version": "v1.37.3+k3s1", "k3s_service_name": "k3s", **extra})
    assert (run.returncode == 0, said(run, "Stop when this node is not Ready")) == (not stopped, {"cp-1": (
        f"cp-1 is not Ready {stopped} 5 s after k3s started, so no later host was changed. Read journalctl -u k3s on it. "
    )} if stopped else {}), run.output


_DRAIN = load_ansible("tasks/drain.yml")
_REPLICA_SET = {"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "web-1", "uid": "a1111111-1111-1111-1111-111111111111",
                "controller": True}


@pytest.fixture
def default(cluster: apiserver.Api):
    """cluster, with the pods, DaemonSet and budgets a test leaves in namespace default gone after it."""
    yield cluster
    for path in ("/api/v1/namespaces/default/pods?gracePeriodSeconds=0", "/apis/apps/v1/namespaces/default/daemonsets",
                 "/apis/policy/v1/namespaces/default/poddisruptionbudgets"):
        assert cluster.request("DELETE", path)[0] == 200


@pytest.mark.parametrize(("grace", "budgets", "left", "warned"), [
    pytest.param(0, {}, ["svclb"], "", id="drains"),
    pytest.param(30, {}, ["svclb", "web"], 'pod "web" .*: none', id="a-pod-still-terminating"),
    # kubectl's error names the timeout it held.
    pytest.param(0, {"held": 0, "idle": 0, "spare": 1}, ["svclb", "web"], 'pods/"web" .* 2s.*: default/held default/idle',
                 id="a-budget-allowing-none"),
])
def test_a_drain_that_does_not_finish_warns_naming_each_budget_that_allows_none_and_goes_on(
    default: apiserver.Api, tmp_path: Path, grace: int, budgets: dict[str, int], left: list[str], warned: str
) -> None:
    """A drain gives up before its whole update_drain_timeout or leaves another pod on the node, stops the node's update, or goes on without naming each PodDisruptionBudget that allows no disruption."""
    require_cli("kubectl")
    daemon_set = {"apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": {"name": "svclb"}, "spec": {
        "selector": {"matchLabels": {"app": "svclb"}},
        "template": {"metadata": {"labels": {"app": "svclb"}}, "spec": {"containers": [{"name": "c", "image": "x"}]}}}}
    uid = _write(default, "POST", "/apis/apps/v1/namespaces/default/daemonsets", daemon_set)["metadata"]["uid"]
    # A DaemonSet's pod and emptyDir volumes, which kubectl drain refuses without its flags.
    for name, seconds, owner in (("web", grace, _REPLICA_SET), ("worker", 0, _REPLICA_SET),
                                 ("svclb", 0, {**_REPLICA_SET, "kind": "DaemonSet", "name": "svclb", "uid": uid})):
        pod = _write(default, "POST", "/api/v1/namespaces/default/pods", {
            "apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "labels": {"app": name}, "ownerReferences": [owner]},
            "spec": {"nodeName": "cp-1", "terminationGracePeriodSeconds": seconds, "volumes": [{"name": "v", "emptyDir": {}}],
                     "containers": [{"name": "c", "image": "x"}]}})
        # A Pending pod's eviction passes whatever its budget says.
        pod["status"] = {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}
        _write(default, "PUT", f"/api/v1/namespaces/default/pods/{name}/status", pod)
    for name, allowed in budgets.items():
        budget = _write(default, "POST", "/apis/policy/v1/namespaces/default/poddisruptionbudgets", {
            "apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "metadata": {"name": name},
            "spec": {"maxUnavailable": allowed, "selector": {"matchLabels": {"app": "web" if name == "held" else name}}}})
        # What the disruption controller would say, which this server runs none of.
        budget["status"] = {"observedGeneration": budget["metadata"]["generation"], "disruptionsAllowed": allowed,
                            "currentHealthy": 1, "desiredHealthy": 1 - allowed, "expectedPods": 1}
        _write(default, "PUT", f"/apis/policy/v1/namespaces/default/poddisruptionbudgets/{name}/status", budget)
    tasks = [*_DRAIN, {"name": "The rest of this node's update", "ansible.builtin.debug": {"msg": "went on"}}]
    k3s = fake_tool(tmp_path / "bin", "k3s", '#!/bin/sh\nexec "$@"\n')
    run = _on_cp_1(tmp_path, default, tasks, {"update_drain_timeout": 2, "k3s_binary_path": str(k3s)})
    assert (run.returncode, said(run, "The rest of this node's update")) == (0, {"cp-1": "went on"}), run.output
    pods = json.loads(default.request("GET", "/api/v1/namespaces/default/pods")[1])["items"]
    assert [pod["metadata"]["name"] for pod in pods] == left, run.output
    warning = said(run, "Warn of a node that did not drain").get("cp-1", "")
    assert re.fullmatch(f"WARN cp-1 did not drain: .*{warned}[.] Going on with its update[.]" if warned else "", warning), run.output
