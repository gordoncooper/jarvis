"""Test-decrypt one secret for an env. Prints PASS, or FAIL and why; never the secret, nor sops's
own words.

The owner runs this under their own user, never a coding-agent user.
The key file must be mode 0600 and owned by the current uid.
Decrypted secret text is not written to stdout, stderr, logs, or disk.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

from jarvis.env.runtime import EnvError, WrongEnvironment, instance_root, tool
from jarvis.paths import PRODUCT_ROOT
from jarvis.schema.values import env_name_ok

REPO_ROOT = PRODUCT_ROOT

_MODE_0600 = 0o600


def _one_secret(env: str) -> Path | None:
    if not env_name_ok(env):
        return None
    secrets = (instance_root(REPO_ROOT) / "envs" / env / "secrets").resolve()
    if not secrets.is_dir():
        return None
    for path in sorted(secrets.glob("*.sops.yaml")):
        if path.is_file() and path.resolve().parent == secrets:
            return path
    return None


def _decrypt_env(key_file: Path, empty: str) -> dict[str, str]:
    """Pass sops this key file and no other identity: no copied environment, and an empty HOME and XDG_CONFIG_HOME."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": empty,
        "XDG_CONFIG_HOME": empty,
        "TMPDIR": empty,
        "SOPS_AGE_KEY_FILE": str(key_file),
    }


def check(env: str, key_file: Path) -> str | None:
    """None when key_file decrypts one of the env's secrets, else why not; a file that is no key file of yours stops the check."""
    try:
        info = key_file.stat()
    except OSError:
        raise WrongEnvironment(f"{key_file} is missing") from None
    if not key_file.is_file():
        raise WrongEnvironment(f"{key_file} is not a file")
    if info.st_uid != os.getuid():
        raise WrongEnvironment(f"{key_file} is not yours")
    if (info.st_mode & 0o777) != _MODE_0600:
        raise WrongEnvironment(f"{key_file} is mode {info.st_mode & 0o777:04o}, not 0600 (chmod 600 {key_file})")
    secret = _one_secret(env)
    if secret is None:
        return f"envs/{env}/secrets/ holds no sealed file to open"
    sops = tool("sops")
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-check-key-") as empty:
            result = subprocess.run(
                [sops, "decrypt", str(secret)],
                cwd=instance_root(REPO_ROOT),
                env=_decrypt_env(key_file, empty),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    except OSError:
        raise WrongEnvironment("sops could not run") from None
    if result.returncode == 0 and result.stdout.strip():
        return None
    return f"{key_file} does not open envs/{env}/secrets/{secret.name}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis secrets check-key", description=__doc__)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("--key-file", required=True, type=Path, help="Age private key file")
    args = parser.parse_args(argv)
    try:
        problem = check(args.env, args.key_file)
    except EnvError as exc:
        print(f"FAIL {exc}")
        return exc.code
    except Exception:
        # A traceback can quote decrypted bytes. The owner sees FAIL and no more.
        problem = ""
    print("PASS" if problem is None else f"FAIL {problem}".rstrip())
    return 0 if problem is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
