"""The hourly etcd copy's script, with the real restic and rest-server: two copies at once, and a killed run's lock."""

from __future__ import annotations

import os
import secrets
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from conftest import require_cli

from support import REPO_ROOT, free_port, wait_listening

MANIFEST = REPO_ROOT / "core/platform/backups/etcd-snapshots.yaml"


def _container() -> dict:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]


@pytest.fixture
def copy(tmp_path: Path) -> Iterator[tuple[str, dict[str, str]]]:
    """The job's script over one snapshot file, and an environment whose repository, on a rest-server, is made but empty."""
    rest_server, restic = require_cli("rest-server"), require_cli("restic")
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    (snapshots / "etcd-snapshot-1").write_bytes(secrets.token_bytes(1 << 20))
    script = _container()["command"][-1].replace("/snapshots", str(snapshots))
    for key in ("daily", "weekly", "monthly"):
        script = script.replace("${backup_retention_" + key + "}", "1")
    port = free_port()
    server = subprocess.Popen([rest_server, "--path", str(tmp_path / "data"), "--no-auth", "--listen", f"127.0.0.1:{port}"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        wait_listening(port, server)
        env = {**os.environ, "PATH": f"{Path(restic).parent}:{os.environ['PATH']}", "RESTIC_PASSWORD": "throwaway",
               "RESTIC_REPOSITORY": f"rest:http://127.0.0.1:{port}/host-etcd-snapshots", "RESTIC_HOST": "etcd-snapshots",
               "RESTIC_CACHE_DIR": str(tmp_path / "cache")}  # fmt: skip
        subprocess.run([restic, "init"], env=env, capture_output=True, check=True)
        yield script, env
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_copy_has_the_memory_a_grown_repository_takes() -> None:
    """The copy is capped at 256Mi again, where the kernel kills restic partway through a prune or, with many CPUs, a backup."""
    assert _container()["resources"]["limits"]["memory"] == "1Gi"


def test_two_copies_at_once_both_succeed(copy: tuple[str, dict[str, str]], tmp_path: Path) -> None:
    """A second copy started while one runs (the schedule beside a manual run) fails on its lock instead of waiting (--retry-lock)."""
    script, env = copy
    runs = [subprocess.Popen(["sh", "-c", script], env={**env, "RESTIC_CACHE_DIR": str(tmp_path / f"cache-{i}")},
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for i in range(2)]  # fmt: skip
    outputs = [run.communicate(timeout=120)[0] for run in runs]
    assert [run.returncode for run in runs] == [0, 0], outputs


@pytest.mark.parametrize("killed", [pytest.param(True, id="killed"), pytest.param(False, id="running")])
def test_a_copy_clears_the_lock_of_a_killed_run_and_no_other(copy: tuple[str, dict[str, str]], killed: bool) -> None:
    """The exclusive lock of a run killed as it pruned fails every copy after it, or a copy takes a running one's lock away."""
    script, env = copy
    script = script.replace("--retry-lock=10m", "--retry-lock=1s")
    subprocess.run(["sh", "-c", script], env=env, capture_output=True, check=True)

    def locks() -> list[str]:
        return subprocess.run(["restic", "--no-lock", "list", "locks"], env=env, capture_output=True, text=True, check=True).stdout.split()

    # A check takes prune's lock, exclusive, and at 1 KiB/s holds it for longer than the test runs.
    holder = subprocess.Popen(["restic", "--no-cache", "--limit-download=1", "check", "--read-data"], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        deadline = time.monotonic() + 60
        while not (held := locks()):
            assert holder.poll() is None and time.monotonic() < deadline, "restic check took no lock"
            time.sleep(0.1)
        if killed:
            holder.kill()
            holder.wait()
        assert locks() == held
        run = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True, check=False, timeout=120)
        # 11 is restic's exit for a locked repository.
        assert (run.returncode, locks()) == ((0, []) if killed else (11, held)), run.stderr
    finally:
        holder.kill()
        holder.wait()
