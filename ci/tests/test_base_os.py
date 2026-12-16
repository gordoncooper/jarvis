"""base-os Ansible role (chrony's NTS switch, the pending-reboot warning) and App DNS's host step (core/feature/app-dns/host.yml)."""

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
    ansible_render_template,
    changed,
    fake_systemctl,
    fake_tool,
    load_ansible,
    local_play,
    playbook,
    ran,
    role_tasks,
)
from conftest import require_cli

ROLE_DIR = ANSIBLE_DIR / "roles" / "base-os"
APP_DNS_HOST = ANSIBLE_DIR.parents[1] / "core" / "feature" / "app-dns" / "host.yml"


def _chrony(nts: bool | str) -> str:
    variables = {"ntp_pools": ["time.example", "lan.example"], "chrony_nts": nts}
    return ansible_render_template("chrony.conf.j2", variables, templates_dir=ROLE_DIR / "templates")


def _pools(chrony: str) -> list[str]:
    return [line for line in chrony.splitlines() if line.startswith("pool ")]


def test_chrony_nts_off_renders_pools_without_nts() -> None:
    """chrony_nts off, or the string false, still renders NTS, so chrony gets no time from a LAN source without it."""
    on, off, string_off = _chrony(True), _chrony(False), _chrony("false")
    assert _pools(on) == ["pool time.example iburst maxsources 4 nts", "pool lan.example iburst maxsources 4 nts"]
    assert "4460/tcp" in on, on
    assert _pools(off) == ["pool time.example iburst maxsources 4", "pool lan.example iburst maxsources 4"]
    assert "nts" not in off.lower().replace("ntsdumpdir", "") and "4460/tcp" not in off, off
    assert string_off == off


def test_chrony_template_notifies_restart_only_when_changed(tmp_path: Path) -> None:
    """chrony restarts with its config unchanged, or not when it changes, or a run touches another unit."""
    require_cli("ansible-playbook")
    bin_dir = tmp_path / "bin"
    fake_tool(bin_dir, "chronyd", "#!/bin/sh\nexit 0\n")
    log = fake_systemctl(bin_dir)
    # The template module chowns the file it writes, and the role's root:root would need become.
    owner = {"chrony_config_owner": getpass.getuser(), "chrony_config_group": grp.getgrgid(os.getgid()).gr_name}
    variables = {"chrony_config_dir": str(tmp_path), **owner, "ntp_pools": ["time.example"], "chrony_nts": True}
    play = local_play(tmp_path, role_tasks("base-os", "chrony.yml"), bin_dir=bin_dir, vars=variables)

    first = playbook(play, *LOCALHOST, json=True)
    assert first.returncode == 0, first.output
    assert _pools((tmp_path / "chrony.conf").read_text(encoding="utf-8")) == ["pool time.example iburst maxsources 4 nts"]
    calls = log.read_text(encoding="utf-8").splitlines()
    # show is the systemd module reading the unit's state; every other call changes a unit.
    assert [call for call in calls if not call.startswith("show ")] == ["restart chrony"], calls

    for flags in ((), ("--check",)):
        again = playbook(play, *LOCALHOST, *flags, json=True)
        assert again.returncode == 0 and changed(again) == {"localhost": 0}, again.output
    assert log.read_text(encoding="utf-8").splitlines() == calls


@pytest.mark.parametrize(("flags", "lost"), [pytest.param((), "ok", id="apply"), pytest.param(("--check",), "skipped", id="check")])
def test_a_host_whose_chrony_syncs_to_no_pool_warns_and_goes_on(tmp_path: Path, flags: tuple[str, ...], lost: str) -> None:
    """jarvis site's base-os play says nothing of a node whose chrony reaches no pool, warns of a synced one, or stops."""
    require_cli("ansible-playbook")
    # chronyc waitsync's exit: 0 once synced, 1 when it gives up.
    fake_tool(tmp_path / "bin", "chronyc", '#!/bin/sh\n[ "$1" = waitsync ] && [ -e "$CHRONY_SYNCED" ]\n')
    (tmp_path / "synced-node").touch()
    [base_os] = [play for play in load_ansible("site.yml") if play.get("roles") == ["base-os"]]
    tasks = "".join(f"    - {json.dumps({**task, 'environment': {'CHRONY_SYNCED': str(tmp_path / '{{ inventory_hostname }}')}})}\n"
                    for task in base_os["post_tasks"])
    play = local_play(tmp_path, tasks, hosts="all", bin_dir=tmp_path / "bin", vars={"ntp_pools": ["time.example"], "chrony_nts": True})

    run = playbook(play, "-i", "lost-node,synced-node,", "-e", "ansible_connection=local", *flags, json=True)
    assert run.returncode == 0, run.output
    assert ran(run, "Warn where chrony synced to no pool") == {"lost-node": lost, "synced-node": "skipped"}
    assert ("WARN chrony on lost-node synced to none of ntp_pools (time.example)" in run.output) == (lost == "ok"), run.output


@pytest.mark.parametrize("flags", [pytest.param((), id="apply"), pytest.param(("--check",), id="check")])
def test_pending_reboot_warns_only_the_host_that_needs_one(tmp_path: Path, flags: tuple[str, ...]) -> None:
    """REBOOT PENDING goes missing for a host with the reboot-required file, or shows for one without."""
    require_cli("ansible-playbook")
    (tmp_path / "stale-node").touch()
    reboot_required = {"base_os_reboot_required_path": str(tmp_path / "{{ inventory_hostname }}"), "jarvis_env": "env-00"}
    play = local_play(tmp_path, role_tasks("base-os", "reboot-required.yml"), hosts="all", vars=reboot_required)

    run = playbook(play, "-i", "stale-node,fresh-node,", "-e", "ansible_connection=local", *flags, json=True)
    assert run.returncode == 0, run.output
    assert ran(run, "Warn that this host needs a reboot") == {"stale-node": "ok", "fresh-node": "skipped"}
    assert "REBOOT PENDING on stale-node:" in run.output and "REBOOT PENDING on fresh-node" not in run.output, run.output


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
        run = playbook(play_file, "-i", inventory, "-e", "ansible_connection=local", "-e", hosts, "--tags", "resolved", json=True)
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
