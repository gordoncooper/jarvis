"""Test harness. pytest.ini puts the repo root on the path, so tests import the jarvis package."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

# The tests run the venv's Ansible, the pinned one, before any the machine has (CI's runner image ships one).
os.environ["PATH"] = f"{Path(sys.prefix) / 'bin'}{os.pathsep}{os.environ['PATH']}"

# Background git maintenance holds locks inside a test's repo while the test deletes it, and a
# commit a test makes (support.git) needs an identity: a fixture one.
_count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
for _key, _value in (("maintenance.auto", "false"), ("gc.auto", "0"), ("user.email", "fixture@example.com"), ("user.name", "fixture")):
    os.environ[f"GIT_CONFIG_KEY_{_count}"] = _key
    os.environ[f"GIT_CONFIG_VALUE_{_count}"] = _value
    _count += 1
os.environ["GIT_CONFIG_COUNT"] = str(_count)

# Every test reads env trees against this checkout's core; a test with its own core trees swaps
# it with support.core_at.
import sample  # noqa: E402

# The default APPS_REPO: the fixture apps repository, tagged at the pins the sample env lists.
if not os.environ.get("INSTANCE") and "APPS_REPO" not in os.environ:
    os.environ["APPS_REPO"] = str(sample.fixture_apps_checkout())


# The test files that run ansible-playbook, over half the suite's time, in two halves of about equal time that CI runs side by side.
ROLE_PROOFS = {
    "test_k3s.py": "roles_k3s",
    "test_preflight.py": "roles_k3s",
    "test_ansible_operator_tags.py": "roles_others",
    "test_base_os.py": "roles_others",
    "test_env_shapes.py": "roles_others",
    "test_flux_operator.py": "roles_others",
    "test_gpu_host.py": "roles_others",
    "test_inventory_roles.py": "roles_others",
    "test_kubeconfig.py": "roles_others",
    "test_node_plays.py": "roles_others",
    "test_pci_gpu.py": "roles_others",
}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if half := ROLE_PROOFS.get(item.path.name):
            item.add_marker(pytest.mark.roles)
            item.add_marker(getattr(pytest.mark, half))


@pytest.fixture(autouse=True)
def _own_environment():
    """Undo what a test sets in os.environ (the CLI sets INSTANCE, PATH and more), so it never reaches a later test on the same worker."""
    with mock.patch.dict(os.environ):
        yield


@pytest.fixture(scope="session")
def example_copy(tmp_path_factory: pytest.TempPathFactory):
    """One bootstrapped copy of the sample env with every feature, for the structural env rules and test_flux_entry.py."""
    from support import bootstrap_example_copy

    return bootstrap_example_copy(tmp_path_factory.mktemp("example-copy"), features=sample.ALL_FEATURES)


def ci_mode() -> bool:
    return os.environ.get("CI", "").lower() in {"1", "true", "yes"}


def pytest_report_header() -> list[str]:
    """CI's log says which Ansible its tests run."""
    return subprocess.run(["ansible", "--version"], capture_output=True, text=True, check=True).stdout.splitlines() if ci_mode() else []


def require_cli(name: str) -> str:
    path = shutil.which(name)
    if path:
        return path
    message = f"{name} not found on PATH (run make deps)"
    if ci_mode():
        pytest.fail(f"{message} — required in CI")
    pytest.skip(message)
