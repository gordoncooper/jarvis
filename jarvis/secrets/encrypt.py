"""Encrypt a plaintext Kubernetes Secret manifest into envs/<env>/secrets/."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from jarvis import features as _features
from jarvis.env.runtime import Misused, Refused, instance_root, tool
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
    """Write name.sops.yaml under envs/<env>/secrets/[<folder>/]; with force, the replaced Secret keeps its namespace."""
    out = _sops.secret_path(_repo_root(), env, name, folder)
    try:
        doc = yaml.safe_load(plaintext)
    except yaml.YAMLError as exc:
        # The parser's place only: its snippet and its problem can quote the manifest, a secret value.
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
        raise Misused(f"the manifest is not YAML{where}") from None
    if not isinstance(doc, dict) or doc.get("kind") != "Secret":
        raise Misused("stdin must be a Kubernetes Secret manifest (kind: Secret)")
    meta = doc.get("metadata") or {}
    if not isinstance(meta, dict) or not isinstance(meta.get("annotations") or {}, dict):
        raise Misused("the manifest's metadata, and any annotations in it, are mappings")
    if meta.get("name") and meta.get("name") != name:
        raise Misused("metadata.name must match --name")
    if out.exists() and not force:
        raise Refused(f"{out} exists; pass --force to replace")
    namespace = _sops.clear_namespace(out)
    if namespace is not None and meta.get("namespace") not in (None, namespace):
        raise Refused(f"{out} holds a Secret in namespace {namespace}; to seal it in {meta['namespace']}, delete the file and seal it again")
    meta["name"] = name
    if namespace is not None:
        meta["namespace"] = namespace
    # Flux decrypts before it substitutes, so a value holding ${x} would change on apply.
    meta["annotations"] = {**(meta.get("annotations") or {}), "kustomize.toolkit.fluxcd.io/substitute": "disabled"}
    doc["metadata"] = meta

    sops = sops_bin or tool("sops")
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
    parser = argparse.ArgumentParser(prog="jarvis secrets encrypt", description=__doc__)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("--name", required=True, help="Secret name (<component>-<purpose>)")
    parser.add_argument("--folder", help="The folder under the env's secrets/ the file goes in")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing file, to rotate it",
    )
    parser.add_argument("file", nargs="?", help="Plaintext Secret YAML (default: stdin)")
    args = parser.parse_args(argv)

    try:
        plaintext = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
    except OSError as exc:
        raise Misused(f"cannot read {args.file or 'stdin'}: {exc.strerror}") from None
    except UnicodeDecodeError:
        raise Misused(f"cannot read {args.file or 'stdin'}: it is not UTF-8 text") from None
    if not plaintext.strip():
        raise Misused("empty input")

    path = seal(args.env, args.name, plaintext, force=args.force, folder=args.folder)
    print(path.relative_to(_repo_root()))
    if any(path.name in row.sealed for row in _features.ROWS.values()) and _sops.clear_namespace(path) is None:
        print(f"WARN encrypt: {args.name} has no metadata.namespace, and Flux can't apply it without: its feature's CONTRACT.md"
              " names it; add it, then seal it again with --force", file=sys.stderr)  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
