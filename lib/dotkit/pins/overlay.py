"""The mise release that nix/mise.nix builds while Nixpkgs has an older one.

It has its own group, and so its own pull request: each Mac builds a new mise from source, for about
20 minutes, which a maintainer decides apart from the routine updates.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Iterator, List

from ..core import proc
from .gitpins import GITHUB, github_releases
from .model import Pin
from .releases import DEFAULT_COOLDOWN, NUMERIC, Release, _iso, _key, _locked_version, _now, _row

PATH = "nix/mise.nix"
REPO = "jdx/mise"
VERSION = re.compile(r'^  version = "([^"]+)";$', re.M)
# In the order of the file: the source, then the crates, which need the source.
HASH = re.compile(r'hash = "(sha256-[A-Za-z0-9+/]{43}=)";')
ATTRS = ("src", "cargoDeps")
FAKE = "sha256-" + "A" * 43 + "="
GOT = re.compile(r"^\s*got:\s+(sha256-\S{44})$", re.M)


def _pin(text: str) -> str:
    version = VERSION.findall(text)
    if len(version) != 1 or not NUMERIC.fullmatch(version[0]) or len(HASH.findall(text)) != len(ATTRS):
        raise ValueError(f"{PATH}: expected one version, the hash of the source, and the hash of the crates.")
    return version[0]


def scan(root: Path, group: str) -> Iterator[Pin]:
    if group not in ("all", "overlay") or not (root / PATH).exists():
        return
    current = _pin((root / PATH).read_text(encoding="utf-8"))
    releases = [Release(r["tag_name"][1:], _iso(r["published_at"]), r["html_url"])
                for r in github_releases(REPO, until=f"v{current}")
                if not r["draft"] and not r["prerelease"] and re.fullmatch(r"v\d+(\.\d+)+", r["tag_name"])]
    row = _row("overlay", "mise", PATH, current, releases, DEFAULT_COOLDOWN, _now())
    locked = _locked_version(root, "mise")
    if _key(locked) >= _key(current):
        # An update would build from source again what Nixpkgs has in its cache.
        row = replace(row, eligible=current, reason=f"Nixpkgs has {locked}: remove {PATH} and its overlay",
                      url=f"{GITHUB}{REPO}/releases/tag/v{current}")
    yield row


def _build(root: Path, attr: str) -> proc.Result:
    return proc.run(["nix", "--extra-experimental-features", "nix-command flakes", "build", "--no-link",
                     f".#ci-mise.{attr}"], cwd=root, stdin=proc.DEVNULL, stdout=proc.CAPTURE, stderr=proc.CAPTURE)


def _real_hash(root: Path, attr: str) -> str:
    """The hash that Nix reports for the output of attr, while the file has a fake one."""
    r = _build(root, attr)
    got = GOT.findall(r.err)
    if r.ok or len(got) != 1:
        raise ValueError(f"cannot read the hash of ci-mise.{attr}: {r.err.strip()[-2000:] or 'the build passed'}")
    return got[0]


def apply(root: Path, rows: List[Pin]) -> None:
    if not rows:
        return
    (r,) = rows
    path = root / PATH
    text = path.read_text(encoding="utf-8")
    if _pin(text) != r.current:
        raise ValueError(f"{PATH}: the version is not {r.current}.")
    text = HASH.sub(f'hash = "{FAKE}";', VERSION.sub(f'  version = "{r.eligible}";', text))
    for attr in ATTRS:
        path.write_text(text, encoding="utf-8")
        text = text.replace(FAKE, _real_hash(root, attr), 1)
    path.write_text(text, encoding="utf-8")
    for attr in ATTRS:
        built = _build(root, attr)
        if not built.ok:
            raise ValueError(f"{PATH}: ci-mise.{attr} does not build: {built.err.strip()[-2000:]}")
