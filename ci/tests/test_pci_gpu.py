"""The GPU fact check: PCI vendor files live behind symlinks."""

from __future__ import annotations

from pathlib import Path

import pytest
from ansible_role_proof import REPO_ROOT, failed_task, playbook, said
from conftest import require_cli

FIXTURE_DIR = REPO_ROOT / "ci" / "tests" / "fixtures" / "gpu-assert"
NVIDIA = "0x10de\n"
OTHER = "0x8086\n"


def _sysfs(root: Path, vendor: str) -> Path:
    devices = root / "devices"
    real = root / "real" / "0000:01:00.0"
    real.mkdir(parents=True)
    (real / "vendor").write_text(vendor, encoding="utf-8")
    devices.mkdir()
    (devices / "0000:01:00.0").symlink_to("../real/0000:01:00.0", target_is_directory=True)
    return devices


@pytest.mark.parametrize(
    ("vendor", "hosts", "warns"),
    [
        (NVIDIA, "hosts.yml", False),  # the vendor file sits behind a symlink
        (OTHER, "hosts-no-gpu.yml", False),  # only hosts declared gpu need an NVIDIA device
        (None, "hosts.yml", True),  # no PCI devices at all
        (OTHER, "hosts.yml", True),
    ],
    ids=["nvidia-behind-link", "not-a-gpu-host", "no-pci-devices", "other-vendor"],
)
def test_a_gpu_host_without_an_nvidia_device_behind_the_sysfs_links_warns(tmp_path: Path, vendor, hosts, warns: bool) -> None:
    """Rule: a host in the gpu group with no NVIDIA vendor id among its PCI devices, read through the sysfs links, gets a
    WARN and the run goes on; one with an NVIDIA device, or a host outside the group, gets none."""
    require_cli("ansible-playbook")
    devices = _sysfs(tmp_path, vendor) if vendor else tmp_path / "devices"
    devices.mkdir(exist_ok=True)
    run = playbook(FIXTURE_DIR / "play.yml", "-i", FIXTURE_DIR / hosts, "-e", f"node_pci_devices_path={devices}", json=True)
    host = "gpu-host" if hosts == "hosts.yml" else "worker-host"
    warned = f"WARN gpu host {host} has no NVIDIA device. Going on: GPU pods will find none on it." if warns else "skipped"
    assert (run.returncode, failed_task(run), said(run, "Warn of a declared gpu host without an NVIDIA device")) == (
        0, None, {host: warned}), run.output
