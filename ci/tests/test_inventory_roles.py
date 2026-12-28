"""The constructed inventory: site.yml refuses the env hosts file alone."""

from __future__ import annotations

from pathlib import Path

import yaml
from ansible_role_proof import (
    changed,
    failed_task,
    inventory_path,
    playbook,
    site_vars_file,
)
from conftest import require_cli


def test_env_hosts_file_alone_fails_before_any_change(tmp_path: Path) -> None:
    """site.yml given only the env hosts file runs a task before the control-plane assert, or doesn't say to pass both inventories."""
    require_cli("ansible-playbook")
    hosts = inventory_path()
    run = playbook(
        "--check", "site.yml", "-i", hosts, "-e", f"@{site_vars_file(tmp_path / 'vars.json')}",
        "-e", "ansible_connection=local", "-e", "ansible_become=false", json=True,
    )  # fmt: skip
    assert run.returncode != 0, run.output
    assert [task["task"]["name"] for play in run.json["plays"] for task in play["tasks"]] == ["Assert exactly one control_plane host"]
    assert failed_task(run) == (
        "Assert exactly one control_plane host",
        "control_plane has 0 hosts; expected exactly one. Pass both inventories with jarvis node apply --env <env>"
        " (hosts file, then infra/inventory/roles).",
    )
    assert changed(run) == dict.fromkeys(yaml.safe_load(hosts.read_text(encoding="utf-8"))["all"]["hosts"], 0)
    assert "roles.yml" not in run.output

