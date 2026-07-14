#!/usr/bin/env python3
"""Build, review, activate, and confirm immutable CatDesk releases."""

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path


def _inside_releases(root: Path, path: Path) -> Path:
    root = root.resolve()
    releases = (root / "releases").resolve()
    resolved = path.resolve()
    if resolved == releases or releases not in resolved.parents:
        raise ValueError("release path is outside the managed releases directory")
    return resolved


def _write_state(root: Path, state: dict) -> None:
    target = root / "state.json"
    fd, name = tempfile.mkstemp(prefix="state-", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, target)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _switch_current(root: Path, release: Path) -> None:
    release = _inside_releases(root, release)
    link = root / "current"
    temporary = root / ".current-new"
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(release)
    os.replace(temporary, link)


def activate(root: Path, release: Path) -> None:
    root = root.resolve()
    release = _inside_releases(root, release)
    current_link = root / "current"
    previous = current_link.resolve() if current_link.is_symlink() else None
    if previous:
        _inside_releases(root, previous)
    state = {
        "current": str(previous) if previous else None,
        "previous": str(previous) if previous else None,
        "pending": str(release),
        "phase": "activating",
        "cleanup": None,
    }
    _write_state(root, state)
    _switch_current(root, release)
    state.update(current=str(release), phase="pending")
    _write_state(root, state)


def recover(root: Path) -> None:
    state_path = root / "state.json"
    if not state_path.exists():
        return
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("phase") == "rolling_back":
        failed = _inside_releases(root, Path(state["pending"]))
        previous = _inside_releases(root, Path(state["previous"]))
        current = (root / "current").resolve()
        if current == failed:
            _switch_current(root, previous)
        elif current != previous:
            raise ValueError("rollback state does not match current release")
        state.update(current=str(previous), previous=None, pending=None,
                     phase="stable", cleanup=str(failed))
        _write_state(root, state)
    cleanup_text = state.get("cleanup")
    if cleanup_text:
        cleanup = _inside_releases(root, Path(cleanup_text))
        if (root / "current").is_symlink() and cleanup == (root / "current").resolve():
            raise ValueError("refusing to clean current release")
        if cleanup.exists():
            shutil.rmtree(cleanup)
        state["cleanup"] = None
        _write_state(root, state)
    if state.get("phase") == "activating":
        pending = _inside_releases(root, Path(state["pending"]))
        current = (root / "current").resolve()
        previous = Path(state["previous"]).resolve() if state.get("previous") else None
        if current == previous:
            _switch_current(root, pending)
        elif current != pending:
            raise ValueError("activation state does not match current release")
        state.update(current=str(pending), phase="pending")
        _write_state(root, state)


def require_no_pending(root: Path) -> None:
    state_path = root / "state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("pending") or state.get("cleanup"):
            raise RuntimeError("release transition has not completed")


@contextlib.contextmanager
def release_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "release-manager.lock").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def finalize(root: Path, success: bool, executed_release: Path | None = None) -> None:
    root = root.resolve()
    state_path = root / "state.json"
    if not state_path.exists():
        return
    state = json.loads(state_path.read_text(encoding="utf-8"))
    pending = state.get("pending")
    if not pending:
        return
    pending_path = _inside_releases(root, Path(pending))
    if executed_release is not None and executed_release.resolve() != pending_path:
        return
    current = (root / "current").resolve()
    if current != pending_path:
        raise ValueError("pending release is not current")
    previous_text = state.get("previous")
    previous = _inside_releases(root, Path(previous_text)) if previous_text else None
    if success:
        state.update(previous=None, pending=None, phase="stable",
                     cleanup=str(previous) if previous and previous != pending_path else None)
        _write_state(root, state)
    else:
        if not previous or not previous.exists():
            raise ValueError("no valid previous release for rollback")
        state.update(phase="rolling_back", cleanup=str(pending_path))
        _write_state(root, state)
        _switch_current(root, previous)
    recover(root)


def _load_secret_env(path: Path) -> dict:
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def request_opus_review(summary: str) -> str:
    env = _load_secret_env(Path("/opt/amazon-ai/secrets/llm.env"))
    base = env.get("A6API_BASE_URL", "").rstrip("/")
    key = env.get("A6API_API_KEY", "")
    if not base or not key:
        raise RuntimeError("supervisor configuration unavailable")
    prompt = (
        "你是生产更新监督员。审阅以下 CatDesk 更新证据，重点检查回归、数据丢失、"
        "回滚和资源风险。第一行只写 GO 或 NO-GO，之后简述理由。不要输出密钥或地址。\n"
        + summary[:1200]
    )
    body = json.dumps({
        "model": "claude-opus-4-8",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 600,
    }).encode()
    request = urllib.request.Request(
        base + "/v1/chat/completions",
        data=body,
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            payload = json.load(response)
        return payload["choices"][0]["message"]["content"]
    except Exception as exc:
        raise RuntimeError("supervisor review unavailable") from exc


def require_opus_approval(summary: str) -> str:
    review = request_opus_review(summary).strip()
    if not review or review.splitlines()[0].strip().upper() != "GO":
        raise RuntimeError("supervisor rejected the update")
    return review


def _run(args, cwd=None, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, text=True, **kwargs)


def prepare_candidate_environment(candidate: Path) -> None:
    _run(["python3", "-m", "venv", ".venv"], cwd=candidate)
    pip = str(candidate / ".venv/bin/pip")
    _run([pip, "install", "-r", "requirements.txt"], cwd=candidate)
    _run([pip, "install", "pytest"], cwd=candidate)


def build_release(candidate: Path, release: Path, root: Path) -> None:
    if release.exists():
        if not (release / ".verified").is_file():
            raise RuntimeError("existing release is incomplete")
        return
    staging = release.parent / ("." + release.name + ".building-" + str(os.getpid()))
    if staging.exists() or staging.is_symlink():
        raise RuntimeError("release staging path already exists")
    try:
        shutil.copytree(candidate, staging, ignore=shutil.ignore_patterns(".git", ".venv", "reports", ".cache"))
        (staging / "reports").symlink_to(root / "shared" / "reports")
        (staging / ".cache").symlink_to(root / "shared" / "cache")
        _run(["python3", "-m", "venv", ".venv"], cwd=staging)
        _run([str(staging / ".venv/bin/pip"), "install", "-r", "requirements.txt"], cwd=staging)
        (staging / ".verified").write_text("ok\n", encoding="utf-8")
        os.replace(staging, release)
    finally:
        if staging.exists() or staging.is_symlink():
            shutil.rmtree(staging)


def update(source: Path, root: Path, automation_ref: str) -> None:
    source, root = source.resolve(), root.resolve()
    for directory in (root, root / "releases", root / "candidates",
                      root / "shared" / "reports", root / "shared" / "cache"):
        directory.mkdir(parents=True, exist_ok=True)
    require_no_pending(root)
    _run(["git", "fetch", "--prune", "origin"], cwd=source)
    upstream = "origin/main"
    branch = "codex/candidate-" + subprocess.check_output(
        ["git", "rev-parse", "--short", upstream], cwd=source, text=True
    ).strip()
    candidate = root / "candidates" / branch.rsplit("/", 1)[1]
    if candidate.exists() or candidate.is_symlink():
        raise RuntimeError("candidate path already exists; refusing automatic cleanup")
    _run(["git", "worktree", "add", "-B", branch, str(candidate), automation_ref], cwd=source)
    try:
        _run(["git", "rebase", upstream], cwd=candidate)
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=candidate, text=True).strip()
        prepare_candidate_environment(candidate)
        python_env = dict(os.environ, PYTHONPATH="src")
        _run([str(candidate / ".venv/bin/python"), "-m", "pytest", "-q"], cwd=candidate, env=python_env)
        env = dict(os.environ, RUNNER_UNDER_TEST=str(candidate / "scripts/run_server_report.sh"))
        _run(["bash", "tests/test_run_server_report.sh"], cwd=candidate, env=env)
        _run([str(candidate / ".venv/bin/python"), "-m", "ashare_us_catalyst.cli", "--sample-data", "--top", "5"], cwd=candidate, env=dict(os.environ, PYTHONPATH="src"))
        diff = subprocess.check_output(
            ["git", "diff", "--stat", upstream + "...HEAD"], cwd=candidate, text=True
        )
        excerpt = subprocess.check_output(
            ["git", "diff", "--no-ext-diff", upstream + "...HEAD"], cwd=candidate, text=True
        )[:800]
        require_opus_approval(
            f"candidate={sha}\n测试：pytest、runner、sample 均通过。\n变更：\n{diff}\n节选：\n{excerpt}"
        )
        release = root / "releases" / sha
        build_release(candidate, release, root)
        activate(root, release)
    finally:
        _run(["git", "worktree", "remove", "--force", str(candidate)], cwd=source)
        _run(["git", "branch", "-D", branch], cwd=source)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    update_parser = sub.add_parser("update")
    update_parser.add_argument("--source", type=Path, required=True)
    update_parser.add_argument("--root", type=Path, required=True)
    update_parser.add_argument("--automation-ref", default="codex/automation")
    finalize_parser = sub.add_parser("finalize")
    finalize_parser.add_argument("--root", type=Path, required=True)
    finalize_parser.add_argument("--release", type=Path, required=True)
    finalize_parser.add_argument("--success", action="store_true")
    finalize_parser.add_argument("--failure", action="store_true")
    args = parser.parse_args()
    if args.command == "update":
        with release_lock(args.root):
            recover(args.root)
            update(args.source, args.root, args.automation_ref)
    else:
        if args.success == args.failure:
            parser.error("choose exactly one of --success or --failure")
        with release_lock(args.root):
            recover(args.root)
            finalize(args.root, args.success, args.release)


if __name__ == "__main__":
    main()
