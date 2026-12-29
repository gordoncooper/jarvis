"""base-os Ansible role (the clock and pending-reboot warnings) and App DNS's host step (core/feature/app-dns/host.yml)."""

from __future__ import annotations

import getpass
import grp
import json
import os
from pathlib import Path

import pytest
import yaml
from ansible_role_proof import (
    ANSIBLE_DIR,
    LOCALHOST,
    changed,
    fake_systemctl,
    fake_tool,
    load_ansible,
    local_play,
    playbook,
    role_tasks,
    said,
)
from conftest import require_cli

APP_DNS_HOST = ANSIBLE_DIR.parents[1] / "core" / "feature" / "app-dns" / "host.yml"


# base-os's read-only steps, in the role's order: what it does after its packages.
_CHECKS = [task["ansible.builtin.import_tasks"] for task in load_ansible("roles/base-os/tasks/main.yml") if "ansible.builtin.import_tasks" in task]


@pytest.mark.parametrize("flags", [pytest.param((), id="apply"), pytest.param(("--check",), id="check")])
def test_base_os_warns_of_an_unsynced_clock_and_a_pending_reboot_and_goes_on(tmp_path: Path, flags: tuple[str, ...]) -> None:
    """jarvis node apply says nothing of a node whose clock isn't synced or can't be read, or that needs a reboot, warns of one that is fine, changes one, or stops."""
    require_cli("ansible-playbook")
    # What timedatectl prints for the host, and nothing with exit 1 where it can't read the clock.
    fake_tool(tmp_path / "bin", "timedatectl", '#!/bin/sh\n[ "$*" = "show -p NTPSynchronized --value" ] && cat "$CLOCK"\n')
    for host, clock in (("fine", "yes\n"), ("adrift", "no\n"), ("stale", "yes\n")):
        (tmp_path / f"{host}-clock").write_text(clock, encoding="utf-8")
    (tmp_path / "stale-reboot").touch()
    tasks = "".join(role_tasks("base-os", name) + f"      environment: {{CLOCK: '{tmp_path}/{{{{ inventory_hostname }}}}-clock'}}\n" for name in _CHECKS)
    play = local_play(tmp_path, tasks, hosts="all", bin_dir=tmp_path / "bin",
                      vars={"reboot_required_path": str(tmp_path / "{{ inventory_hostname }}-reboot"), "jarvis_env": "env-00"})

    run = playbook(play, "-i", "fine,adrift,unread,stale,", "-e", "ansible_connection=local", *flags, json=True)
    assert run.returncode == 0 and set(changed(run).values()) == {0}, run.output
    clock = ("WARN {}'s clock isn't synced, and certificates, tokens and backups go by it: timedatectl on the node says whether"
             " a time service runs there. Going on.")
    assert said(run, "Warn of a clock that isn't synced") == {
        "fine": "skipped", "adrift": clock.format("adrift"), "unread": clock.format("unread"), "stale": "skipped"}
    assert said(run, "Warn that this host needs a reboot") == {
        "fine": "skipped", "adrift": "skipped", "unread": "skipped",
        "stale": "REBOOT PENDING on stale: an installed update needs a reboot. Run jarvis node update --env env-00."}


def test_app_dns_host_step_turns_the_stub_off_and_back_on(tmp_path: Path) -> None:
    """App DNS's host step leaves an edge host on the resolved stub or a former edge host off it, the host stops resolving mid-run, or a second run changes something."""
    require_cli("ansible-playbook")
    bin_dir = tmp_path / "bin"
    log = fake_systemctl(bin_dir)
    # At each restart, where edge-1's resolv.conf points.
    links = tmp_path / "links-at-restart"
    (bin_dir / "systemctl").rename(bin_dir / "systemctl.fake")
    fake_tool(bin_dir, "systemctl", f'#!/bin/sh\n[ "$1" = restart ] && readlink {tmp_path}/edge-1/etc/resolv.conf >> {links}\n'
                                    f'exec {bin_dir}/systemctl.fake "$@"\n')
    # The step on a copy whose /etc is each host's folder here, owned by this user (root:root needs become).
    step = tmp_path / "host.yml"
    step.write_text(APP_DNS_HOST.read_text(encoding="utf-8").replace("/etc/", f"{tmp_path}/{{{{ inventory_hostname }}}}/etc/")
                    .replace("owner: root", f"owner: {getpass.getuser()}")
                    .replace("group: root", f"group: {grp.getgrgid(os.getgid()).gr_name}"), encoding="utf-8")
    [play] = [play for play in load_ansible("site.yml") if play["name"] == "Feature host steps"]
    play_file = tmp_path / "play.yml"
    play_file.write_text(yaml.safe_dump([{**play, "become": False, "environment": {"PATH": f"{bin_dir}:/usr/bin:/bin"}}]),
                         encoding="utf-8")
    inventory = tmp_path / "hosts.ini"
    inventory.write_text("[edge]\nedge-1\n[workers]\nworker-1\nleft-edge\n", encoding="utf-8")
    (tmp_path / "edge-1" / "etc").mkdir(parents=True)
    (tmp_path / "edge-1" / "etc" / "resolv.conf").symlink_to("../run/systemd/resolve/stub-resolv.conf")
    dropin, resolv = tmp_path / "edge-1" / "etc" / "systemd" / "resolved.conf.d" / "jarvis.conf", tmp_path / "edge-1" / "etc" / "resolv.conf"
    # left-edge: an edge host this step took off the stub, since moved to workers.
    left_dropin, left_resolv = (tmp_path / "left-edge" / path.relative_to(tmp_path / "edge-1") for path in (dropin, resolv))
    left_dropin.parent.mkdir(parents=True)
    left_dropin.write_text("[Resolve]\nDNSStubListener=no\n", encoding="utf-8")
    left_resolv.symlink_to("/run/systemd/resolve/resolv.conf")

    def site(listed: bool) -> dict[str, int]:
        hosts = json.dumps({"jarvis_feature_hosts": [{"path": str(step), "listed": listed}]})
        run = playbook(play_file, "-i", inventory, "-e", "ansible_connection=local", "-e", hosts, "--tags", "feature-hosts", json=True)
        assert run.returncode == 0, run.output
        return changed(run)

    def restarts() -> int:
        return log.read_text(encoding="utf-8").splitlines().count("restart systemd-resolved")

    for listed, link in ((True, "/run/systemd/resolve/resolv.conf"), (False, "../run/systemd/resolve/stub-resolv.conf")):
        assert site(listed)["worker-1"] == 0 and restarts() == 2 + (not listed)
        assert (dropin.exists() and "DNSStubListener=no" in dropin.read_text(encoding="utf-8"), os.readlink(resolv)) == (listed, link)
        assert site(listed) == {"edge-1": 0, "worker-1": 0, "left-edge": 0} and restarts() == 2 + (not listed)
    assert (left_dropin.exists(), os.readlink(left_resolv)) == (False, "../run/systemd/resolve/stub-resolv.conf")
    assert links.read_text(encoding="utf-8").splitlines() == ["/run/systemd/resolve/resolv.conf"] * 3


def test_resolv_conf_link_does_not_touch_its_target(tmp_path: Path) -> None:
    """A resolv.conf link task points elsewhere, follows its link, or sets owner, group or mode, so every run reports changed once resolved replaces the file."""
    links = [task["ansible.builtin.file"] for step in yaml.safe_load(APP_DNS_HOST.read_text(encoding="utf-8"))
             for task in step["block"] if task.get("ansible.builtin.file", {}).get("state") == "link"]
    assert [(link["src"], link.get("follow")) for link in links] == [
        ("/run/systemd/resolve/resolv.conf", False), ("../run/systemd/resolve/stub-resolv.conf", False)], links
    assert not [link for link in links if link.keys() & {"owner", "group", "mode"}], links

    # The task's own params on a temp link: a first run, and one after resolved replaces its file by rename.
    target, dest = tmp_path / "resolv.conf", tmp_path / "resolv.conf.link"
    target.write_text("nameserver upstream\n", encoding="utf-8")
    dest.symlink_to(target)
    task = {"name": "Link", "ansible.builtin.file": {**links[0], "src": str(target), "dest": str(dest)}}
    play = local_play(tmp_path, f"    - {json.dumps(task)}\n")
    kept = ("st_ino", "st_uid", "st_gid", "st_mode", "st_mtime_ns")
    for replacement in (None, tmp_path / "resolv.conf.new"):
        if replacement:
            replacement.write_text("nameserver replaced\n", encoding="utf-8")
            replacement.replace(target)
        before = target.stat()
        run = playbook(play, *LOCALHOST, json=True)
        assert run.returncode == 0 and changed(run) == {"localhost": 0}, run.output
        assert [getattr(target.stat(), name) for name in kept] == [getattr(before, name) for name in kept]
        assert os.readlink(dest) == str(target)
