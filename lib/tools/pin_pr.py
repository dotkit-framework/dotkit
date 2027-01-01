"""Prepare and publish the pull requests of .github/workflows/pins.yml, one per group of pins.

    /usr/bin/python3 -I -B lib/tools/pin_pr.py prepare --group routine --out DIR
    python3 -I -B lib/tools/pin_pr.py publish --group routine --dir DIR --repo OWNER/NAME \\
        --base main --base-sha SHA --author 'NAME <EMAIL>'

prepare runs in the read-only job. It runs `./dotkit pins --group G --write
--json` in a clean checkout, stages the change, checks its files, and writes
DIR/report.json, DIR/change.patch and DIR/meta.json.

publish runs in the job with the token of the GitHub App. It trusts nothing in
DIR: it applies the patch to the same commit in a separate worktree, checks
the files again with the rules of this file, and runs no code of the patch.
It then pushes the branch dotkit-pins/<group> and opens or refreshes its pull
request. It closes that pull request when the group has no change. It never
pushes to the base branch, and it stops when a person added a commit to the
branch. lib/tools/PIN-UPDATES.md describes the setup.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

GROUPS = ("routine", "bootstrap", "overlay")
OWNERS = ("dotkit", "dependabot")
KEYS = ("source", "name", "path", "current", "latest", "eligible", "reason", "url", "owner")
BRANCH_PREFIX = "dotkit-pins/"
TRAILER = "Dotkit-Pins-Group"
VENDOR = "lib/dotkit/_vendor/"
MAX_BODY = 60000


class PinError(Exception):
    """A failure that the run reports in its summary."""


@dataclass(frozen=True)
class Row:
    source: str
    name: str
    path: str
    current: Optional[str]
    latest: Optional[str]
    eligible: Optional[str]
    reason: Optional[str]
    url: Optional[str]
    owner: str

    @property
    def update(self) -> bool:
        return self.owner == "dotkit" and bool(self.eligible) and self.eligible != self.current

    @property
    def held(self) -> bool:
        return self.owner == "dotkit" and bool(self.latest) and self.latest != (self.eligible or self.current)


@dataclass(frozen=True)
class Change:
    """One file of a staged change, from `git diff --raw`."""

    status: str
    old_mode: str
    new_mode: str
    blob: str
    path: str


def parse_report(text: str) -> List[Row]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise PinError(f"the report is not JSON: {exc}") from None
    if not isinstance(data, list):
        raise PinError("the report is not a JSON array")
    rows = []
    for i, item in enumerate(data):
        if not isinstance(item, dict) or not set(KEYS) <= set(item):
            raise PinError(f"row {i} of the report does not have the keys {', '.join(KEYS)}")
        for key in KEYS:
            value = item[key]
            if not (isinstance(value, str) or (value is None and key not in ("source", "name", "path", "owner"))):
                raise PinError(f"row {i} of the report has a bad value for {key}: {value!r}")
        if item["owner"] not in OWNERS:
            raise PinError(f"row {i} of the report has the unknown owner {item['owner']!r}")
        rows.append(Row(**{key: item[key] for key in KEYS}))
    return rows


def template_workflow(path: str) -> bool:
    parent, _, name = path.rpartition("/")
    return parent == "templates/default/.github/workflows" and name.endswith((".yml", ".yaml"))


# The files that an update of each source may change. Never .github/ of dotkit:
# a workflow there runs on the pull request.
SOURCE_FILES = {
    "mise": lambda p: p == "config/mise.toml",
    "plugin": lambda p: p in ("flake.nix", "flake.lock"),
    "action": template_workflow,
    "vendor": lambda p: p.startswith(VENDOR) and p not in (VENDOR + "__init__.py", VENDOR + "README.md"),
    "bootstrap": lambda p: p == "scripts/setup",
    "overlay": lambda p: p == "nix/mise.nix",
}
GROUP_SOURCES = {"routine": ("mise", "plugin", "action", "vendor"), "bootstrap": ("bootstrap",),
                 "overlay": ("overlay",)}


def allowed(path: str, sources: Sequence[str]) -> bool:
    return any(SOURCE_FILES[s](path) for s in sources)


def check_changes(changes: Sequence[Change], rows: Sequence[Row], group: str) -> None:
    updates = [r for r in rows if r.update]
    for r in updates:
        if r.source not in GROUP_SOURCES[group]:
            raise PinError(f"the report updates {r.name} from source {r.source!r}, which is not in group {group}")
    if bool(updates) != bool(changes):
        raise PinError(f"the report has {len(updates)} updates, but the change has {len(changes)} files")
    sources = sorted({r.source for r in updates})
    for c in changes:
        if not allowed(c.path, sources):
            raise PinError(f"the change edits {c.path}, which a pin update may not edit")
        if c.status == "M" and c.new_mode == c.old_mode and c.new_mode in ("100644", "100755"):
            continue
        if c.status == "A" and c.new_mode == "100644" and c.path.startswith(VENDOR):
            continue
        if c.status == "D" and c.path.startswith(VENDOR):
            continue
        raise PinError(f"the change has a file type or mode that a pin update may not have: {c.status} {c.new_mode} {c.path}")
    missing = sorted({r.path for r in updates} - {c.path for c in changes})
    if missing:
        raise PinError(f"the report updates {missing[0]}, but the change does not edit it")


# Git -------------------------------------------------------------------------


def git(root: Path, *args: str, input: Optional[bytes] = None, env: Optional[Dict[str, str]] = None) -> str:
    p = subprocess.run(["git", "-C", str(root), *args], input=input, capture_output=True,
                       env={**os.environ, **(env or {})})
    if p.returncode:
        raise PinError(f"git {args[0]} failed: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout.decode()


def auth_env() -> Dict[str, str]:
    """The token for github.com, in the environment of git, not in its arguments."""
    token = os.environ.get("GH_TOKEN")
    if not token:
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}", "GIT_TERMINAL_PROMPT": "0"}


def diff_raw(root: Path, *args: str) -> List[Change]:
    out = git(root, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", *args).split("\0")
    changes = []
    for meta, path in zip(out[0:-1:2], out[1::2]):
        old_mode, new_mode, _, blob, status = meta.lstrip(":").split(" ")
        changes.append(Change(status, old_mode, new_mode, blob, path))
    return changes


def change_key(changes: Sequence[Change]) -> Set[Tuple[str, str, str, str]]:
    return {(c.path, c.status, c.new_mode, c.blob) for c in changes}


# Prepare ---------------------------------------------------------------------


def prepare(root: Path, group: str, out: Path, cli: Sequence[str]) -> int:
    out.mkdir(parents=True, exist_ok=True)
    base = git(root, "rev-parse", "HEAD").strip()
    meta = {"group": group, "base": base, "ok": False}
    command = [*cli, "pins", "--group", group, "--write", "--json"]
    p = subprocess.run(command, cwd=root, capture_output=True, text=True)
    (out / "report.json").write_text(p.stdout)
    try:
        if p.returncode:
            raise PinError(f"`{' '.join(command)}` failed with exit status {p.returncode}")
        rows = parse_report(p.stdout)
        git(root, "add", "-A")
        changes = diff_raw(root, "--cached", "HEAD")
        check_changes(changes, rows, group)
    except PinError as exc:
        (out / "meta.json").write_text(json.dumps(meta) + "\n")
        summary(f"## Pin updates: {group}\n\nFailed: {escape(str(exc))}\n\n" + stderr_block(p.stderr))
        print(f"pin_pr: {exc}", file=sys.stderr)
        return 1
    patch = git(root, "diff", "--cached", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "HEAD")
    (out / "change.patch").write_text(patch)
    meta.update(ok=True, files=[c.path for c in changes])
    (out / "meta.json").write_text(json.dumps(meta) + "\n")
    summary(render(group, base, rows, changes) + stderr_block(p.stderr))
    return 0


def stderr_block(text: str) -> str:
    lines = text.strip().splitlines()[-40:]
    if not lines:
        return ""
    return "<details><summary>stderr</summary>\n\n```text\n" + "\n".join(lines).replace("```", "'''") + "\n```\n</details>\n"


# Publish ---------------------------------------------------------------------


class GitHub:
    """The pull requests of one repository, with gh. GH_TOKEN is the token of the GitHub App."""

    def __init__(self, repo: str, base: str):
        self.repo, self.base = repo, base

    def _gh(self, *args: str) -> str:
        p = subprocess.run(["gh", *args, "--repo", self.repo], capture_output=True, text=True)
        if p.returncode:
            raise PinError(f"gh {' '.join(args[:2])} failed: {p.stderr.strip()}")
        return p.stdout

    def open_pr(self, head: str) -> Optional[int]:
        prs = json.loads(self._gh("pr", "list", "--head", head, "--base", self.base, "--state", "open",
                                  "--json", "number", "--limit", "2"))
        if len(prs) > 1:
            raise PinError(f"more than one open pull request has the head {head}")
        return prs[0]["number"] if prs else None

    def create_pr(self, head: str, title: str, body: str) -> None:
        self._gh("pr", "create", "--head", head, "--base", self.base, "--title", title, "--body", body)

    def edit_pr(self, number: int, title: str, body: str) -> None:
        self._gh("pr", "edit", str(number), "--title", title, "--body", body)

    def close_pr(self, number: int, comment: str) -> None:
        self._gh("pr", "close", str(number), "--comment", comment)


def load_artifact(art: Path, group: str, base_sha: str) -> Tuple[List[Row], str]:
    try:
        meta = json.loads((art / "meta.json").read_text())
        report = (art / "report.json").read_text()
    except (OSError, ValueError) as exc:
        raise PinError(f"the artifact of prepare is incomplete: {exc}") from None
    if not isinstance(meta, dict) or meta.get("group") != group or meta.get("base") != base_sha:
        raise PinError(f"the artifact is not for group {group} at {base_sha}")
    if meta.get("ok") is not True:
        raise PinError("prepare failed; its job summary has the reason")
    patch_file = art / "change.patch"
    return parse_report(report), patch_file.read_text() if patch_file.exists() else ""


def publish(root: Path, art: Path, group: str, base_sha: str, remote: str, github, author: str) -> str:
    """Bring the branch and the pull request of the group to the artifact's change. Return what it did."""
    rows, patch = load_artifact(art, group, base_sha)
    branch = BRANCH_PREFIX + group
    ref = "refs/heads/" + branch
    net = auth_env()
    title = f"chore(pins): update {group} tool pins"
    with tempfile.TemporaryDirectory(prefix="pin-pr-") as tmp:
        work = Path(tmp) / "work"
        git(root, "worktree", "add", "--quiet", "--detach", str(work), base_sha)
        try:
            if patch:
                git(work, "apply", "--index", "--binary", "-", input=patch.encode())
            changes = diff_raw(work, "--cached", base_sha)
            check_changes(changes, rows, group)
            remote_sha = (git(root, "ls-remote", remote, ref, env=net).split() or [None])[0]
            if remote_sha:
                git(root, "fetch", "--quiet", "--no-tags", remote, f"+{ref}:refs/pin-pr/{group}", env=net)
                fork = git(root, "merge-base", base_sha, remote_sha).strip()
                check_bot_commits(root, fork, remote_sha, author, group)
            number = github.open_pr(branch)
            if not changes:
                if number is not None:
                    github.close_pr(number, f"No {group} pin has an eligible update now.")
                if remote_sha:
                    git(root, "push", "--quiet", f"--force-with-lease={ref}:{remote_sha}", remote, ":" + ref, env=net)
                return "closed" if number is not None else "clean"
            body = render(group, base_sha, rows, changes)
            same = bool(remote_sha) and change_key(diff_raw(root, fork, remote_sha)) == change_key(changes)
            if not same:
                name, _, email = author.partition(" <")
                message = commit_message(group, rows)
                git(work, "-c", f"user.name={name}", "-c", f"user.email={email.rstrip('>')}",
                    "commit", "--quiet", "--no-verify", "-m", message)
                git(work, "push", "--quiet", f"--force-with-lease={ref}:{remote_sha or ''}", remote, "HEAD:" + ref,
                    env=net)
            if number is None:
                github.create_pr(branch, title, body)
                return "opened"
            github.edit_pr(number, title, body)
            return "unchanged" if same else "refreshed"
        finally:
            git(root, "worktree", "remove", "--force", str(work))


def check_bot_commits(root: Path, fork: str, tip: str, author: str, group: str) -> None:
    email = author.partition(" <")[2].rstrip(">")
    log = git(root, "log", f"--format=%H %ae %(trailers:key={TRAILER},valueonly,separator=%x2C)", f"{fork}..{tip}")
    for line in log.splitlines():
        sha, who, *value = line.split(" ", 2)
        if who != email or value != [group]:
            raise PinError(f"commit {sha[:12]} on {BRANCH_PREFIX}{group} is not from the pin bot. "
                           "Merge or close the pull request, or delete the branch, then run the workflow again.")


def commit_message(group: str, rows: Sequence[Row]) -> str:
    lines = [" ".join(f"{r.name}: {r.current} -> {r.eligible}".split()) for r in rows if r.update]
    return f"Update {group} tool pins\n\n" + "\n".join(lines) + f"\n\n{TRAILER}: {group}\n"


# Report ----------------------------------------------------------------------


def escape(text: Optional[str]) -> str:
    """Plain text in a Markdown table cell. No HTML, no line breaks, no @mentions."""
    if not text:
        return ""
    text = " ".join(text.split())[:300]
    for a, b in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("|", "\\|"), ("@", "&#64;"),
                 ("[", "\\["), ("]", "\\]"), ("`", "'"), ("*", "\\*"), ("_", "\\_")):
        text = text.replace(a, b)
    return text


def code(text: Optional[str]) -> str:
    return f"`{escape(text)}`" if text else ""


def link(url: Optional[str]) -> str:
    if url and url.startswith("https://") and not any(ch in url for ch in " ()<>|\n"):
        return f"[link]({url})"
    return escape(url)


def render(group: str, base: str, rows: Sequence[Row], changes: Sequence[Change]) -> str:
    out = [f"## Pin updates: {group}", "",
           f"Checked {base[:12]} with `./dotkit pins --group {group} --write --json`. This pull request does not merge itself; "
           "review each new version and the CI result.", ""]
    updates = [r for r in rows if r.update]
    out += ["### Updates", ""]
    if updates:
        out += ["| Pin | Source | File | Current | New | Release |", "|---|---|---|---|---|---|"]
        out += [f"| {code(r.name)} | {escape(r.source)} | {code(r.path)} | {code(r.current)} | {code(r.eligible)} "
                f"| {link(r.url)} |" for r in updates]
    else:
        out.append("None.")
    held = [r for r in rows if r.held]
    if held:
        out += ["", "### Held", "", "| Pin | Current | Latest | Reason |", "|---|---|---|---|"]
        out += [f"| {code(r.name)} | {code(r.current)} | {code(r.latest)} | {escape(r.reason)} |" for r in held]
    others = [r for r in rows if r.owner != "dotkit" and r.latest and r.latest != r.current]
    if others:
        out += ["", "### Updated by Dependabot, not here", ""]
        out += [f"- {code(r.name)} {code(r.current)} -> {code(r.latest)}" for r in others]
    if changes:
        out += ["", f"### Changed files ({len(changes)})", "", "<details><summary>files</summary>", ""]
        out += [f"- {c.status} {code(c.path)}" for c in changes[:300]]
        if len(changes) > 300:
            out.append(f"- and {len(changes) - 300} more")
        out += ["", "</details>"]
    out += ["", "### Checks", "",
            "- `dotkit pins --write` checked the new pins and the files that it changed.",
            "- The publisher applied the patch to the same commit and checked the files and modes again.",
            "- The CI of this pull request runs the tests."]
    body = "\n".join(out) + "\n"
    return body if len(body) <= MAX_BODY else body[:MAX_BODY] + "\n\n(cut)\n"


def summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    else:
        print(text)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pin_pr.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--group", choices=GROUPS, required=True)
    prep.add_argument("--out", type=Path, required=True)
    pub = sub.add_parser("publish")
    pub.add_argument("--group", choices=GROUPS, required=True)
    pub.add_argument("--dir", type=Path, required=True)
    pub.add_argument("--repo", required=True)
    pub.add_argument("--base", required=True)
    pub.add_argument("--base-sha", required=True)
    pub.add_argument("--author", required=True, help="NAME <EMAIL> of the commits")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    if args.command == "prepare":
        return prepare(root, args.group, args.out, [str(root / "dotkit")])
    try:
        remote = f"https://github.com/{args.repo}.git"
        result = publish(root, args.dir, args.group, args.base_sha, remote, GitHub(args.repo, args.base), args.author)
    except PinError as exc:
        summary(f"## Pin updates: {args.group}\n\nPublish failed: {escape(str(exc))}\n")
        print(f"pin_pr: {exc}", file=sys.stderr)
        return 1
    summary(f"## Pin updates: {args.group}\n\nPull request: {result}.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
