"""age-key-check prints PASS, or FAIL and why the key was refused before the decrypt, and never the decrypted secret."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import require_cli

import support
from jarvis.secrets import age, age_key_check, sops

_SENTINEL = "sentinel-plaintext-9f3c2a7b"


def _holding(root: Path, needle: bytes) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file() and needle in path.read_bytes()]


@pytest.mark.parametrize("rescue", [pytest.param(None, id="no-default-key"), pytest.param("home", id="default-key-in-home"),
                                    pytest.param("environment", id="key-in-environment")])  # fmt: skip
def test_right_key_passes_and_wrong_key_fails_without_plaintext(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], rescue: str | None
) -> None:
    """Rule: the env's key prints PASS and another key FAIL naming the file it could not open, even with the env's key
    in the per-user default location (5c736a5) or in the caller's environment, and neither prints anything else or
    leaves the plaintext anywhere."""
    right = support.sealing_root(tmp_path, monkeypatch)
    wrong = tmp_path / "wrong.txt"
    age.create_key(wrong)
    (tmp_path / "envs" / "env-test").mkdir(parents=True)
    sops.encrypt_secret_to_file(repo_root=tmp_path, env="env-test", name="app", sops_bin=require_cli("sops"),
                                document={"stringData": {"token": _SENTINEL}})  # fmt: skip
    if rescue == "environment":
        monkeypatch.setenv("SOPS_AGE_KEY", right.read_text(encoding="utf-8"))
    if rescue == "home":
        home = tmp_path / "home"
        (home / ".config" / "sops" / "age").mkdir(parents=True)
        (home / ".config" / "sops" / "age" / "keys.txt").write_bytes(right.read_bytes())
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    needle = _SENTINEL.encode()
    assert _holding(tmp_path, needle) == []

    assert age_key_check.main(["--env", "env-test", "--key-file", str(right)]) == 0
    assert capfd.readouterr() == ("PASS\n", "")
    assert age_key_check.main(["--env", "env-test", "--key-file", str(wrong)]) == 1
    # capfd reads the process fds. A sops stderr leak, including plaintext, fails here.
    assert capfd.readouterr() == (f"FAIL {wrong} does not open envs/env-test/secrets/app.sops.yaml\n", "")
    assert _holding(tmp_path, needle) == []


@pytest.mark.parametrize(
    ("mode", "other_owner", "secret", "sops_ran", "cause"),
    [
        *(pytest.param(mode, False, True, False, f"{{key}} is mode {mode:04o}, not 0600 (chmod 600 {{key}})", id=f"mode-{mode:o}")
          for mode in (0o640, 0o620, 0o604, 0o602, 0o700, 0o670, 0o601)),
        pytest.param(0o600, True, True, False, "{key} is not yours", id="other-owner"),
        pytest.param(0o600, False, False, False, "envs/env-test/secrets/ holds no sealed file to open", id="no-secrets"),
        pytest.param(None, False, True, False, "{key} is missing", id="no-key-file"),
        pytest.param("folder", False, True, False, "{key} is not a file", id="key-is-a-folder"),
        pytest.param(0o600, False, True, True, "{key} does not open envs/env-test/secrets/app.sops.yaml", id="sops-runs"),
    ],
)  # fmt: skip
def test_key_check_fails_before_sops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], mode: int | str | None,
    other_owner: bool, secret: bool, sops_ran: bool, cause: str,
) -> None:  # fmt: skip
    """Rule: a key file missing, not a file, not mode 0600 or not the runner's, or an env with no secret, prints FAIL
    and its cause before sops runs."""
    monkeypatch.setenv("INSTANCE", str(tmp_path))
    bin_dir, marker = support.marker_sops(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "envs" / "env-test").mkdir(parents=True)
    if secret:
        (tmp_path / "envs" / "env-test" / "secrets").mkdir()
        (tmp_path / "envs" / "env-test" / "secrets" / "app.sops.yaml").write_text("fake-ciphertext\n", encoding="utf-8")
    key = tmp_path / "key.txt"
    if mode == "folder":
        key.mkdir()
    elif mode is not None:
        age.create_key(key)
        key.chmod(mode)
    owner = os.getuid() + other_owner
    monkeypatch.setattr(age_key_check.os, "getuid", lambda: owner)

    assert age_key_check.main(["--env", "env-test", "--key-file", str(key)]) == 1

    assert capfd.readouterr() == (f"FAIL {cause.format(key=key)}\n", "")
    assert marker.exists() is sops_ran


@pytest.mark.parametrize(
    ("sops_script", "cause"),
    [
        pytest.param(None, "sops is not on PATH (run jarvis doctor)", id="no-sops"),
        pytest.param("#!/nonexistent/interpreter\n", "sops could not run", id="sops-does-not-start"),
    ],
)  # fmt: skip
def test_key_check_names_a_sops_it_cannot_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
                                              sops_script: str | None, cause: str) -> None:
    """Rule: a sound key file and a sealed file, but no sops to run or one that does not start, prints FAIL and that
    cause."""
    monkeypatch.setenv("INSTANCE", str(tmp_path))
    (tmp_path / "envs" / "env-test" / "secrets").mkdir(parents=True)
    (tmp_path / "envs" / "env-test" / "secrets" / "app.sops.yaml").write_text("fake-ciphertext\n", encoding="utf-8")
    key = tmp_path / "key.txt"
    age.create_key(key)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if sops_script is not None:
        (bin_dir / "sops").write_text(sops_script, encoding="utf-8")
        (bin_dir / "sops").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))

    assert age_key_check.main(["--env", "env-test", "--key-file", str(key)]) == 1

    assert capfd.readouterr() == (f"FAIL {cause}\n", "")


def test_an_error_in_the_check_prints_only_fail(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    """Rule: an error inside the check prints FAIL and no traceback, which could quote decrypted bytes."""

    def check(env: str, key_file: Path) -> str | None:
        raise RuntimeError(_SENTINEL)

    monkeypatch.setattr(age_key_check, "check", check)
    assert age_key_check.main(["--env", "env-test", "--key-file", "key.txt"]) == 1

    assert capfd.readouterr() == ("FAIL\n", "")


@pytest.mark.parametrize("make", [lambda path: age.create_key(path), lambda path: age.new_key_in_memory()],
                         ids=["to-a-file", "in-memory"])
def test_an_age_keygen_too_old_for_pq_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make) -> None:
    """Rule: making a key fails with age-keygen's own words, so one older than 1.3.0, which has no -pq flag, names it
    rather than failing as only "age-keygen failed"."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # What age 1.2.1's age-keygen prints for -pq=false: Go's flag package, then its usage.
    (bin_dir / "age-keygen").write_text("#!/bin/sh\necho 'flag provided but not defined: -pq' >&2\necho 'Usage:' >&2\nexit 2\n",
                                        encoding="utf-8")
    (bin_dir / "age-keygen").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    with pytest.raises(age.AgeError) as raised:
        make(tmp_path / "keys.txt")
    assert str(raised.value) == "age-keygen failed: flag provided but not defined: -pq"
