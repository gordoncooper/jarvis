"""Narrow play tags: each lists the always-tagged checks and its own tasks, and never reaches the k3s install."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from ansible_role_proof import REPO_ROOT, load_ansible, playbook, site_vars_file

LIST_TASKS_INVENTORY = REPO_ROOT / "ci/tests/fixtures/ansible-list-tasks/hosts.yml"


def _names(tasks: list[dict], role: str = "") -> list[str]:
    """The tasks' names, blocks opened, as --list-tasks lists them: a role's as "<role> : <name>"."""
    return [(f"{role} : " if role else "") + task["name"] for entry in tasks for task in entry.get("block", [entry])]


# Tagged always, so every run lists them: the opening play's checks, and the flux-operator play's check-mode notice.
[FLUX_OPERATOR_PLAY] = [play for play in load_ansible("site.yml")
                       if any(isinstance(role, dict) and role.get("role") == "flux-operator" for role in play.get("roles", []))]
ALWAYS = [
    *_names(load_ansible("tasks/preflight.yml")),
    *_names(load_ansible("roles/flux-operator/tasks/sops_age_key_file.yml")),
    *_names(load_ansible("tasks/age-key-mode.yml")),
    *_names(load_ansible("tasks/assert-gpu.yml")),
    *_names(load_ansible("roles/k3s/tasks/refuse.yml"), "k3s"),
    *_names(load_ansible("tasks/flux-files.yml")),
    *_names(FLUX_OPERATOR_PLAY["pre_tasks"]),
]
# The k3s install downloads k3s and decrypts the sealed tokens with the age private key. A task anywhere that does one
# of these says so in its name, as the install's own tasks do.
NEVER = ("Download pinned k3s", "sealed k3s tokens", "age private key")
K3S_INSTALL = [
    task["name"]
    for path in ("roles/k3s/tasks/main.yml", "roles/k3s/tasks/token.yml")
    for task in load_ansible(path)
    if "name" in task
]


@pytest.mark.parametrize(
    ("tag", "own", "purpose"),
    [
        pytest.param("kubeconfig", _names(load_ansible("roles/kubeconfig/tasks/main.yml"), "kubeconfig"),
                     "kubeconfig : Write the per-env kubeconfig", id="kubeconfig"),
        pytest.param("labels", _names(load_ansible("roles/k3s/tasks/labels.yml"), "k3s"),
                     "k3s : Reconcile role and enablelb labels", id="labels"),
    ],
)
def test_narrow_tag_lists_only_its_own_tasks(tmp_path: Path, tag: str, own: list[str], purpose: str) -> None:
    """A narrow tag lists another tag's tasks, or a task that downloads k3s, reads the sealed k3s tokens or needs the age private key."""
    vars_file = site_vars_file(tmp_path / "vars.json")
    run = playbook("site.yml", "-i", LIST_TASKS_INVENTORY, "-e", f"@{vars_file}", "--list-tasks", "--tags", tag)
    assert run.returncode == 0, run.output
    # --list-tasks has no JSON form: a task is a line indented six spaces, then its tags. A name holding a newline
    # runs onto a second line, so every six-space line must be a task the regex read.
    listed = re.findall(r"^ {6}(.+)\tTAGS: \[(.*)\]$", run.stdout, re.M)
    assert len(listed) == len(re.findall(r"^ {6}", run.stdout, re.M)), run.stdout
    added = [name for name, tags in listed if "always" not in tags.split(", ")]
    assert [name for name, tags in listed if "always" in tags.split(", ")] == ALWAYS, run.stdout
    assert added == own and purpose in added, run.stdout
    assert all(any(words in name for name in K3S_INSTALL) for words in NEVER), K3S_INSTALL
    assert not [words for words in NEVER if words in run.stdout], run.stdout


def test_a_flux_operator_run_writes_the_kubeconfig_its_chart_install_reads(tmp_path: Path) -> None:
    """jarvis site --tags flux-operator, docs/backups.md's repair of the operator, runs the Helm CLI on no fresh kubeconfig."""
    vars_file = site_vars_file(tmp_path / "vars.json")
    run = playbook("site.yml", "-i", LIST_TASKS_INVENTORY, "-e", f"@{vars_file}", "--list-tasks", "--tags", "flux-operator")
    listed = re.findall(r"^ {6}(.+)\tTAGS: ", run.stdout, re.M)
    install = "flux-operator : Install the Flux Operator chart once, as the Git HelmRelease has it"
    assert run.returncode == 0 and listed.index("kubeconfig : Write the per-env kubeconfig") < listed.index(install), run.output
