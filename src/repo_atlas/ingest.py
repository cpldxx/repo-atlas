"""GitHub URL -> shallow clone -> Graphify (local AST, no model) -> layers -> SQLite.

A repository is read once. Coming back to it keeps the stored graph while the
commit and the language are unchanged (adding only what a model connected since
can write); `refresh` rebuilds anyway, and Graphify's own cache re-parses only
the files that changed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

from . import config, describe, layering, llm, retrieve, store

GITHUB = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:[/?#].*)?$")
# owner/repo, read like the end of the full URL: "owner/repo.git" and "owner/repo/" are the same repository
SHORT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_jobs: dict[str, threading.Thread] = {}
_lock = threading.Lock()
INTERRUPTED = "the app was stopped before it finished. Press Retry to read it again."
BUSY = "it is already being read by another running copy of Repo Atlas. Wait for that read to finish."


def parse_url(url: str) -> tuple[str, str]:
    """Accept https://github.com/owner/repo (with or without extra path, ?query or #fragment) or owner/repo.
    A trailing ".git" is never part of the name: GitHub does not allow repository names that end in it."""
    url = (url or "").strip()
    m = GITHUB.match(url) or SHORT.match(url)
    if not m:
        raise ValueError("not a GitHub repository URL")
    owner, name = m.group(1), m.group(2)
    if name in (".", "..", ".git") or owner in (".", ".."):
        raise ValueError("not a GitHub repository URL")
    return owner, name


def repo_id(owner: str, name: str) -> str:
    return f"{owner}__{name}".lower()


def _claim(rid: str) -> sqlite3.Connection | None:
    """Hold a repository while it is read or deleted, against other processes too: the app can be running twice, or
    next to a command-line ingest, on the same data folder. Returns None when it is already held; close() lets it go.

    The hold is an SQLite write lock on a file of its own, which works on every platform and is dropped by the system
    when a process dies, so a stopped app never leaves a repository stuck."""
    folder = config.DATA / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(folder / f"{rid}.lock", timeout=0, check_same_thread=False)
    try:
        conn.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as e:
        conn.close()
        if "locked" in str(e):
            return None
        raise
    return conn


def _git(*args: str, cwd: Path | None = None, timeout: int = 600) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    r = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=never", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else "git failed")
    return r.stdout.strip()


def clone(owner: str, name: str, dest: Path) -> str:
    """Shallow-clone (or update) the default branch and return the commit sha. Nothing from the repo is executed.

    A copy that cannot be updated is downloaded again: git killed partway (a timeout, a forced quit) leaves lock
    files or half a clone behind, and every later read would fail on them. The old copy is replaced only once the
    new one is complete, so with no connection it stays as it was."""
    url = f"https://github.com/{owner}/{name}.git"
    if (dest / ".git").exists():
        # named outright: were this .git broken, git would look in the folders above and reset what it found there
        own = (f"--git-dir={dest / '.git'}", f"--work-tree={dest}")
        try:
            _git(*own, "fetch", "--depth", "1", "--no-recurse-submodules", "origin", "HEAD", cwd=dest)
            _git(*own, "reset", "--hard", "FETCH_HEAD", cwd=dest)
            return _git(*own, "rev-parse", "HEAD", cwd=dest)
        except RuntimeError:
            pass
    fresh = dest.with_name(dest.name + ".new")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if fresh.exists():
        shutil.rmtree(fresh)
    _git("clone", "--depth", "1", "--single-branch", "--no-recurse-submodules", "--", url, str(fresh))
    if dest.exists():
        shutil.rmtree(dest)
    fresh.rename(dest)
    return _git("rev-parse", "HEAD", cwd=dest)


def run_graphify(src: Path, out: Path) -> dict:
    """Run Graphify's code-only extraction (tree-sitter, no model, nothing leaves the machine)."""
    out.mkdir(parents=True, exist_ok=True)
    exe = Path(sys.executable).parent / "graphify"
    cmd = [str(exe) if exe.exists() else "graphify", "extract", str(src), "--code-only", "--out", str(out)]
    r = subprocess.run(cmd, env={**os.environ, "GRAPHIFY_BACKEND": "none"}, capture_output=True, text=True, timeout=1800)
    graph_path = out / "graphify-out" / "graph.json"
    if r.returncode != 0 or not graph_path.exists():
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise RuntimeError("graphify failed: " + " | ".join(tail))
    return json.loads(graph_path.read_text())


def paths(rid: str) -> tuple[Path, Path]:
    return config.repo_paths(rid)


def _fill_in(rid: str, stats: dict, lang: str) -> None:
    """On a commit that is already read, write only what a model connected since then can add: names and
    descriptions, and the embeddings for search by meaning. The model is optional, so a repository is often read
    before one is connected; what was already written is not asked for again."""
    named = False
    if not stats.get("described") and llm.pick_chat_model():
        store.upsert_repo(rid, stage="describe")
        stats["described"] = describe.describe_repo(rid, lang=lang)
        named = stats["described"] > 0
    if (named or not stats.get("indexed")) and llm.embed_model():   # the embeddings include the names
        store.upsert_repo(rid, stage="index", stats=stats)
        stats["indexed"] = retrieve.build_index(rid)


def ingest(url: str, *, refresh: bool = False, with_model: bool = True, lang: str | None = None,
           prev: dict | None = None, claim: sqlite3.Connection | None = None) -> str:
    """Run the whole pipeline in the calling thread. Returns the repo id.

    `prev` is the repository's row as it was before start() queued this read and marked it as working, and `claim`
    the hold start() already has on it.
    """
    owner, name = parse_url(url)
    rid = repo_id(owner, name)
    store.init()
    claim = claim or _claim(rid)
    if not claim:
        raise RuntimeError(BUSY)
    try:
        _read(rid, owner, name, refresh=refresh, with_model=with_model, lang=lang, prev=prev)
    finally:
        claim.close()
    return rid


def _read(rid: str, owner: str, name: str, *, refresh: bool, with_model: bool, lang: str | None, prev: dict | None) -> None:
    prev = prev or store.repo(rid)
    # With no language asked for, a repository keeps the one it was read in: the screens never name one, and falling
    # back to the default would rebuild a repository read in Korean and write its names again in English.
    lang = lang or (prev or {}).get("lang") or config.DEFAULT_LANG
    # `lang` is the language of the stored names and descriptions, so it changes only when they are replaced
    store.upsert_repo(rid, url=f"https://github.com/{owner}/{name}", owner=owner, name=name,
                      status="working", stage="clone", error=None)
    try:
        src, out = paths(rid)
        sha = clone(owner, name, src)
        if prev and prev["status"] == "ready" and prev["commit_sha"] == sha and prev["lang"] == lang and not refresh:
            stats = dict(prev["stats"] or {})
            if with_model:
                _fill_in(rid, stats, lang)
            store.upsert_repo(rid, status="ready", stage="done", stats=stats)
            return

        store.upsert_repo(rid, stage="graph", commit_sha=sha)
        graph = run_graphify(src, out)

        store.upsert_repo(rid, stage="layers")
        built = layering.build(graph)
        if not any(n["level"] == 1 for n in built["nodes"]):
            raise RuntimeError("no source files that Graphify can read were found in this repository")
        # names and descriptions written in another language are not carried into this one
        store.replace_graph(rid, built["nodes"], built["edges"], keep_text=bool(prev) and prev["lang"] == lang)
        stats = built["stats"]
        store.upsert_repo(rid, stats=stats, lang=lang)

        if with_model:
            store.upsert_repo(rid, stage="describe")
            stats["described"] = describe.describe_repo(rid, lang=lang)
            store.upsert_repo(rid, stage="index", stats=stats)
            stats["indexed"] = retrieve.build_index(rid)
        store.upsert_repo(rid, status="ready", stage="done", stats=stats)
    except Exception as e:  # the job must always end in a visible state
        store.upsert_repo(rid, status="error", error=str(e)[:500])
        raise


def start(url: str, *, refresh: bool = False, lang: str | None = None) -> str:
    """Start ingest in the background and return the repo id right away."""
    owner, name = parse_url(url)
    rid = repo_id(owner, name)
    store.init()
    with _lock:
        t = _jobs.get(rid)
        if t and t.is_alive():
            return rid
        claim = _claim(rid)
        if not claim:   # another copy of the app is reading it: its progress is what the screens should show
            store.upsert_repo(rid, url=f"https://github.com/{owner}/{name}", owner=owner, name=name)
            return rid
        prev = store.repo(rid)   # read before it is marked as working, so ingest can still see it was ready
        store.upsert_repo(rid, url=f"https://github.com/{owner}/{name}", owner=owner, name=name,
                          status="working", stage="queued", error=None)

        def work():
            try:
                ingest(url, refresh=refresh, lang=lang, prev=prev, claim=claim)
            except Exception:
                pass  # already recorded on the repo row

        t = threading.Thread(target=work, name=f"ingest-{rid}", daemon=True)
        _jobs[rid] = t
        t.start()
    return rid


def recover() -> int:
    """Called once when the app starts. A read that was running when the app was last stopped left its repository
    marked as working, and nothing is reading it any more: the home screen would show its progress forever, with no
    way to retry or delete it. Such a repository becomes an error that can be retried. Returns how many there were."""
    store.init()
    found = 0
    with _lock:
        for r in store.repos():
            t = _jobs.get(r["id"])
            if r["status"] != "working" or (t and t.is_alive()):
                continue
            claim = _claim(r["id"])
            if not claim:
                continue   # another running copy is reading it
            try:
                if store.repo(r["id"])["status"] == "working":   # it may have finished just now
                    store.upsert_repo(r["id"], status="error", error=INTERRUPTED)
                    found += 1
            finally:
                claim.close()
    return found


def forget(rid: str) -> bool:
    """Delete a repository's stored graph and its local clone. Refused (False) while it is being read: the read would
    go on and write the repository back with no URL or name."""
    with _lock:   # so no read can start between the check and the delete
        t = _jobs.get(rid)
        if t and t.is_alive():
            return False
        claim = _claim(rid)
        if not claim:
            return False
        try:
            store.delete_repo(rid)
            target = (config.REPOS / rid).resolve()
            if target.parent == config.REPOS.resolve() and target.is_dir():
                shutil.rmtree(target)
        finally:
            claim.close()
    return True
