"""The gpu feature's host step (core/feature/gpu/host.yml) with dpkg, apt and uname faked on PATH, through jarvis node apply's feature play."""

from __future__ import annotations

import getpass
import grp
import json
import os
import sys
from pathlib import Path

import yaml
from ansible_role_proof import ANSIBLE_DIR, changed, fake_tool, load_ansible, playbook, said
from conftest import require_cli

GPU_HOST = ANSIBLE_DIR.parents[1] / "core" / "feature" / "gpu" / "host.yml"


def _fake_apt(task: dict) -> dict:
    """The apt module reads python-apt, not apt-get, so the step's apt tasks run the fake's apt-get with the same names."""
    apt = task.pop("ansible.builtin.apt", None)
    if apt is None:
        return task
    verb = "purge" if apt.get("state") == "absent" else "install"
    return {**task, "vars": {**task.get("vars", {}), "_names": apt["name"]},
            "ansible.builtin.command": {"argv": f"{{{{ ['apt-get', '{verb}', '-y'] + _names }}}}"},
            "changed_when": f"'Setting up' in {task['register']}.stdout" if "register" in task else True}

# One host's packages: dpkg's (name -> [want, source]) and the archive's (name -> [source, depends, has an update]).
_FAKE = r"""
import json, os, sys
from pathlib import Path

path = Path(os.environ["FAKE_HOST"])
host = json.loads(path.read_text(encoding="utf-8"))
tool, args = Path(sys.argv[0]).name, sys.argv[1:]
with path.with_name("calls.log").open("a", encoding="utf-8") as log:
    log.write(" ".join([tool, *args]).replace("\n", "\\n") + "\n")
words = [arg for at, arg in enumerate(args) if not arg.startswith("-") and (at == 0 or args[at - 1] != "-o")]
dpkg, archive = host["dpkg"], host["archive"]
if tool == "uname":
    print(host["kernel"])
elif tool == "dpkg-query":
    print("".join(f"{want} installed {source} {name}\n" for name, (want, source) in sorted(dpkg.items())), end="")
elif tool == "apt-mark":
    for name in words[1:]:
        dpkg[name][0] = "hold" if words[0] == "hold" else "install"
elif words[0] == "install" and "-s" in args:
    # As apt does, a held update lists what it brings in too, such as a new kernel's image.
    updates = [name for name in words[1:] if archive[name][2]]
    news = [each for name in updates for each in archive[name][1] if each not in dpkg]
    print("".join(f"Inst {name} [1] (2 Ubuntu:26.04/resolute-updates [amd64])\n" for name in updates + news), end="")
elif words[0] == "install":
    wanted = list(words[1:])
    while wanted:
        name = wanted.pop()
        if name not in dpkg:
            print(f"Setting up {name}")
        dpkg.setdefault(name, ["install", archive[name][0]])
        wanted += [each for each in archive[name][1] if each not in dpkg]
elif words[0] == "purge":
    gone = set(words[1:])
    while left := {name for name in dpkg if name not in gone and gone & set(archive.get(name, ["", []])[1])}:
        gone |= left
    if [name for name in gone if dpkg[name][0] == "hold"]:
        sys.exit("E: Held packages were changed")
    host["dpkg"] = {name: each for name, each in dpkg.items() if name not in gone}
path.write_text(json.dumps(host), encoding="utf-8")
"""
DRIVER = "nvidia-graphics-drivers-580-server"
MODULES = "linux-modules-nvidia-580-server-open-generic"
ABI_MODULES = "linux-modules-nvidia-580-server-open-7.0.0-48-generic"
FIRMWARE = "nvidia-firmware-580-server-580.196.07"
NEW_IMAGE = "linux-image-7.0.0-49-generic"
# Ubuntu's archive as the three packages pull it (no recommends), less two libraries from other sources.
ARCHIVE = {
    MODULES: ["linux-restricted-modules", [ABI_MODULES], False],
    ABI_MODULES: ["linux-restricted-signatures", ["nvidia-kernel-common-580-server"], False],
    "nvidia-headless-no-dkms-580-server-open": [DRIVER, ["nvidia-kernel-common-580-server", "libnvidia-compute-580-server",
                                                         "nvidia-kernel-source-580-server-open", "libpciaccess0"], False],
    "nvidia-kernel-common-580-server": [DRIVER, [FIRMWARE], False],
    FIRMWARE: [DRIVER, [], False],
    "nvidia-kernel-source-580-server-open": [DRIVER, [], False],
    "libnvidia-compute-580-server": [DRIVER, [], True],
    "nvidia-utils-580-server": [DRIVER, ["libnvidia-compute-580-server"], False],
    "libpciaccess0": ["libpciaccess", [], False],
    "linux-generic": ["linux-meta", ["linux-image-generic"], True],
    "linux-image-generic": ["linux-meta", [NEW_IMAGE], True],
    NEW_IMAGE: ["linux-signed", [], False],
    "tmux": ["tmux", [], True],
}
KERNEL = {"linux-generic": ["install", "linux-meta"], "linux-image-generic": ["install", "linux-meta"],
          "tmux": ["install", "tmux"]}
# What it holds on a gpu host: the driver's source, the modules' metapackage and the kernel's, none named for a version or ABI.
KEPT = ["libnvidia-compute-580-server", "linux-generic", "linux-image-generic", MODULES, "nvidia-headless-no-dkms-580-server-open",
        "nvidia-kernel-common-580-server", "nvidia-kernel-source-580-server-open", "nvidia-utils-580-server"]
INSTALL = f"apt-get install -y {MODULES} nvidia-headless-no-dkms-580-server-open nvidia-utils-580-server"
READS = ["uname -r", r"dpkg-query -W -f=${db:Status-Want} ${db:Status-Status} ${source:Package} ${Package}\n"]


def test_the_gpu_host_step_installs_holds_and_undoes_itself(tmp_path: Path) -> None:
    """A gpu host misses the driver, its holds or its reboot line; a second run changes something; another host or kernel is touched; or the step's undo leaves a hold, the driver or its record."""
    require_cli("ansible-playbook")
    bin_dir = tmp_path / "bin"
    for tool in ("uname", "dpkg-query", "apt-get", "apt-mark"):
        fake_tool(bin_dir, tool, f"#!{sys.executable}\n{_FAKE}")
    hosts = {"gpu-1": "7.0.0-48-generic", "gpu-2": "7.0.0-48-generic", "low-1": "7.0.0-48-lowlatency", "wk-1": "7.0.0-48-generic"}
    for name, kernel in hosts.items():
        (tmp_path / name / "etc").mkdir(parents=True)
        # wk-1 runs its operator's own NVIDIA driver, which the step leaves alone.
        own = {"nvidia-utils-580-server": ["hold", DRIVER]} if name == "wk-1" else {}
        (tmp_path / name / "host.json").write_text(json.dumps({"kernel": kernel, "dpkg": {**KERNEL, **own}, "archive": ARCHIVE}),
                                                  encoding="utf-8")
    [block] = yaml.safe_load(GPU_HOST.read_text(encoding="utf-8").replace("/etc/", f"{tmp_path}/{{{{ inventory_hostname }}}}/etc/")
                             .replace("owner: root", f"owner: {getpass.getuser()}")
                             .replace("group: root", f"group: {grp.getgrgid(os.getgid()).gr_name}"))
    (step := tmp_path / "host.yml").write_text(yaml.safe_dump([{**block, "block": [_fake_apt(task) for task in block["block"]]}]),
                                               encoding="utf-8")
    [play] = [play for play in load_ansible("site.yml") if play["name"] == "Feature host steps"]
    host_file = f"{tmp_path}/{{{{ inventory_hostname }}}}/host.json"
    (play_file := tmp_path / "play.yml").write_text(yaml.safe_dump([{
        **play, "become": False, "environment": {"PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_HOST": host_file}}]), encoding="utf-8")

    def site(listed: bool, gpu: str) -> tuple[dict[str, int], dict[str, list[str]], dict[str, list[str]]]:
        (inventory := tmp_path / "hosts.ini").write_text(f"[gpu]\n{gpu}\n[workers]\n" + "\n".join(hosts) + "\n", encoding="utf-8")
        for name in hosts:
            (tmp_path / name / "calls.log").write_text("", encoding="utf-8")
        extra = {"jarvis_feature_hosts": [{"path": str(step), "listed": listed}], "apt_lock_timeout": 600, "jarvis_env": "env-00"}
        run = playbook(play_file, "-i", inventory, "-e", "ansible_connection=local", "-e", json.dumps(extra), json=True)
        assert run.returncode == 0, run.output
        calls = {name: (tmp_path / name / "calls.log").read_text(encoding="utf-8").split("\n")[:-1] for name in hosts}
        told = [said(run, task) for task in ("Warn of a kernel the driver isn't installed for", "Say the new driver needs a reboot",
                                             "Say what waits for jarvis node update")]
        return changed(run), calls, {name: [each[name] for each in told if each[name] != "skipped"] for name in hosts}

    def state(name: str) -> tuple[dict, str | None]:
        holds = tmp_path / name / "etc" / "jarvis" / "holds"
        dpkg = json.loads((tmp_path / name / "host.json").read_text(encoding="utf-8"))["dpkg"]
        return dpkg, holds.read_text(encoding="utf-8") if holds.exists() else None

    simulate = "apt-get -s --allow-change-held-packages install --only-upgrade " + " ".join(KEPT)
    hold = "apt-mark -o DPkg::Lock::Timeout=600 hold " + " ".join(KEPT)
    unheld = {name: ["install", ARCHIVE[name][0]] for name in (ABI_MODULES, FIRMWARE, "libpciaccess0", "tmux")}
    held = {name: ["hold", ARCHIVE[name][0]] for name in KEPT} | unheld
    waits = "gpu host {}: 3 held updates wait for jarvis node update: libnvidia-compute-580-server, linux-generic, linux-image-generic"
    reboot = "REBOOT PENDING on {}: NVIDIA's driver is installed, and loads at the next boot. Run jarvis node update --env env-00."
    first, calls, lines = site(True, "gpu-1\ngpu-2\nlow-1")
    assert calls == {**{name: [READS[0], INSTALL, READS[1], hold, simulate] for name in ("gpu-1", "gpu-2")},
                     "low-1": READS[:1], "wk-1": []}
    warned = ("WARN gpu host low-1 runs kernel 7.0.0-48-lowlatency: core installs NVIDIA's driver only for the -generic flavour."
              " Going on without it.")
    assert lines == {"gpu-1": [reboot.format("gpu-1"), waits.format("gpu-1")], "gpu-2": [reboot.format("gpu-2"), waits.format("gpu-2")],
                     "low-1": [warned], "wk-1": []}
    assert [state(name) for name in hosts] == [(held, "\n".join(KEPT) + "\n")] * 2 + [
        (KERNEL, None), ({**KERNEL, "nvidia-utils-580-server": ["hold", DRIVER]}, None)]
    assert first == {"gpu-1": 4, "gpu-2": 4, "low-1": 0, "wk-1": 0}

    again, calls, lines = site(True, "gpu-1\ngpu-2\nlow-1")
    assert (again, calls["gpu-1"]) == ({name: 0 for name in hosts}, [*READS, INSTALL, READS[1], simulate])
    assert lines == {"gpu-1": [waits.format("gpu-1")], "gpu-2": [waits.format("gpu-2")], "low-1": [warned], "wk-1": []}

    purge = "apt-get purge -y " + " ".join(name for name in KEPT if ARCHIVE[name][0] != "linux-meta")
    # The kernel's metapackages stay, and so do the driver's dependencies, for apt autoremove.
    gone = {name: ["install", ARCHIVE[name][0]] for name in ("linux-generic", "linux-image-generic", FIRMWARE, "libpciaccess0", "tmux")}
    undo = [READS[1], "apt-mark -o DPkg::Lock::Timeout=600 unhold " + " ".join(KEPT), purge]
    # gpu-2 loses its role, then the feature goes; gpu-2's second undo is a run with nothing to undo.
    for listed, undone, kept in ((True, "gpu-2", {"gpu-1": [*READS, INSTALL, READS[1], simulate], "low-1": READS[:1]}), (False, "gpu-1", {})):
        off, calls, _ = site(listed, "gpu-1\nlow-1")
        assert (off, calls) == ({name: 3 if name == undone else 0 for name in hosts},
                                {name: [] for name in hosts} | kept | {undone: undo})
        assert state(undone) == (gone, None)
