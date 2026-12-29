"""jarvis up: bring an env from its committed files to verify PASS.

doctor, validate (render --check included), secrets mint (only what is missing), node apply, a wait for every Flux
Kustomization and HelmRelease to be Ready (Flux's root source first pointed at the ref the env names), then verify.
Each step must pass before the next starts; the first failure stops it with that step's exit code.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import yaml

from jarvis.checks.flux_build import env_tree
from jarvis.cli import doctor
from jarvis.env import flux_state, validate
from jarvis.env.runtime import kubeconfig_for, kubectl, reason
from jarvis.env.switches import root_ref
from jarvis.node import site
from jarvis.paths import PRODUCT_ROOT, git_env
from jarvis.schema.env import ROOT_SOURCE, SYNC_FILE
from jarvis.secrets import mint
from jarvis.verify import run as verify

FLUX_READY_TIMEOUT_SECONDS = 20 * 60
HELM_RELEASE_API = "helm.toolkit.fluxcd.io/"
POLL_SECONDS = 10
# How long one kubectl read may take, and how many failed reads in a row stop the wait: a
# controller that can't reach the API server says so in about a minute, not after 20.
REQUEST_TIMEOUT = "20s"
KUBECTL_FAILURES = 3
# Kept as module names so the tests can replace them.
_sleep: Callable[[float], None] = time.sleep
_clock: Callable[[], float] = time.monotonic
_now: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731


def _git(instance: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["git", "-C", str(instance), *args], capture_output=True, text=True, check=False, env=git_env(),
                              timeout=doctor.REMOTE_SECONDS)  # fmt: skip
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, "", f"git {args[0]} had no answer in {doctor.REMOTE_SECONDS} s")


def flux_source(instance: Path, env: str) -> tuple[str, str]:
    """(flux_git_repo_url, the ref): the repository and ref Flux reads the env from."""
    data = yaml.safe_load((instance / "envs" / env / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    return str(data.get("flux_git_repo_url") or ""), root_ref(data)


def expected_objects(instance: Path, env: str) -> tuple[dict[str, bool], str | None]:
    """Each Kustomization (with whether it reads the root source) and HelmRelease the env's tree applies, or why it does not build."""
    tree = env_tree(instance, f"envs/{env}/flux")
    if tree.error:
        return {}, tree.error
    expected = {ROOT_SOURCE: True}
    for path in tree.paths:
        source = (path.kustomization.get("spec") or {}).get("sourceRef") or {}
        expected[str((path.kustomization.get("metadata") or {}).get("name"))] = source.get("name") == ROOT_SOURCE
    for doc in [*tree.env_docs, *(doc for path in tree.paths for doc in path.docs)]:
        if doc.get("kind") == "HelmRelease" and str(doc.get("apiVersion", "")).startswith(HELM_RELEASE_API):
            expected[f"HelmRelease/{(doc.get('metadata') or {}).get('name')}"] = False
    return expected, None


def read_tip(instance: Path, env: str, dest: Path) -> tuple[str, str]:
    """Check out the tip Flux reads for the env into dest, leaving this checkout alone: (commit, "") or ("", why not)."""
    url, ref = flux_source(instance, env)
    for args in (("init", "-q"), ("fetch", "-q", "--depth", "1", url, ref), ("checkout", "-q", "FETCH_HEAD")):
        proc = _git(dest, *args)
        if proc.returncode:
            return "", f"cannot read {ref} from {url}: {(proc.stderr.strip().splitlines() or [f'git exited {proc.returncode}'])[0]}"
    return _git(dest, "rev-parse", "HEAD").stdout.strip(), ""


def _target(instance: Path, env: str) -> tuple[str, dict[str, bool], str | None]:
    """The commit Flux reads for the env now, what its tree applies, and why not when either can't be read."""
    with tempfile.TemporaryDirectory() as tip:
        revision, unread = read_tip(instance, env, Path(tip))
        if unread:
            return "", {}, unread
        return revision, *expected_objects(Path(tip), env)


def _fetched(sources: list[dict]) -> str:
    """The commit of the env repository's artifact Flux holds, or nothing."""
    root = flux_state.source_index(sources).get(("GitRepository", "flux-system", ROOT_SOURCE)) or {}
    return str(((root.get("status") or {}).get("artifact") or {}).get("revision") or "").rpartition(":")[2]


def _waiting(items: list[dict], sources: list[dict], expected: dict[str, bool], revision: str,
             env: str) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Each expected Kustomization or HelmRelease not yet done, with why; when each due one's artifact was archived; each repository not fetched."""
    listed = {("" if item.get("kind") == "Kustomization" else f"{item.get('kind')}/") + str(item["metadata"]["name"]): item
              for item in items}
    index = flux_state.source_index(sources)
    waiting, due, unfetched = {}, {}, []
    for name, root_source in sorted(expected.items()):
        item = listed.get(name)
        if item is None:
            waiting[name] = "not created yet"
        elif item.get("kind") == "Kustomization" and (why := flux_state.unfetched(item, index, env)):
            waiting[name] = why
            unfetched.append(why)
        elif root_source and not str((item.get("status") or {}).get("lastAppliedRevision") or "").endswith(revision):
            waiting[name] = f"not yet at {revision[:12]}"
        elif why := flux_state.lag(item, index):
            waiting[name] = why
            if archived := flux_state.due(item, index):
                due[name] = archived
    return waiting, due, unfetched


def _request(env: str, name: str) -> None:
    """Ask Flux to reconcile Kustomization name now, as the flux CLI asks, without waiting for it."""
    stamp = _now().isoformat()
    kubectl(["annotate", "--field-manager=flux-client-side-apply", "--overwrite", "-n", "flux-system",
             f"kustomizations.kustomize.toolkit.fluxcd.io/{name}", f"{flux_state.REQUESTED_AT}={stamp}"],
            repo_root=PRODUCT_ROOT, kubeconfig=kubeconfig_for(env), request_timeout=REQUEST_TIMEOUT)  # fmt: skip


def _follow(instance: Path, env: str, sources: list[dict]) -> str | None:
    """Apply the root source from the env's flux/sync.yaml when it names another ref than the cluster's follows; why that failed, or None."""
    sync = instance / "envs" / env / "flux" / SYNC_FILE
    rendered = next((doc for doc in yaml.safe_load_all(sync.read_text(encoding="utf-8")) if (doc or {}).get("kind") == "GitRepository"
                     and (doc.get("metadata") or {}).get("name") == ROOT_SOURCE), None)  # fmt: skip
    follows = flux_state.following(flux_state.source_index(sources).get(("GitRepository", "flux-system", ROOT_SOURCE)))
    if follows == flux_state.following(rendered):
        return None
    where = f"GitRepository {ROOT_SOURCE} from envs/{env}/flux/{SYNC_FILE}"
    print(f"up: Flux follows {follows}; applying {where}, which names {flux_state.following(rendered)}", flush=True)
    # As kustomize-controller, so Flux alone goes on owning each field; only this source, so a checkout behind its
    # branch can't move the core source, and Flux applies the rest of the pushed tip itself.
    proc = kubectl(["apply", "--server-side", "--field-manager=kustomize-controller", "--force-conflicts", "-f", "-"],
                   json.dumps(rendered), repo_root=PRODUCT_ROOT, kubeconfig=kubeconfig_for(env), request_timeout=REQUEST_TIMEOUT)  # fmt: skip
    return f"cannot apply {where}: {reason(proc)}" if proc.returncode else None


def _server(env: str) -> str:
    """The API server the env's kubeconfig names, as kubectl reads it."""
    proc = kubectl(["config", "view", "-o", "jsonpath={.clusters[0].cluster.server}"], repo_root=PRODUCT_ROOT,
                   kubeconfig=kubeconfig_for(env))  # fmt: skip
    return proc.stdout.strip() or "no server"


def wait_for_flux(instance: Path, env: str) -> int:
    """Move Flux's root source to the env's ref if it follows another, then wait until all the pushed tree applies is current and Ready."""
    # The pushed commit's tree, what Flux reads, says what to wait for, whatever this checkout holds, so
    # a layer that applies its children only once it is Ready is waited for like any other.
    revision, expected, error = _target(instance, env)
    if error:
        print(f"FAIL up: {error}", flush=True)
        # With no commit, the repository can't be read; with one, its tree doesn't build.
        return 1 if revision else 4
    deadline = _clock() + FLUX_READY_TIMEOUT_SECONDS
    waiting = {name: "not created yet" for name in expected}
    shown: set[str] | None = None
    requested: set[tuple[str, str]] = set()
    told: set[str] = set()
    seen = ""
    failures, failure = 0, ""
    followed = False
    while _clock() < deadline:
        listed = [
            kubectl(["get", kinds, "-n", "flux-system", "-o", "json"], repo_root=PRODUCT_ROOT,
                    kubeconfig=kubeconfig_for(env), request_timeout=REQUEST_TIMEOUT)  # fmt: skip
            for kinds in ("kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io", flux_state.SOURCES)
        ]
        if bad := next((proc for proc in listed if proc.returncode), None):
            failures, failure = failures + 1, reason(bad)
            if failures == KUBECTL_FAILURES:
                print(f"FAIL up: kubectl with {kubeconfig_for(env)} cannot read Flux's objects at {_server(env)},"
                      f" {failures} times in a row: {failure}", flush=True)  # fmt: skip
                return 4
        else:
            failures = 0
            kustomizations, sources = ((json.loads(proc.stdout or "{}") or {}).get("items") or [] for proc in listed)
            if not followed:
                followed = True
                if why := _follow(instance, env, sources):
                    print(f"FAIL up: {why}", flush=True)
                    return 1
            # Flux holds another commit: it hasn't fetched this one yet, or a push since has moved the branch on.
            if (held := _fetched(sources)) == revision:
                seen = held
            elif held != seen:
                moved, applies, error = _target(instance, env)
                if moved:
                    seen = held
                if moved and moved != revision:
                    print(f"up: a push moved the branch Flux reads to {moved[:12]}; waiting for it, not {revision[:12]}", flush=True)
                    if error:
                        print(f"FAIL up: {error}", flush=True)
                        return 1
                    revision, expected = moved, applies
            waiting, due, unfetched = _waiting(kustomizations, sources, expected, revision, env)
            if not waiting:
                print(f"PASS up: every Flux Kustomization and HelmRelease is Ready at {revision[:12]} ({len(expected)})", flush=True)
                return 0
            if set(waiting) != shown:
                shown = set(waiting)
                print(f"up: waiting on {', '.join(sorted(waiting))}", flush=True)
            for why in unfetched:
                if why not in told:
                    told.add(why)
                    print(f"up: {why}", flush=True)
            # Ready but behind its source's newest artifact (a new core tag): ask once per archive, not wait for its interval.
            for name, archived in sorted(due.items(), key=lambda item: item[0] != ROOT_SOURCE):
                if (name, archived) not in requested:
                    requested.add((name, archived))
                    _request(env, name)
        _sleep(POLL_SECONDS)
    detail = "; ".join(f"{name}: {why}" for name, why in sorted(waiting.items()))
    last = f"; kubectl's last error: {failure}" if failures else ""
    print(f"FAIL up: Flux is not Ready after {FLUX_READY_TIMEOUT_SECONDS // 60} minutes: {detail}{last}", flush=True)
    return 1


def run(instance: Path, env: str) -> int:
    env_dir = instance / "envs" / env
    steps: list[tuple[str, Callable[[], int]]] = [
        ("doctor", lambda: doctor.run(instance, env_dir)),
        ("validate", lambda: validate.run_env(instance, env)),
        ("secrets mint", lambda: mint.main(["--env", env])),
        ("node apply", lambda: site.main(["--env", env])),
        ("flux", lambda: wait_for_flux(instance, env)),
        ("verify", lambda: verify.main(["--env", env])),
    ]
    for name, step in steps:
        print(f"== up: {name}", flush=True)
        code = step()
        if code:
            print(f"FAIL up: stopped at {name} (exit {code})", flush=True)
            return code
    print(f"PASS up: {env} is up", flush=True)
    return 0
