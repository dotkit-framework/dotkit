"""Pins to git commits: the inputs of flake.lock and the GitHub Actions of the workflows.

plugin: an input of flake.nix with a commit in its URL (the zsh plugins), with the
tag and distance from `git describe --tags` in a comment. dotkit updates the URL, the comment,
and flake.lock.
flake: an input of flake.lock that follows a branch. Dependabot updates it.
action: `uses: owner/repo@COMMIT # TAG` in .github/workflows (Dependabot updates it) and
in the workflows of the templates (dotkit updates it).

Commits come from git (ls-remote, and fetches of commit objects into a temporary bare
repository); the publication times of action releases come from the GitHub API. A lookup that fails or
a declaration that does not parse raises ValueError: no row then says that a pin is current.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from ..audit.match import HEX40, version_key
from ..audit.sources.actions import uses
from ..core import proc
from .model import Pin

GITHUB = "https://github.com/"
GITHUB_API = "https://api.github.com/"
COOLDOWN_DAYS = 7
RELEASE = re.compile(r"v?\d+\.\d+\.\d+(\.\d+)*")
_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null"}
_NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]
# The first word of the comment of a plugin: the `git describe --tags` of its commit,
# without a period that ends the sentence ("# v6.5.2-4. The zsh-job-queue ...").
_DESCRIBE = re.compile(r"(#[ \t]*)(\S+?)(?=\.?(?:\s|$))")


def git(*args: str, cwd: Optional[Path] = None) -> str:
    r = proc.run(["git", *args], cwd=cwd, env=_GIT_ENV, stdin=proc.DEVNULL, stdout=proc.CAPTURE,
                 stderr=proc.CAPTURE)
    if not r.ok:
        raise ValueError(f"git {args[0]} failed: {r.err.strip() or f'exit code {r.code}'}")
    return r.out


def nix(*args: str, cwd: Optional[Path] = None) -> str:
    r = proc.run([*_NIX, *args], cwd=cwd, stdin=proc.DEVNULL, stdout=proc.CAPTURE, stderr=proc.CAPTURE)
    if not r.ok:
        raise ValueError(f"nix {args[0]} {args[1]} failed: {r.err.strip() or f'exit code {r.code}'}")
    return r.out


def remote_refs(repo: str, *patterns: str) -> Dict[str, str]:
    """ref -> commit of `git ls-remote`; an annotated tag maps to its commit, not the tag object."""
    out: Dict[str, str] = {}
    for line in git("ls-remote", GITHUB + repo, *patterns).splitlines():
        sha, _, ref = line.partition("\t")
        if ref.endswith("^{}"):
            out[ref[:-3]] = sha
        else:
            out.setdefault(ref, sha)
    return out


def default_branch(repo: str) -> str:
    for line in git("ls-remote", "--symref", GITHUB + repo, "HEAD").splitlines():
        m = re.match(r"ref: refs/heads/(\S+)\tHEAD$", line)
        if m:
            return m[1]
    raise ValueError(f"{repo} has no default branch.")


def is_ancestor(old: str, new: str, cwd: Path) -> bool:
    r = proc.run(["git", "merge-base", "--is-ancestor", old, new], cwd=cwd, env=_GIT_ENV, stdin=proc.DEVNULL,
                 stdout=proc.CAPTURE, stderr=proc.CAPTURE)
    if r.code not in (0, 1):
        raise ValueError(f"git merge-base failed: {r.err.strip()}")
    return r.ok


def has_commit(sha: str, cwd: Path) -> bool:
    return proc.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=cwd, env=_GIT_ENV, stdin=proc.DEVNULL,
                    stdout=proc.CAPTURE, stderr=proc.CAPTURE).ok


def now() -> float:
    return time.time()


def days_old(epoch: float) -> float:
    return (now() - epoch) / 86400


def github_releases(repo: str, until: str = "") -> List[dict]:
    """The releases of repo, newest first, from the GitHub API. With until, a tag, the older pages than the one
    with that release stay unread. GITHUB_TOKEN, when set, raises the
    rate limit; curl reads the header from stdin, so the token is not in the process list."""
    token = os.environ.get("GITHUB_TOKEN", "")
    auth = ["-H", "@-"] if token else []
    out: List[dict] = []
    for page in range(1, 11):
        url = f"{GITHUB_API}repos/{repo}/releases?per_page=100&page={page}"
        r = proc.run(["curl", "-fsSL", "--proto", "=https", "--max-time", "60", "--retry", "3",
                      "-H", "Accept: application/vnd.github+json", *auth, url],
                     stdin=f"Authorization: Bearer {token}\n" if token else proc.DEVNULL,
                     stdout=proc.CAPTURE, stderr=proc.CAPTURE)
        if not r.ok:
            raise ValueError(f"cannot read the releases of {repo}: {r.err.strip() or f'exit code {r.code}'}")
        try:
            batch = json.loads(r.out)
        except ValueError:
            batch = None
        if not isinstance(batch, list):
            raise ValueError(f"the releases of {repo} are not a JSON list.")
        out += batch
        if len(batch) < 100 or until and any(r.get("tag_name") == until for r in batch):
            return out
    raise ValueError(f"{repo} has more than 1000 releases.")


def iso_epoch(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def lock_inputs(root: Path) -> Dict[str, dict]:
    """The direct inputs of flake.lock by name. Each one is a GitHub repository, pinned to a
    commit (plugin) or following a branch (flake)."""
    lock = json.loads((root / "flake.lock").read_text(encoding="utf-8"))
    nodes = lock["nodes"]
    out = {}
    for name, ref in nodes[lock["root"]]["inputs"].items():
        if not isinstance(ref, str):
            continue  # follows another input
        node = nodes[ref]
        original, locked = node.get("original", {}), node.get("locked", {})
        if original.get("type") != "github" or locked.get("type") != "github" or not HEX40.fullmatch(
                locked.get("rev", "")):
            raise ValueError(f"flake.lock: input {name} is not a GitHub repository locked to a commit.")
        if "rev" in original and original["rev"] != locked["rev"]:
            raise ValueError(f"flake.lock: input {name} is locked to {locked['rev']}, not to the commit "
                             f"{original['rev']} of flake.nix. Run nix flake lock.")
        out[name] = node
    return out


def plugin_block(text: str, name: str) -> Tuple[int, int]:
    """The span of `NAME = { ... };` in flake.nix."""
    m = re.search(r"(?m)^[ \t]*" + re.escape(name) + r"[ \t]*=[ \t]*\{\n(.*?)^[ \t]*\};", text, re.S)
    if not m:
        raise ValueError(f"flake.nix: no block for input {name}.")
    return m.start(1), m.end(1)


def plugin_decl(text: str, name: str, repo: str) -> Tuple[str, str]:
    """(commit of the URL, describe of the comment) of a plugin input in flake.nix."""
    start, end = plugin_block(text, name)
    block = text[start:end]
    url = re.findall(r'url[ \t]*=[ \t]*"github:' + re.escape(repo) + r'/([0-9a-f]{40})";', block)
    describe = [m[2] for m in _DESCRIBE.finditer(block)]
    if len(url) != 1 or not describe:
        raise ValueError(f"flake.nix: input {name} needs one url github:{repo}/COMMIT and a comment with "
                         f"the `git describe --tags` of the commit.")
    return url[0], describe[0]


def short_describe(out: str) -> str:
    """0.36.0-184-g989b232 -> 0.36.0-184, as the comments of flake.nix write it."""
    return re.sub(r"-g[0-9a-f]+$", "", out.strip())


def check_plugin(name: str, node: dict, root: Path) -> Pin:
    repo = f"{node['original']['owner']}/{node['original']['repo']}"
    current = node["locked"]["rev"]
    declared, _ = plugin_decl((root / "flake.nix").read_text(encoding="utf-8"), name, repo)
    if declared != current:
        raise ValueError(f"flake.nix pins {name} to {declared}, flake.lock to {current}.")
    branch = default_branch(repo)
    with tempfile.TemporaryDirectory(prefix="dotkit-pins-") as tmp:
        git("init", "--quiet", "--bare", tmp)
        git("fetch", "--quiet", "--filter=tree:0", "--tags", GITHUB + repo,
            f"+refs/heads/{branch}:refs/heads/{branch}", cwd=Path(tmp))
        head = git("rev-parse", f"refs/heads/{branch}", cwd=Path(tmp)).strip()
        cutoff = int(now()) - COOLDOWN_DAYS * 86400
        ripe = git("rev-list", "-n1", "--first-parent", f"--before=@{cutoff}", head, cwd=Path(tmp)).strip()
        data = {"repo": repo, "branch": branch}
        if not has_commit(current, Path(tmp)) or not is_ancestor(current, head, Path(tmp)):
            eligible, reason = current, f"held: {branch} does not contain the pinned commit (history rewritten?)"
        elif head == current:
            eligible, reason = current, "up to date"
        elif not ripe or ripe == current or not is_ancestor(current, ripe, Path(tmp)):
            # The newest commit of the branch that is past the cooldown does not contain the pin, for
            # example when the pin is on a side branch that was merged later.
            age = days_old(int(git("log", "-1", "--format=%ct", head, cwd=Path(tmp))))
            eligible = current
            reason = f"held: the newest commit is {age:.0f} days old, cooldown {COOLDOWN_DAYS} days"
        else:
            eligible = ripe
            data["describe"] = short_describe(git("describe", "--tags", ripe, cwd=Path(tmp)))
            reason = f"update to {data['describe']}" + ("" if ripe == head else f", newer commits wait for the "
                                                                                 f"{COOLDOWN_DAYS}-day cooldown")
    url = f"{GITHUB}{repo}/compare/{current}...{eligible if eligible != current else head}"
    return Pin("plugin", name, "flake.nix", current, head, eligible, reason, url, "dotkit", data)


def check_flake(name: str, node: dict) -> Pin:
    original = node["original"]
    repo = f"{original['owner']}/{original['repo']}"
    branch = original.get("ref") or default_branch(repo)
    current = node["locked"]["rev"]
    head = remote_refs(repo, f"refs/heads/{branch}").get(f"refs/heads/{branch}")
    if not head:
        raise ValueError(f"{repo} has no branch {branch}.")
    # Only ls-remote: the history of a branch such as nixpkgs-unstable is large, and Dependabot checks
    # the update. The row shows the new head and never claims that it is eligible.
    reason = "up to date" if head == current else "held: Dependabot updates this input"
    url = f"{GITHUB}{repo}/compare/{current}...{head}"
    return Pin("flake", name, "flake.lock", current, head, current, reason, url, "dependabot",
               {"repo": repo, "branch": branch})


def workflow_files(root: Path) -> List[Tuple[Path, str]]:
    """(file, owner) of each workflow: Dependabot updates the workflows of dotkit, dotkit those of the
    templates (Dependabot of a template works in the repositories made from it)."""
    out = []
    for d, owner in [(root / ".github/workflows", "dependabot")] + [
            (t / ".github/workflows", "dotkit") for t in sorted((root / "templates").glob("*"))]:
        if d.is_dir():
            out += [(p, owner) for p in sorted(d.iterdir()) if p.suffix in (".yml", ".yaml")]
    return out


def action_pins(text: str, path: str) -> List[Tuple[str, str, str]]:
    """(owner/repo, commit, tag) of each `uses:`; each one must be a commit with its release tag."""
    found = uses(text)
    lines = [ln for ln in text.splitlines() if re.match(r"\s*(-\s*)?uses:", ln)
             and not re.search(r"uses:\s*[\"']?(\.|docker:)", ln)]
    if len(lines) != len(found):
        raise ValueError(f"{path}: a uses: line does not parse.")
    for action, ref, tag in found:
        if not HEX40.fullmatch(ref) or not RELEASE.fullmatch(tag):
            raise ValueError(f"{path}: {action}@{ref} needs a full commit and its release tag in a comment.")
    return found


def check_action(repo: str, pins: List[Tuple[str, str, str, str]]) -> List[Pin]:
    """Rows for (path, owner, commit, tag) of one action. The candidates are published GitHub releases
    with a release tag (at least three numbers, no pre-release); each waits COOLDOWN_DAYS from its publication."""
    tags = {ref[len("refs/tags/"):]: sha for ref, sha in remote_refs(repo, "refs/tags/*").items()}
    for path, _, sha, tag in pins:
        if tags.get(tag) != sha:
            raise ValueError(f"{path}: {repo}@{sha} is not the commit of tag {tag} ({tags.get(tag, 'no such tag')}).")
    # The cooldown counts from the publication of the GitHub release, not from the date of the commit or
    # the tag: a new tag can point to an old commit.
    published = {}
    for rel in github_releases(repo):
        tag = rel.get("tag_name", "")
        if not rel.get("draft") and not rel.get("prerelease") and RELEASE.fullmatch(tag) and tag in tags:
            published[tag] = iso_epoch(rel["published_at"])
    if not published:
        raise ValueError(f"{repo} has no published release with a release tag.")
    newer = sorted(published, key=version_key)
    latest = newer[-1]
    out = []
    for path, owner, sha, tag in pins:
        later = [t for t in newer if version_key(t) > version_key(tag)]
        ripe = [t for t in later if days_old(published[t]) >= COOLDOWN_DAYS]
        eligible = ripe[-1] if ripe else tag
        if not later:
            reason = "up to date"
        elif not ripe:
            age = days_old(published[later[-1]])
            reason = f"held: {later[-1]} is {age:.0f} days old, cooldown {COOLDOWN_DAYS} days"
        else:
            reason = f"update to {eligible}" + ("" if eligible == latest else f"; {latest} waits for the cooldown")
            if version_key(eligible)[0][:1] != version_key(tag)[0][:1]:
                reason += f"; new major version (from {tag})"
        if owner == "dependabot" and later:
            reason += "; Dependabot writes it"
        target = eligible if eligible != tag else latest
        url = f"{GITHUB}{repo}/compare/{tag}...{target}" if target != tag else f"{GITHUB}{repo}/releases/tag/{tag}"
        out.append(Pin("action", repo, path, tag, max(latest, tag, key=version_key), eligible, reason, url, owner,
                       {"repo": repo, "sha": {t: tags[t] for t in {tag, eligible}}}))
    return out


def scan(root: Path, group: str) -> Iterator[Pin]:
    if group not in ("all", "routine"):
        return
    jobs = []
    for name, node in sorted(lock_inputs(root).items()):
        if "rev" in node["original"]:
            jobs.append((check_plugin, name, node, root))
        else:
            jobs.append((check_flake, name, node))
    actions: Dict[str, List[Tuple[str, str, str, str]]] = {}
    for file, owner in workflow_files(root):
        path = file.relative_to(root).as_posix()
        for repo, sha, tag in sorted(set(action_pins(file.read_text(encoding="utf-8"), path))):
            actions.setdefault(repo, []).append((path, owner, sha, tag))
    jobs += [(check_action, repo, pins) for repo, pins in sorted(actions.items())]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [pool.submit(job[0], *job[1:]) for job in jobs]
        for r in results:
            row = r.result()
            yield from (row if isinstance(row, list) else [row])


def apply(root: Path, rows: List[Pin]) -> None:
    """Write the eligible pins of dotkit-owned rows in root, a disposable checkout."""
    for r in rows:
        if r.owner != "dotkit" or r.source not in ("plugin", "action") or r.eligible == r.current:
            raise ValueError(f"{r.name} ({r.path}) is not a dotkit update.")
    plugins = [r for r in rows if r.source == "plugin"]
    if plugins:
        apply_plugins(root, plugins)
    for r in rows:
        if r.source == "action":
            apply_action(root, r)


def apply_action(root: Path, r: Pin) -> None:
    file = root / r.path
    text = file.read_text(encoding="utf-8")
    old, new = r.data["sha"][r.current], r.data["sha"][r.eligible]
    pattern = re.compile(r"(uses:\s*[\"']?" + re.escape(r.name) + r"(?:/[^\s\"'@#]*)?@)" + old
                         + r"([\"']?[ \t]*#[ \t]*)" + re.escape(r.current) + r"(?=\s|$)")
    text, n = pattern.subn(lambda m: m[1] + new + m[2] + r.eligible, text)
    if not n:
        raise ValueError(f"{r.path}: no {r.name}@{old} # {r.current}.")
    file.write_text(text, encoding="utf-8")
    found = action_pins(text, r.path)
    if (r.name, old, r.current) in found or (r.name, new, r.eligible) not in found:
        raise ValueError(f"{r.path}: the update of {r.name} did not apply.")


def apply_plugins(root: Path, rows: List[Pin]) -> None:
    flake = root / "flake.nix"
    text = flake.read_text(encoding="utf-8")
    old_lock = json.loads((root / "flake.lock").read_text(encoding="utf-8"))
    for r in rows:
        repo = r.data["repo"]
        current, _ = plugin_decl(text, r.name, repo)
        if current != r.current:
            raise ValueError(f"flake.nix pins {r.name} to {current}, not {r.current}.")
        start, end = plugin_block(text, r.name)
        block = text[start:end].replace(f"github:{repo}/{r.current}", f"github:{repo}/{r.eligible}")
        block = _DESCRIBE.sub(lambda m: m[1] + r.data["describe"], block, count=1)
        text = text[:start] + block + text[end:]
        if plugin_decl(text, r.name, repo) != (r.eligible, r.data["describe"]):
            raise ValueError(f"flake.nix: the update of {r.name} did not apply.")
    flake.write_text(text, encoding="utf-8")
    nix("flake", "lock", cwd=root)
    new_lock = json.loads((root / "flake.lock").read_text(encoding="utf-8"))
    expected = {}
    for r in rows:
        prefetch = json.loads(nix("flake", "prefetch", "--json", f"github:{r.data['repo']}/{r.eligible}", cwd=root))
        expected[r.name] = (r.eligible, prefetch["hash"], prefetch["locked"]["lastModified"])
    check_lock(old_lock, new_lock, expected)


def check_lock(old: dict, new: dict, expected: Dict[str, Tuple[str, str, int]]) -> None:
    """flake.lock changed only in the nodes of the updated plugins, each to its commit, with the
    narHash and lastModified of `nix flake prefetch`."""
    if {k: v for k, v in old.items() if k != "nodes"} != {k: v for k, v in new.items() if k != "nodes"}:
        raise ValueError("flake.lock: unexpected change outside the nodes.")
    names = set(old["nodes"]) | set(new["nodes"])
    changed = {n for n in names if old["nodes"].get(n) != new["nodes"].get(n)}
    if changed - set(expected):
        raise ValueError(f"flake.lock: unexpected change in {', '.join(sorted(changed - set(expected)))}.")
    for name, (rev, nar_hash, last_modified) in expected.items():
        was, now = old["nodes"].get(name), new["nodes"].get(name)
        if was is None or now is None:
            raise ValueError(f"flake.lock: no node {name}.")
        want = json.loads(json.dumps(was))
        want["original"]["rev"] = rev
        want["locked"].update(rev=rev, narHash=nar_hash, lastModified=last_modified)
        if now != want:
            raise ValueError(f"flake.lock: node {name} is not github:{was['original']['owner']}/"
                             f"{was['original']['repo']}/{rev} with the hash of nix flake prefetch.")
