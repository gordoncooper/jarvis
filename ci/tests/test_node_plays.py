"""jarvis node's plays: prep.yml shows the node's address, and update.yml's steps warn of what they can go on with: a
reboot of this controller among other nodes, left for after the run, and a jarvis verify FAIL from before the first node."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from ansible_role_proof import ANSIBLE_DIR, LOCALHOST, failed_task, local_play, playbook, said
from conftest import require_cli


def _load(path: str) -> list[dict]:
    """A file under infra/ansible, by its path there."""
    return yaml.safe_load((ANSIBLE_DIR / path).read_text(encoding="utf-8"))


def _named(tasks: list[dict], name: str) -> dict:
    [task] = [task for task in tasks if task.get("name") == name]
    return task


_REBOOT = _named(_load("tasks/update-node.yml"), "Reboot or restart k3s, and wait for this node")["block"]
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
    """Rule: a node that is this controller (its boot is this machine's) and needs a reboot among other nodes gets a WARN
    that it is left for after the run, and nothing after it runs for that node, so no drain or reboot cuts another
    node's update; the only node gets no WARN and goes on to its reboot."""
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
        pytest.param((["PASS nodes Ready"], 0), ([_NODES], 1), True, None, id="a-new-fail"),
        pytest.param(([_NODES], 1), (["Traceback (most recent call last):"], 1), True, None, id="no-fail-line"),
    ],
)
def test_the_gate_between_nodes_stops_only_for_a_fail_this_run_brought(
    tmp_path: Path, before: tuple[list[str], int], after: tuple[list[str], int], stops: bool, warned: str | None
) -> None:
    """Rule: jarvis node update runs jarvis verify once before the first node and again after each; a FAIL line that it did
    not print before, or a failed run with no FAIL line, stops the run, and a FAIL that reads as it did before gets a
    WARN and the run goes on."""
    require_cli("ansible-playbook")
    fake = tmp_path / "fake" / "jarvis" / "verify"
    fake.mkdir(parents=True)
    for package in (fake.parent, fake):
        (package / "__init__.py").write_text("", encoding="utf-8")
    (fake / "run.py").write_text(_FAKE_VERIFY, encoding="utf-8")
    (script := tmp_path / "verify.json").write_text(json.dumps([before, after]), encoding="utf-8")
    first = _named(_load("update.yml"), "Read jarvis verify before the first node")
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
    """Rule: prep shows the node's primary address and whether DHCP set it; a node that reports none gets a WARN, and
    prep goes on."""
    require_cli("ansible-playbook")
    [prep] = _load("prep.yml")
    shown = [_named(prep["tasks"], name) for name in ("Report the node's address", "Warn of a node with no primary address")]
    play = local_play(tmp_path, "".join(f"    - {json.dumps(task)}\n" for task in shown), hosts="all")
    facts = {"ansible_facts": {"default_ipv4": address}, "prep_route": {"stdout": route}}
    run = playbook(play, "-i", "node-1,", "-e", "ansible_connection=local", "-e", json.dumps(facts), json=True)
    assert (run.returncode, failed_task(run)) == (0, None), run.output
    assert (said(run, "Report the node's address"), said(run, "Warn of a node with no primary address")) == (
        {"node-1": reported}, {"node-1": warned}), run.output
