"""Create-if-missing SOPS bootstrap secrets for an env. Never overwrites a sealed file, except under `--rotate`.

Also writes envs/<env>/ca.crt, the public CA certificate, and never the key.
A new CA permits only that env's dns_suffix. A backup credential git already records,
core's or an app's, is not recreated unless --new-restic-password is set. k3s tokens are
minted only for a new env; an env with other secrets gets its cluster's token sealed.

It also mints each hosted app's own backup credential where the app needs one (backups on in
values/apps.yaml, and a backup: true volume in its app file at its pinned tag), sealed under
envs/<env>/secrets/app-<name>/; jarvis render registers it.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import secrets
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import bcrypt
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from jarvis import features as _features
from jarvis.env import switches as _switches
from jarvis.env.runtime import instance_root, kubeconfig_for, kubectl_command
from jarvis.features.app_hosting import backups as _app_backups
from jarvis.features.app_hosting import values as _apps
from jarvis.paths import PRODUCT_ROOT, git_env
from jarvis.schema import values as _values
from jarvis.secrets import age as _age
from jarvis.secrets import sops as _sops

REPO_ROOT = PRODUCT_ROOT

# 10 years.
CA_DAYS = 3650
CA_SECRET_FILENAME = "cert-manager-ca.sops.yaml"
# Not a cluster Secret. The k3s role reads it on the controller.
K3S_TOKEN_FILENAME = "k3s-token.sops.yaml"
_CERT_MARK = "-----BEGIN CERTIFICATE-----"
_KEY_MARK = "PRIVATE KEY"

# One htpasswd user. The password stays out of the repository URL.
RESTIC_REST_USERNAME = "restic"
# Server prefix. A volume repository is this plus "ns-<namespace>/pvc-<pvc>".
# Those prefixes keep a segment off rest-server's reserved names
# (data, index, keys, locks, snapshots, config).
RESTIC_REPOSITORY = "rest:http://restic.platform-backups.svc.cluster.local:8000/"


@dataclass(frozen=True)
class SecretSpec:
    filename: str
    build: Callable[[], dict]
    # Sealed under envs/<env>/secrets/<folder>/ when set.
    folder: str | None = None


def _repo_root() -> Path:
    return instance_root(REPO_ROOT)


def _secrets_dir(env: str) -> Path:
    return _repo_root() / "envs" / env / "secrets"


def _random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def _cluster_vars(env: str) -> dict:
    path = _repo_root() / "envs" / env / "values" / "cluster-vars.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SystemExit("cluster-vars.yaml is required") from exc
    return data if isinstance(data, dict) else {}


def _sops_child_env(env: str) -> dict[str, str]:
    """sops opens the env's files with its working key (age.key_path)."""
    return {**os.environ, "SOPS_AGE_KEY_FILE": str(_key_file(env))}


def _generate_ca_material(dns_suffix: str) -> tuple[str, str]:
    """Return (certificate PEM, key PEM), the key kept in memory; the CA signs only names under dns_suffix."""
    # The suffix is the CA's one permitted DNS subtree, so it holds two or more labels (the schema's
    # rule): a CA for a whole top-level name would sign for anything under it.
    if not _values.cluster_var_ok("dns_suffix", dns_suffix):
        raise SystemExit(f"refusing to mint a CA for dns_suffix {dns_suffix!r}, which the schema refuses")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "jarvis-internal-ca"), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "jarvis")])
    usage = dict.fromkeys(("digital_signature", "content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "encipher_only", "decipher_only"), False)
    constraints = x509.NameConstraints(
        permitted_subtrees=[
            x509.DNSName(dns_suffix),
            x509.RFC822Name("none@nameconstraint.invalid"),
            x509.UniformResourceIdentifier(dns_suffix),
            x509.UniformResourceIdentifier(f".{dns_suffix}"),
        ],
        excluded_subtrees=[x509.IPAddress(ipaddress.ip_network("0.0.0.0/0")), x509.IPAddress(ipaddress.ip_network("::/0"))],
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder(issuer_name=name, subject_name=name, public_key=key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(key_cert_sign=True, crl_sign=True, **usage), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(constraints, critical=True)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii"), key_pem.decode("ascii")


def _ca_root_path(env: str) -> Path:
    return _repo_root() / "envs" / env / "ca.crt"


def _public_certificate(pem: str) -> str:
    if _KEY_MARK in pem or _CERT_MARK not in pem:
        raise SystemExit("refusing to write a CA root that is not a certificate")
    if not pem.endswith("\n"):
        pem += "\n"
    return pem


def _write_public_root(path: Path, cert_pem: str) -> None:
    cert_pem = _public_certificate(cert_pem)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            delete=False,
            dir=path.parent,
            prefix=".ca-",
            suffix=".crt",
        ) as tmp:
            tmp.write(cert_pem)
            tmp_path = Path(tmp.name)
        tmp_path.chmod(0o644)
        tmp_path.replace(path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _extract_tls_crt(secret_path: Path, sops_bin: str, env: str) -> str:
    """Decrypt only stringData.tls.crt. The private key stays encrypted."""
    result = subprocess.run(
        [
            sops_bin,
            "decrypt",
            "--extract",
            '["stringData"]["tls.crt"]',
            str(secret_path),
        ],
        cwd=_repo_root(),
        env=_sops_child_env(env),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise _sops.SopsError(f"sops could not decrypt the CA certificate in {secret_path.name} to restore ca.crt: {_sops.reason(result)}")
    return result.stdout


# Plain metadata. .sops.yaml encrypts only data and stringData.
_PRUNE = "kustomize.toolkit.fluxcd.io/prune"


def _guarded_metadata(metadata: dict[str, str]) -> dict[str, object]:
    return {**metadata, "annotations": {_PRUNE: "disabled"}}


def _secret_doc(metadata: dict[str, str], string_data: dict[str, str]) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _guarded_metadata(metadata),
        "type": "Opaque",
        "stringData": string_data,
    }


def _tls_secret_doc(metadata: dict[str, str], cert_pem: str, key_pem: str) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _guarded_metadata(metadata),
        "type": "kubernetes.io/tls",
        "stringData": {"tls.crt": cert_pem, "tls.key": key_pem},
    }


def _htpasswd_line(username: str, password: str) -> str:
    if not username or any(char in username for char in ":\r\n") or any(
        char in password for char in "\r\n\x00"
    ):
        raise SystemExit("refusing to build an htpasswd line")
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")
    return f"{username}:{hashed}\n"


def _restic_string_data() -> dict[str, str]:
    rest_password = _random_token(32)
    return {
        "RESTIC_PASSWORD": _random_token(32),
        "RESTIC_REPOSITORY": RESTIC_REPOSITORY,
        "RESTIC_REST_USERNAME": RESTIC_REST_USERNAME,
        "RESTIC_REST_PASSWORD": rest_password,
        "htpasswd": _htpasswd_line(RESTIC_REST_USERNAME, rest_password),
    }


def _app_restic_string_data(namespace: str) -> dict[str, str]:
    """An app's own password and apps-server login. The user is ns-<namespace>, its folder."""
    username = _app_backups.rest_username(namespace)
    rest_password = _random_token(32)
    return {
        "RESTIC_PASSWORD": _random_token(32),
        "RESTIC_REPOSITORY": _app_backups.APPS_REPOSITORY,
        "RESTIC_REST_USERNAME": username,
        "RESTIC_REST_PASSWORD": rest_password,
        "htpasswd": _htpasswd_line(username, rest_password),
    }


def _app_specs(namespace: str) -> list[SecretSpec]:
    """One hosted app's sealed files. Add a spec here to give every app another one."""
    name = _app_backups.secret_name(namespace)
    return [
        SecretSpec(
            f"{name}.sops.yaml",
            lambda: _secret_doc(
                {"name": name, "namespace": _app_backups.SECRET_NAMESPACE},
                _app_restic_string_data(namespace),
            ),
            folder=namespace,
        ),
    ]


def _specs(env: str) -> list[SecretSpec]:
    # The k3s tokens come first, so a run that fails later leaves them in place.
    return [
        SecretSpec(
            K3S_TOKEN_FILENAME,
            lambda: _secret_doc(
                {"name": "k3s-token"},
                {"server_token": _random_token(32), "agent_token": _random_token(32)},
            ),
        ),
        SecretSpec(
            CA_SECRET_FILENAME,
            lambda: _tls_secret_doc(
                {"name": "cert-manager-ca", "namespace": "platform-cert-manager"},
                *_generate_ca_material(str(_cluster_vars(env).get("dns_suffix") or "")),
            ),
        ),
        SecretSpec(
            "backups-restic.sops.yaml",
            lambda: _secret_doc(
                {"name": "backups-restic", "namespace": "platform-backups"},
                _restic_string_data(),
            ),
        ),
    ]


def _secret_name(filename: str) -> str:
    suffix = ".sops.yaml"
    if not filename.endswith(suffix):
        raise SystemExit("bootstrap secret filename must end with .sops.yaml")
    return filename[: -len(suffix)]


def _git_env() -> dict[str, str]:
    """git_env's environment with messages in C, so the stderr checks below do not depend on the operator's locale."""
    return {**git_env(), "LC_ALL": "C"}


def _git_unavailable(result: subprocess.CompletedProcess[str], rel: str) -> None:
    detail = (result.stderr or "").strip().splitlines()
    summary = detail[0] if detail else f"exit {result.returncode}"
    raise SystemExit(
        "refusing to mint secrets because git could not say whether "
        f"{rel} is already recorded: {summary}"
    )


def _git_run(repo: Path, args: list[str], rel: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                f"--git-dir={repo / '.git'}",
                f"--work-tree={repo}",
                *args,
            ],
            capture_output=True,
            text=True,
            check=False,
            env=_git_env(),
        )
    except OSError as exc:
        raise SystemExit(
            "refusing to mint secrets because git could not say whether "
            f"{rel} is already recorded: {exc}"
        ) from exc


def _git_records(rel: str) -> bool:
    """True when git already has rel in the index, in HEAD or in an earlier commit; a git error refuses."""
    repo = _repo_root()
    # lexists: a .git symlink to nowhere is a broken repository (git refuses below), not "no repository".
    if not os.path.lexists(repo / ".git"):
        return False
    inside = _git_run(repo, ["rev-parse", "--is-inside-work-tree"], rel)
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        if inside.returncode == 0:
            raise SystemExit(
                "refusing to mint secrets because git could not say whether "
                f"{rel} is already recorded: not a work tree"
            )
        _git_unavailable(inside, rel)
    listed = _git_run(repo, ["ls-files", "--error-unmatch", "--", rel], rel)
    if listed.returncode == 0:
        return True
    if listed.returncode != 1 or "fatal:" in listed.stderr:
        _git_unavailable(listed, rel)
    if _git_run(repo, ["rev-parse", "--verify", "--quiet", "HEAD"], rel).returncode != 0:
        return False  # no commit yet: the index check above was the only place it could be
    present = _git_run(repo, ["cat-file", "-e", f"HEAD:{rel}"], rel)
    if present.returncode == 0:
        return True
    stderr = present.stderr or ""
    path_missing = "does not exist in 'HEAD'" in stderr or "not in 'HEAD'" in stderr
    if present.returncode != 128 or not path_missing:
        _git_unavailable(present, rel)
    history = _git_run(repo, ["log", "-1", "--format=%H", "--", rel], rel)
    if history.returncode != 0:
        _git_unavailable(history, rel)
    return bool(history.stdout.strip())


def refuse_recorded(rel: str, anyway: str) -> None:
    """Stop before a new backup password takes the place of one git already records at rel; anyway: the command that makes it."""
    if _git_records(rel):
        raise SystemExit(f"refusing to recreate {rel} because git already records it: restore it from git's history, or run"
                         f" {anyway}: the new password opens no existing repository")


def _refuse_unsafe_regeneration(env: str, *, new_restic_password: bool) -> None:
    """Stop before a new restic password or a CA that would not match ca.crt."""
    repo = _repo_root()
    restic = _sops.secret_path(repo, env, "backups-restic")
    if not restic.exists() and not new_restic_password:
        refuse_recorded(restic.relative_to(repo).as_posix(), f"jarvis secrets --env {env} --new-restic-password")
    ca_secret = _secrets_dir(env) / CA_SECRET_FILENAME
    ca_root = _ca_root_path(env)
    others = [ca_root] + [
        _secrets_dir(env) / spec.filename for spec in _specs(env) if spec.filename != K3S_TOKEN_FILENAME
    ]
    if not (_secrets_dir(env) / K3S_TOKEN_FILENAME).exists() and any(p.exists() for p in others):
        raise SystemExit(
            "refusing to mint k3s tokens for an env that already has secrets; "
            "its cluster has a token already, so the owner seals it as k3s-token "
            "(docs/backups.md, Rebuild a dead node)"
        )
    if not ca_secret.exists() and ca_root.is_file():
        raise SystemExit(
            f"refusing to mint a CA while {ca_root.relative_to(repo)} is present; "
            "delete it with the sealed CA only as part of the CA rotation"
        )


def bootstrap(env: str, *, sops_bin: str | None = None, new_restic_password: bool = False) -> list[str]:
    created: list[str] = []
    _refuse_unsafe_regeneration(env, new_restic_password=new_restic_password)
    sops = sops_bin or _sops.require_sops()
    env_dir = _repo_root() / "envs" / env
    # Each listed feature's own secrets first: each reads what it needs before it writes.
    for name in _switches.listed(env_dir):
        if mint := _features.hook(name, "secrets"):
            created += mint(env_dir, sops, new_restic_password=new_restic_password)
    secrets = _secrets_dir(env)
    ca_secret = secrets / CA_SECRET_FILENAME
    ca_root = _ca_root_path(env)
    for spec in _specs(env):
        name = _secret_name(spec.filename)
        path = _sops.secret_path(_repo_root(), env, name)
        if path.exists():
            continue
        document = spec.build()
        _sops.encrypt_secret_to_file(
            repo_root=_repo_root(),
            env=env,
            name=name,
            document=document,
            sops_bin=sops,
        )
        created.append(str(path.relative_to(_repo_root())))
        if spec.filename == CA_SECRET_FILENAME and not ca_root.exists():
            _write_public_root(ca_root, document["stringData"]["tls.crt"])
            created.append(str(ca_root.relative_to(_repo_root())))
    if not ca_root.exists() and ca_secret.exists():
        print(
            f"secrets: {ca_root.relative_to(_repo_root())} is missing; "
            "decrypting tls.crt needs the age key",
            file=sys.stderr,
        )
        _write_public_root(ca_root, _extract_tls_crt(ca_secret, sops, env))
        created.append(str(ca_root.relative_to(_repo_root())))
    return created


def bootstrap_app(env: str, namespace: str, *, sops_bin: str | None = None, new_restic_password: bool = False) -> list[str]:
    """Create-if-missing one hosted app's sealed credential, every refusal before the first write."""
    repo = _repo_root()
    missing = []
    for spec in _app_specs(namespace):
        path = _sops.secret_path(repo, env, _secret_name(spec.filename), spec.folder)
        if path.exists():
            continue
        if not new_restic_password:
            refuse_recorded(path.relative_to(repo).as_posix(), f"jarvis secrets --env {env} --new-restic-password")
        missing.append((spec, path))
    sops = (sops_bin or _sops.require_sops()) if missing else ""
    created: list[str] = []
    for spec, path in missing:
        _sops.encrypt_secret_to_file(
            repo_root=repo,
            env=env,
            name=_secret_name(spec.filename),
            namespace=spec.folder,
            document=spec.build(),
            sops_bin=sops,
        )
        created.append(str(path.relative_to(repo)))
    return created


def app_credentials(env_dir: Path, sops: str | None = None, *, new_restic_password: bool = False) -> list[str]:
    """App hosting's secrets hook: with sops, mints each app credential the env lacks; without, a line for each one amiss."""
    env, secrets = env_dir.name, env_dir / "secrets"
    sealed = sorted(secrets.rglob(f"{_app_backups.secret_name('app-')}*.sops.yaml"))
    if sops is not None:
        return [path for app in _apps_needing_credentials(env_dir)
                for path in bootstrap_app(env, f"app-{app}", sops_bin=sops, new_restic_password=new_restic_password)]
    try:
        needing = _apps_needing_credentials(env_dir)
    except SystemExit:
        needing = []  # the problems hook says why the apps can't be read
    return [
        f"envs/{env}/{_apps.APPS_VALUES}: {app}: backups are on and it keeps a backup: true volume, so its credential is"
        f" sealed: jarvis secrets --env {env} (or set backups: false)"
        for app in needing
        if not (env_dir.parents[1] / _app_backups.sealed_rel(env, f"app-{app}")).is_file()
    ] + [
        f"envs/{env}/{path.relative_to(env_dir)}: an app credential is sealed only in its own folder, envs/{env}/secrets/{namespace}/"
        for path in sealed
        if path.parent != secrets / (namespace := path.name.removeprefix(_app_backups.secret_name("")).removesuffix(".sops.yaml"))
    ] + [
        f"envs/{env}/{path.relative_to(env_dir)}: an app credential's Secret is in namespace {_app_backups.SECRET_NAMESPACE};"
        f" delete the file and seal it again from a manifest that names {_app_backups.SECRET_NAMESPACE}"
        for path in sealed
        if _sops.clear_namespace(path) != _app_backups.SECRET_NAMESPACE
    ] + [
        f"envs/{env}/{path.relative_to(env_dir)}: an app's own Secret is in its namespace, {path.parent.name}, which its wiring"
        f" applies it to as core's account; delete the file and seal it again from a manifest that names {path.parent.name}"
        for path in sorted(secrets.glob("app-*/*.sops.yaml"))
        if path not in sealed and _sops.clear_namespace(path) != path.parent.name
    ]


def _apps_needing_credentials(env_dir: Path) -> list[str]:
    """The apps whose credential bootstrap mints if missing (jarvis.features.app_hosting.backups.needing_credentials)."""
    from jarvis.features.app_hosting import checkout as _apps_checkout

    data, errors = _apps.load_values(env_dir)
    if errors or not _apps.app_names(data):
        return []
    try:
        apps_root = _apps_checkout.apps_repo_root(env_dir)
    except _apps_checkout.AppsRepoError as exc:
        raise SystemExit(f"secrets: the env's apps decide which credentials to mint: {exc}") from exc
    return _app_backups.needing_credentials(data, apps_root)


def _key_file(env: str) -> Path:
    try:
        return _age.key_path(_cluster_vars(env).get("age_key_file"))
    except _age.AgeError as exc:
        raise SystemExit(f"secrets: {exc}") from exc


def _lifecycle(args: argparse.Namespace) -> int:
    """The recipient and rotation operations: each changes the rule or a key, then re-encrypts."""
    from jarvis.secrets import recipients as _recipients

    repo, env = _repo_root(), args.env
    key_file = _key_file(env)
    os.environ["SOPS_AGE_KEY_FILE"] = str(key_file)
    if args.rotate == "deploy-key":
        # Sealing needs only the public recipients.
        return _rotate_deploy_key(env)
    # What these operations may change: the rule, the env's sealed files and the key file. A failure
    # puts each back as it was, so the repository and the key file end where they started.
    before = _snapshot([repo / ".sops.yaml", key_file, *_recipients.sealed_files(repo / "envs" / env)])
    try:
        # Every check before the first change: a key that cannot open the files must not get as far
        # as printing a recovery key or editing the rule.
        _recipients.require_working_key(repo, env, key_file)
        if args.add_recovery_key:
            if _recipients.add_recovery(repo, env) is None:
                print(f"PASS envs/{env}/secrets/ already has a second recipient; nothing changed")
        elif args.rotate == "age":
            old, new = _recipients.rotate(repo, env, key_file)
            print(f"PASS new working key {new} in {key_file}, in place of {old} in .sops.yaml")
        changed = _recipients.update(repo, env)
    except (_recipients.RecipientsError, _age.AgeError) as exc:
        print(f"FAIL secrets: {exc}")
        restored = _restore(before)
        if restored:
            print(f"     Put back as they were: {', '.join(_display(repo, path) for path in restored)}.")
            if args.add_recovery_key:
                print("     The recovery key printed above was never used: discard it.")
        return 1
    for rel in changed:
        print(f"PASS re-encrypted {rel}")
    if not changed:
        print(f"PASS every sealed file of {env} opens for exactly its recipients; nothing changed")
    if args.rotate == "age":
        print(
            "Next: commit and push, then put the new key in the cluster: "
            f"{kubectl_command(kubeconfig_for(env))} -n flux-system delete secret sops-age && jarvis site --env {env} --tags flux-operator "
            f"(it recreates sops-age from {_key_file(env)}). Once Flux is Ready, delete every other "
            "key's lines from that file, so it holds the new working key only."
        )
    elif changed:
        print("Next: commit and push the re-encrypted files.")
    return 0


def _snapshot(paths: list[Path]) -> dict[Path, bytes | None]:
    """Each path's bytes, or None for one that does not exist yet."""
    return {path: path.read_bytes() if path.is_file() else None for path in paths}


def _restore(before: dict[Path, bytes | None]) -> list[Path]:
    """Put each path back as the snapshot holds it; returns the ones that had changed."""
    restored = []
    for path, data in before.items():
        now = path.read_bytes() if path.is_file() else None
        if now == data:
            continue
        if data is None:
            path.unlink()
        else:
            path.write_bytes(data)
        restored.append(path)
    return restored


def _display(repo: Path, path: Path) -> str:
    return path.relative_to(repo).as_posix() if path.is_relative_to(repo) else str(path)


def _rotate_deploy_key(env: str) -> int:
    """A new read-only deploy key: sealed in place of the old one, if there is one, its public half printed."""
    from jarvis.env import scaffold

    replaces = _sops.secret_path(_repo_root(), env, "flux-deploy-key").exists()
    _private, public = scaffold.deploy_key(env)
    _sops.encrypt_secret_to_file(
        repo_root=_repo_root(),
        env=env,
        name="flux-deploy-key",
        document=yaml.safe_load(scaffold.deploy_key_secret(_private)),
        sops_bin=_sops.require_sops(),
    )
    print(f"PASS sealed a new envs/{env}/secrets/flux-deploy-key.sops.yaml")
    then = (
        f"{kubectl_command(kubeconfig_for(env))} -n flux-system delete secret flux-deploy-key && jarvis site --env {env} --tags"
        " flux-operator; once Flux reads the repo again, remove the old deploy key from the forge"
        if replaces else f"jarvis up --env {env}"
    )
    print(f"Next: add this read-only deploy key to the repository on the forge, commit and push, then {then}.\n  {public}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis secrets", description=__doc__)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument(
        "--new-restic-password",
        action="store_true",
        help=(
            "Recreate each missing backup credential, core's and the apps', even when git already records it, with a new "
            "password that opens no existing repository. The rotation is in docs/backups.md."
        ),
    )
    which = parser.add_mutually_exclusive_group()
    which.add_argument(
        "--update-recipients",
        action="store_true",
        help="Re-encrypt every sealed file whose age recipients differ from .sops.yaml's rule",
    )
    which.add_argument(
        "--add-recovery-key",
        action="store_true",
        help="Give an env with one age recipient its offline recovery key (shown once), then re-encrypt",
    )
    which.add_argument(
        "--rotate",
        choices=("age", "deploy-key"),
        help="age: a new working key, every file re-encrypted to it; deploy-key: a new Flux deploy key",
    )
    args = parser.parse_args(argv)
    if args.update_recipients or args.add_recovery_key or args.rotate:
        if args.new_restic_password:
            parser.error("--update-recipients, --add-recovery-key and --rotate are runs of their own")
        return _lifecycle(args)
    created = bootstrap(args.env, new_restic_password=args.new_restic_password)
    if created:
        for rel in created:
            print(f"created {rel}")
    else:
        print("secrets: all files present; nothing changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
