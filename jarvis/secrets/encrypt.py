"""Encrypt a plaintext Kubernetes Secret manifest into envs/<env>/secrets/."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from jarvis.env.runtime import instance_root
from jarvis.paths import PRODUCT_ROOT
from jarvis.secrets import sops as _sops

REPO_ROOT = PRODUCT_ROOT


def _repo_root() -> Path:
    return instance_root(REPO_ROOT)


def seal(
    env: str,
    name: str,
    plaintext: str,
    *,
    sops_bin: str | None = None,
    force: bool = False,
    folder: str | None = None,
) -> Path:
    """Write name.sops.yaml under envs/<env>/secrets/[<folder>/]. Fails if present unless force, and a
    replaced Secret keeps the namespace its sealed file holds in the clear."""
    out = _sops.secret_path(_repo_root(), env, name, folder)
    try:
        doc = yaml.safe_load(plaintext)
    except yaml.YAMLError as exc:
        # The parser's place only: its snippet and its problem can quote the manifest, a secret value.
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
        raise SystemExit(f"the manifest is not YAML{where}") from None
    if not isinstance(doc, dict) or doc.get("kind") != "Secret":
        raise SystemExit("stdin must be a Kubernetes Secret manifest (kind: Secret)")
    meta = doc.get("metadata") or {}
    if meta.get("name") and meta.get("name") != name:
        raise SystemExit("metadata.name must match --name")
    namespace = ((yaml.safe_load(out.read_text(encoding="utf-8")) or {}).get("metadata") or {}).get("namespace") if out.is_file() else None
    if namespace is not None and meta.get("namespace") not in (None, namespace):
        raise SystemExit(f"metadata.namespace must be {namespace}")
    meta["name"] = name
    if namespace is not None:
        meta["namespace"] = namespace
    doc["metadata"] = meta

    if out.exists() and not force:
        raise SystemExit(f"{out} exists; pass --force to replace")

    sops = sops_bin or _sops.require_sops()
    _sops.encrypt_secret_to_file(
        repo_root=_repo_root(),
        env=env,
        name=name,
        document=doc,
        sops_bin=sops,
        namespace=folder,
    )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis encrypt", description=__doc__)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("--name", required=True, help="Secret name (<component>-<purpose>)")
    parser.add_argument("--folder", help="The folder under the env's secrets/ the file goes in")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing file (bootstrap-secrets never overwrites; seal may for rotation)",
    )
    parser.add_argument("file", nargs="?", help="Plaintext Secret YAML (default: stdin)")
    args = parser.parse_args(argv)

    if args.file:
        try:
            plaintext = Path(args.file).read_text(encoding="utf-8")
        except OSError as exc:
            raise SystemExit(f"cannot read {args.file}: {exc.strerror}") from None
        except UnicodeDecodeError:
            raise SystemExit(f"cannot read {args.file}: it is not UTF-8 text") from None
    else:
        plaintext = sys.stdin.read()
    if not plaintext.strip():
        raise SystemExit("empty input")

    path = seal(args.env, args.name, plaintext, force=args.force, folder=args.folder)
    print(path.relative_to(_repo_root()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
