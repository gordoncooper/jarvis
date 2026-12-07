"""Shared SOPS encryption helpers (bootstrap-secrets, seal)."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

from jarvis.schema.values import env_name_ok

# A Secret's name, and its namespace's folder: one path segment. Rejects "..", slashes, and uppercase.
_SEGMENT = re.compile(r"^[a-z0-9-]+$")


def secret_path(repo_root: Path, env: str, name: str, namespace: str | None = None) -> Path:
    """Return envs/<env>/secrets/[<namespace>/]<name>.sops.yaml, or refuse before sops runs.

    An app's credential sits in its namespace's folder. The env directory must already
    exist. The resolved file's parent must be that folder, so a symlinked secrets/
    cannot leave the repo.
    """
    segments = (name,) if namespace is None else (name, namespace)
    if not env_name_ok(env) or not all(_SEGMENT.fullmatch(segment) for segment in segments):
        raise SystemExit("refusing env, namespace or name: only [a-z0-9-] segments are allowed")
    root = repo_root.resolve()
    env_dir = root / "envs" / env
    if not env_dir.is_dir():
        raise SystemExit("env folder does not exist")
    folder = Path("secrets") if namespace is None else Path("secrets") / namespace
    expected_parent = env_dir / folder
    destination = expected_parent / f"{name}.sops.yaml"
    if destination.resolve().parent != expected_parent:
        raise SystemExit("refusing a secret path outside envs/<env>/secrets")
    return repo_root / "envs" / env / folder / f"{name}.sops.yaml"


def clear_namespace(path: Path) -> str | None:
    """The namespace a sealed Secret keeps in the clear, or None when it names none or can't be read."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return ((doc if isinstance(doc, dict) else {}).get("metadata") or {}).get("namespace")


class SopsError(Exception):
    """sops failed; the message names what it was doing and gives sops's own reason."""


def reason(result: subprocess.CompletedProcess[str]) -> str:
    """sops's own reason for a failed run: all it printed, on one line (a failed decrypt's cause comes
    before its generic tail). sops prints no secret value on a failure."""
    lines = [line.strip() for line in (result.stderr or result.stdout or "").splitlines() if line.strip()]
    return " ".join(lines) or f"exit status {result.returncode}"


def require_sops() -> str:
    sops = shutil.which("sops")
    if not sops:
        raise SystemExit(
            "sops not found on PATH; install sops (https://github.com/getsops/sops) "
            "and age (https://github.com/FiloSottile/age) for the age backend"
        )
    return sops


def encrypt_secret_to_file(
    *,
    repo_root: Path,
    env: str,
    name: str,
    document: dict,
    sops_bin: str,
    namespace: str | None = None,
) -> None:
    """Write an encrypted Secret manifest under envs/<env>/secrets/[<namespace>/].

    Plaintext is piped to sops on stdin and is not written to disk. The
    ciphertext is renamed into place so a failed encrypt leaves no target file.
    """
    destination = secret_path(repo_root, env, name, namespace).resolve()
    repo_root = repo_root.resolve()
    override = destination.relative_to(repo_root).as_posix()
    payload = yaml.safe_dump(document, sort_keys=False)

    result = subprocess.run(
        [sops_bin, "encrypt", f"--filename-override={override}", "/dev/stdin"],
        cwd=repo_root,
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SopsError(f"sops could not encrypt {override}: {reason(result)}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    enc_tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            delete=False,
            dir=destination.parent,
            prefix=".sops-",
            suffix=".yaml",
        ) as enc_tmp:
            enc_tmp.write(result.stdout)
            enc_tmp_path = Path(enc_tmp.name)
        enc_tmp_path.replace(destination)
    finally:
        if enc_tmp_path is not None and enc_tmp_path.exists():
            enc_tmp_path.unlink(missing_ok=True)
