"""Create the version commit and tag that start the Release workflow.

Usage: python tools/release.py          preview the version and its notes
       python tools/release.py --push   commit, tag and push both to main

Needs `pip install -e ".[release]"`, the GitHub CLI and a git login that may
push to main. The version is prepared in a temporary clone, so a preview or a
failure leaves the working copy unchanged.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.release_notes import changelog_summary


def run(*command: str, folder: Path = ROOT, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(command, check=False, cwd=folder, env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    if done.returncode:
        raise SystemExit(f"Failed: {' '.join(command)}")
    return done.stdout.strip()


def blocked_by(checks: list[tuple[str, str]]) -> str | None:
    """Explain why (workflow, conclusion) pairs do not allow a release, or return None."""
    failed = [f"{name}: {conclusion or 'not finished'}" for name, conclusion in checks if conclusion not in ("success", "skipped")]
    if failed:
        return "Checks did not pass: " + ", ".join(failed)
    if ("Tests", "success") not in checks:
        return "The Tests workflow has not passed for this commit"
    return None


def require_released_state() -> None:
    if run("git", "status", "--porcelain"):
        raise SystemExit("Commit or remove local changes first")
    if run("git", "branch", "--show-current") != "main":
        raise SystemExit("Releases are made on main")
    run("git", "fetch", "--quiet", "--tags", "origin", "main")
    head = run("git", "rev-parse", "HEAD")
    if head != run("git", "rev-parse", "origin/main"):
        raise SystemExit("Local main differs from GitHub; pull or push first")
    rows = run("gh", "run", "list", "--commit", head, "--json", "workflowName,conclusion", "--jq", ".[] | [.workflowName, .conclusion] | @tsv")
    reason = blocked_by([tuple((row + "\t").split("\t")[:2]) for row in rows.splitlines()])
    if reason:
        raise SystemExit(reason)


def prepare(clone: Path) -> str | None:
    """Commit and tag the next version in a clone; return its tag, or None if nothing needs a release."""
    author = f"{run('git', 'config', 'user.name')} <{run('git', 'config', 'user.email')}>"
    env = {**os.environ, "GIT_COMMIT_AUTHOR": author, "PYTHONUTF8": "1", "GH_TOKEN": os.environ.get("GH_TOKEN") or "unused"}
    before = run("git", "rev-parse", "HEAD", folder=clone)
    run(sys.executable, "-m", "semantic_release", "version", "--no-push", "--no-vcs-release", folder=clone, env=env)
    if run("git", "rev-parse", "HEAD", folder=clone) == before:
        return None
    return run("git", "tag", "--points-at", "HEAD", folder=clone)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--push", action="store_true", help="push the version commit and tag")
    args = parser.parse_args()
    require_released_state()
    with tempfile.TemporaryDirectory(prefix="pylrcget-release-", ignore_cleanup_errors=True) as temporary:
        clone = Path(temporary) / "clone"
        run("git", "clone", "--quiet", str(ROOT), str(clone))
        run("git", "remote", "set-url", "origin", run("git", "remote", "get-url", "origin"), folder=clone)
        for key in ("user.name", "user.email"):
            run("git", "config", key, run("git", "config", key), folder=clone)
        tag = prepare(clone)
        if tag is None:
            raise SystemExit("No commit since the last release needs a new one")
        summary = changelog_summary((clone / "CHANGELOG.md").read_text(encoding="utf-8"), tag)
        print(tag, *(f"- {line}" for line in summary), sep="\n")
        if not args.push:
            print("Nothing was changed. Add --push to release it.")
            return
        run("git", "push", "--quiet", "--atomic", "origin", "HEAD:refs/heads/main", f"refs/tags/{tag}", folder=clone)
    run("git", "pull", "--quiet", "--ff-only", "--tags", "origin", "main")
    print(f"Pushed. The Release workflow publishes {tag} when its checks pass.")


if __name__ == "__main__":
    main()
