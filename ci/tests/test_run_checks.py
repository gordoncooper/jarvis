"""run-checks runs every listed check, reports each failure, and fails if any failed."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from support import REPO_ROOT, copy_sample, git, set_switches


@pytest.mark.parametrize(
    ("checks", "failed"),
    [
        pytest.param({"first": 1, "second": 0, "third": 1, "fourth": 0}, ["first", "third"], id="two-fail"),
        pytest.param({"first": 0, "last": 3}, ["last"], id="last-fails"),
        pytest.param({"first": 0, "second": 0}, [], id="all-pass"),
    ],
)
def test_every_check_runs_and_any_failure_fails_the_run(tmp_path: Path, checks: dict[str, int], failed: list[str]) -> None:
    """run-checks runs every listed check, also after one fails, names each that failed, and then fails (#156)."""
    root = tmp_path / "repo"
    (root / "ci" / "checks").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "ci" / "run-checks", root / "ci" / "run-checks")
    (root / "ci" / "rule-checks.txt").write_text("\n".join(checks) + "\n", encoding="utf-8")
    for name, code in checks.items():
        check = root / "ci" / "checks" / name
        check.write_text(f"#!/usr/bin/env bash\necho ran-{name}\nexit {code}\n", encoding="utf-8")
        check.chmod(0o755)
    # Outside GitHub Actions run-checks prints no ::group:: lines around each check.
    proc = subprocess.run(["bash", str(root / "ci" / "run-checks")], capture_output=True, text=True, check=False,
                          env={**os.environ, "GITHUB_ACTIONS": ""})  # fmt: skip
    summary = [f"failing checks ({len(failed)}): {' '.join(failed)}"] if failed else []
    assert (proc.returncode, proc.stdout, proc.stderr.splitlines()) == (
        1 if failed else 0, "".join(f"ran-{name}\n" for name in checks), [*(f"check failed: {name}" for name in failed), *summary])


def test_validate_skips_what_reads_the_env_once_env_schema_fails(tmp_path: Path, monkeypatch, capsys) -> None:
    """A check that reads the env runs after env-schema fails, or the secret scan stops running."""
    from jarvis.env import validate

    ran: list[str] = []

    def check(name: str):
        def run(instance: Path) -> list[str]:
            ran.append(name)
            return ["it broke"] if name == "env-schema" else []

        return run

    monkeypatch.setattr(validate, "CHECKS", {name: check(name) for name in validate.CHECKS})
    assert validate.run(tmp_path) == 1
    assert ran == ["env-schema", "secret-scan"]
    assert capsys.readouterr().out == "".join(
        "FAIL env-schema\n  it broke\n" if name == "env-schema" else "PASS secret-scan\n" if name == "secret-scan"
        else f"SKIP {name}: env-schema failed\n" for name in validate.CHECKS)  # fmt: skip


def test_a_check_run_alone_names_the_tool_it_lacks(tmp_path: Path, monkeypatch, capsys) -> None:
    """One check by name, as core's CI runs it, ends in a traceback without its tool, or exits as if it had failed."""
    from jarvis.env import validate

    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    assert validate.main(["--only", "secret-scan"]) == 4
    assert capsys.readouterr() == ("", "FAIL validate: gitleaks is not on PATH (run jarvis doctor)\n")


def test_a_missing_sealed_file_fails_validate_once_and_names_its_command(tmp_path: Path, capsys) -> None:
    """Alerts on without its sealed file fails other than once, in env-schema, naming the command that seals it."""
    from jarvis.env import validate

    root = copy_sample(tmp_path)
    set_switches(root / "envs" / "env-00", features=["alerts"])
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "sample")
    assert validate.run(root) == 1
    assert capsys.readouterr().out.splitlines() == [
        "FAIL env-schema",
        "  env-00: values/switches.yaml lists alerts, missing required file envs/env-00/secrets/alerts-notify.sops.yaml;"
        " seal it with jarvis secrets encrypt --env env-00 --name alerts-notify <manifest>",
        *(f"SKIP {name}: env-schema failed" for name in validate.CHECKS if name not in ("env-schema", "secret-scan")),
        "PASS secret-scan",
    ]


def test_validate_runs_every_env_check_and_names_each_failure(tmp_path: Path, monkeypatch, capsys) -> None:
    """jarvis validate runs every env-level check on the instance, in order, names each failure, and fails."""
    from jarvis.env import validate

    ran: list[tuple[str, Path]] = []

    def check(name: str):
        def run(instance: Path) -> list[str]:
            ran.append((name, instance))
            return ["it broke"] if name == "policies" else []

        return run

    monkeypatch.setattr(validate, "CHECKS", {name: check(name) for name in validate.CHECKS})
    assert validate.run(tmp_path) == 1
    assert ran == [(name, tmp_path) for name in validate.CHECKS]
    assert capsys.readouterr().out == "".join(
        "FAIL policies\n  it broke\n" if name == "policies" else f"PASS {name}\n" for name in validate.CHECKS)
