"""Release pins that dotkit owns: the exact runtimes of config/mise.toml, the wheels of
lib/dotkit/_vendor/vendor.txt, and the Nix release that scripts/setup installs.

scan() reads each pin from its declaration and the upstream release records. apply() writes the
eligible versions into a disposable checkout. Both raise ValueError for input they cannot verify.
Subprocess output is always captured, so the report on stdout stays clean.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from ..core.mise_toml import tomllib
from .model import Pin

MISE = "config/mise.toml"
VENDOR = "lib/dotkit/_vendor/vendor.txt"
SETUP = "scripts/setup"
RUN = "lib/run.py"
GROUPS = {"all": ("mise", "vendor", "bootstrap"), "routine": ("mise", "vendor"), "bootstrap": ("bootstrap",)}
DEFAULT_COOLDOWN = timedelta(days=7)
SYSTEM = "aarch64-darwin"
NIX = "https://releases.nixos.org/nix"
NUMERIC = re.compile(r"\d+(\.\d+)+")
PROFILE_LINE = 'cat "$profile_target"'


@dataclass(frozen=True)
class Release:
    version: str
    date: Optional[datetime]
    url: str
    block: str = ""  # Why the release cannot be the pin; "" when it can.
    data: dict = field(default_factory=dict)


def scan(root: Path, group: str) -> Iterator[Pin]:
    if group not in GROUPS:
        raise ValueError(f"Unknown pin group: {group}.")
    now = _now()
    if "mise" in GROUPS[group]:
        yield from _scan_mise(root, now)
    if "vendor" in GROUPS[group]:
        yield from _scan_vendor(root, now)
    if "bootstrap" in GROUPS[group]:
        yield from _scan_bootstrap(root, now)


def apply(root: Path, rows: Sequence[Pin]) -> None:
    writers = {"mise": _apply_mise, "vendor": _apply_vendor, "bootstrap": _apply_bootstrap}
    unknown = {r.source for r in rows}.difference(writers)
    if unknown:
        raise ValueError(f"No release writer for source: {min(unknown)}.")
    for source, write in writers.items():
        batch = [r for r in rows if r.source == source and r.eligible != r.current]
        if batch:
            write(root, batch)



def _now() -> datetime:
    return datetime.now(timezone.utc)


def _curl(args: List[str]) -> bytes:
    argv = ["curl", "-fsSL", "--proto", "=https", "--max-time", "300", "--retry", "3", "--retry-all-errors", *args]
    p = subprocess.run(argv, capture_output=True)
    if p.returncode:
        raise ValueError(f"cannot read {args[-1]}: {p.stderr.decode(errors='replace').strip() or p.returncode}")
    return p.stdout


def _get(url: str) -> bytes:
    return _curl([url])


def _get_dated(url: str) -> Tuple[bytes, datetime]:
    """The body and the Last-Modified time of url."""
    with tempfile.TemporaryDirectory() as tmp:
        headers = Path(tmp) / "headers"
        body = _curl(["--dump-header", str(headers), url])
        head = headers.read_bytes().strip().split(b"\r\n\r\n")[-1]
    m = re.search(rb"^last-modified:\s*(.+?)\r?$", head, re.I | re.M)
    if not m:
        raise ValueError(f"{url} has no Last-Modified time.")
    return body, parsedate_to_datetime(m.group(1).decode())


def _download(url: str, dest: Path) -> None:
    _curl(["--output", str(dest), url])


def _locked_nix(root: Path) -> str:
    """The Nix of nix.package (nixVersions.latest) in the Nixpkgs of flake.lock."""
    attr = f"nixpkgs#legacyPackages.{SYSTEM}.nixVersions.latest.version"
    try:
        p = subprocess.run(["nix", "eval", "--raw", "--inputs-from", str(root), attr], capture_output=True)
    except FileNotFoundError:
        raise ValueError("nix is needed to read the Nix version of the locked Nixpkgs.") from None
    if p.returncode:
        raise ValueError(f"cannot read the Nix version of the locked Nixpkgs: {p.stderr.decode(errors='replace').strip()}")
    # Nixpkgs adds "+1" to the version of a release that it patches: 2.36.1+1.
    return p.stdout.decode().strip().split("+")[0]


def _json(url: str):
    try:
        return json.loads(_get(url))
    except ValueError:
        raise ValueError(f"{url} did not return JSON.") from None



def _key(version: str) -> Tuple[int, ...]:
    parts = [int(p) for p in version.split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _row(source: str, name: str, path: str, current: str, releases: Sequence[Release],
         cooldown: timedelta, now: datetime, data: Optional[dict] = None) -> Pin:
    by = {_key(r.version): r for r in releases}
    if _key(current) not in by:
        raise ValueError(f"{path}: {name} {current} is not a release upstream.")
    newer = sorted((r for r in releases if _key(r.version) > _key(current)), key=lambda r: _key(r.version), reverse=True)
    eligible = next((r for r in newer if not r.block and r.date and r.date + cooldown <= now), by[_key(current)])
    notes: Dict[str, str] = {}
    for r in newer:
        if _key(r.version) <= _key(eligible.version):
            break
        if r.block:
            notes.setdefault(r.block, f"{r.version}: {r.block}")
        else:
            until = (r.date + cooldown).date() if r.date else "unknown"
            notes.setdefault("cooldown", f"{r.version}: in the {cooldown.days}-day cooldown until {until}")
    changed = eligible.version != current
    reason = "; ".join(notes.values()) or ("update" if changed else "up to date")
    shown = eligible if changed else (newer[0] if newer else by[_key(current)])
    return Pin(source=source, name=name, path=path, current=current, latest=newer[0].version if newer else current,
               eligible=eligible.version if changed else current, reason=reason, url=shown.url,
               data=dict(data or {}, release=eligible.data))


def _iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))



LINES = {"node": 1, "python": 2, "ruby": 2, "bun": 1}
NOTES = {"node": "https://github.com/nodejs/node/releases/tag/v{v}",
         "bun": "https://github.com/oven-sh/bun/releases/tag/bun-v{v}",
         "python": "https://www.python.org/downloads/release/python-{nodots}/",
         "ruby": "https://www.ruby-lang.org/en/downloads/releases/"}


def _mise_latest(request: str, age: str) -> str:
    """The newest release for a mise version request, released at least age ago; "" when there is none.
    It runs outside the caller's project with an empty global config file."""
    with tempfile.TemporaryDirectory(prefix="dotkit-mise-") as tmp:
        empty = Path(tmp) / "config.toml"
        empty.write_text("")
        env = dict(os.environ, MISE_GLOBAL_CONFIG_FILE=str(empty), MISE_QUIET="1")
        try:
            p = subprocess.run(["mise", "latest", "--minimum-release-age", age, request],
                               cwd=tmp, env=env, capture_output=True)
        except FileNotFoundError:
            raise ValueError("mise is needed to read the runtime releases.") from None
    if p.returncode:
        raise ValueError(f"mise latest {request}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout.decode().strip()


def _mise_toml(root: Path) -> dict:
    try:
        return tomllib.loads((root / MISE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ValueError(f"cannot read {MISE}: {e}") from None


def _scan_mise(root: Path, now: datetime) -> Iterator[Pin]:
    data = _mise_toml(root)
    default = str(data.get("settings", {}).get("minimum_release_age", "7d"))
    for key, value in data.get("tools", {}).items():
        current = value.get("version") if isinstance(value, dict) else value
        if not isinstance(current, str) or not NUMERIC.fullmatch(current):
            continue  # "latest" or a track such as "22": mise resolves it, there is no pin to update.
        if key not in LINES:
            raise ValueError(f"{MISE}: no release line for the exact pin {key} = {current!r}.")
        exact = _mise_latest(f"{key}@{current}", "0s")
        if not exact:
            raise ValueError(f"{MISE}: {key} {current} is not a release that mise knows.")
        if exact != current:
            continue  # A track such as "3.14": mise resolves it to {exact}.
        age = str(value.get("minimum_release_age", default)) if isinstance(value, dict) else default
        line = ".".join(current.split(".")[:LINES[key]])
        eligible = _mise_latest(f"{key}@{line}", age)
        newest_in_line = _mise_latest(f"{key}@{line}", "0s")
        latest = _mise_latest(key, "0s")
        if not newest_in_line or not latest:
            raise ValueError(f"mise returned no latest release for {key} or its {line} line.")
        if not eligible or _key(eligible) < _key(current):
            eligible = current
        notes = []
        if latest and _key(latest) > _key(newest_in_line):
            notes.append(f"{latest}: outside the {line} line")
        if _key(newest_in_line) > _key(eligible):
            notes.append(f"{newest_in_line}: in the {age} cooldown")
        changed = eligible != current
        shown = eligible if changed else latest or current
        yield Pin(source="mise", name=key, path=MISE, current=current, latest=latest or current, eligible=eligible,
                  reason="; ".join(notes) or ("update" if changed else "up to date"),
                  url=NOTES[key].format(v=shown, nodots=shown.replace(".", "")), data={"key": key})


def _apply_mise(root: Path, rows: Sequence[Pin]) -> None:
    path = root / MISE
    text = path.read_text(encoding="utf-8")
    before = _mise_toml(root)
    for r in rows:
        key = re.escape(r.data["key"])
        line = re.compile(rf'^([ \t]*(?:{key}|"{key}")[ \t]*=.*?")({re.escape(r.current)})(".*)$', re.M)
        text, n = line.subn(lambda m: m.group(1) + r.eligible + m.group(3), text)
        if n != 1:
            raise ValueError(f"{MISE}: found {n} lines for {r.name} {r.current}, expected one.")
        tools = before["tools"]
        tools[r.data["key"]] = (dict(tools[r.data["key"]], version=r.eligible)
                                if isinstance(tools[r.data["key"]], dict) else r.eligible)
    path.write_text(text, encoding="utf-8")
    if _mise_toml(root) != before:
        raise ValueError(f"{MISE}: the update changed more than the pinned versions.")



VENDOR_LINE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+) --hash=sha256:([0-9a-f]{64})")
SPEC = re.compile(r"(~=|===|==|!=|<=|>=|<|>)\s*(\d+(?:\.\d+)*)(\.\*)?")


def _min_python(root: Path) -> Tuple[int, int]:
    m = re.search(r"sys\.version_info < \((\d+), (\d+)\)", (root / RUN).read_text(encoding="utf-8"))
    if not m:
        raise ValueError(f"{RUN}: cannot find the minimum Python version.")
    return int(m.group(1)), int(m.group(2))


def _allows(spec: str, py: Tuple[int, ...]) -> Optional[bool]:
    """Whether a Requires-Python specifier allows Python py; None when the specifier cannot be read."""
    for clause in filter(None, (c.strip() for c in spec.split(","))):
        m = SPEC.fullmatch(clause)
        if not m:
            return None
        op, s, star = m.group(1), tuple(int(p) for p in m.group(2).split(".")), bool(m.group(3))
        n = max(len(s), len(py))
        a, b = py + (0,) * (n - len(py)), s + (0,) * (n - len(s))
        if star and op in ("==", "!="):
            ok = (py + (0,) * len(s))[:len(s)] == s
            ok = ok if op == "==" else not ok
        elif star:
            return None
        elif op == "~=":
            ok = a >= b and len(s) > 1 and a[:len(s) - 1] == s[:-1]
        else:
            ok = {"==": a == b, "===": a == b, "!=": a != b, "<=": a <= b, ">=": a >= b, "<": a < b, ">": a > b}[op]
        if not ok:
            return False
    return True


def _pure(filename: str, py: Tuple[int, int]) -> bool:
    parts = filename[:-len(".whl")].split("-")
    if not filename.endswith(".whl") or len(parts) < 5:
        return False
    tags, abi, plat = parts[-3:]
    def fits(t):
        m = re.fullmatch(r"py(\d)(\d*)", t)
        return bool(m) and int(m.group(1)) == py[0] and (not m.group(2) or int(m.group(2)) <= py[1])
    return abi == "none" and plat == "any" and any(fits(t) for t in tags.split("."))


def _pypi(name: str, py: Tuple[int, int]) -> Tuple[List[Release], Dict[str, set]]:
    """The final releases of a package, and the sha256 of all files of each version."""
    data = _json(f"https://pypi.org/pypi/{name}/json")
    out, hashes = [], {}
    for version, files in (data.get("releases") or {}).items():
        if not NUMERIC.fullmatch(version) and not version.isdigit():
            continue
        if not files:
            continue
        hashes[version] = {f["digests"]["sha256"] for f in files}
        date = min(_iso(f["upload_time_iso_8601"]) for f in files)
        url = f"https://pypi.org/project/{name}/{version}/"
        live = [f for f in files if not f.get("yanked")]
        wheels = [f for f in live if f.get("packagetype") == "bdist_wheel" and _pure(f["filename"], py)]
        if not live:
            out.append(Release(version, date, url, "yanked"))
        elif not wheels:
            out.append(Release(version, date, url, "no pure Python wheel"))
        else:
            wheel = wheels[0]
            spec = wheel.get("requires_python") or ""
            allows = _allows(spec, py)
            block = ("" if allows else f"cannot read Requires-Python {spec!r}" if allows is None
                     else f"needs Python {spec}, dotkit supports {py[0]}.{py[1]}")
            # The cooldown starts when the wheel that dotkit takes was uploaded.
            out.append(Release(version, _iso(wheel["upload_time_iso_8601"]), url, block,
                               {"sha256": wheel["digests"]["sha256"], "url": wheel["url"], "filename": wheel["filename"]}))
    return out, hashes


def _vendor_pins(root: Path) -> List[Tuple[str, str, str]]:
    pins = []
    for line in (root / VENDOR).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = VENDOR_LINE.fullmatch(line.strip())
        if not m:
            raise ValueError(f"{VENDOR}: cannot read the line {line!r}.")
        pins.append(m.groups())
    return pins


def _scan_vendor(root: Path, now: datetime) -> Iterator[Pin]:
    py = _min_python(root)
    for name, current, sha in _vendor_pins(root):
        releases, hashes = _pypi(name, py)
        if sha not in hashes.get(current, ()):
            raise ValueError(f"{VENDOR}: the hash of {name} {current} is not a file of that release on PyPI.")
        yield _row("vendor", name, VENDOR, current, releases, DEFAULT_COOLDOWN, now)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _regenerate_vendor(root: Path) -> None:
    p = subprocess.run([sys.executable, str(root / "lib/tools/vendor.py")], cwd=root, capture_output=True)
    if p.returncode:
        raise ValueError(f"lib/tools/vendor.py failed: {p.stderr.decode(errors='replace').strip()}")


def _apply_vendor(root: Path, rows: Sequence[Pin]) -> None:
    updates = {r.name: r for r in rows}
    with tempfile.TemporaryDirectory(prefix="dotkit-wheel-") as tmp:
        for r in rows:
            wheel = r.data["release"]
            dest = Path(tmp) / "candidate.whl"
            _download(wheel["url"], dest)
            if _sha256(dest) != wheel["sha256"]:
                raise ValueError(f"{r.name} {r.eligible}: the wheel does not match its PyPI hash.")
    path = root / VENDOR
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = VENDOR_LINE.fullmatch(line.strip())
        r = updates.pop(m.group(1), None) if m else None
        if r and m.group(2) != r.current:
            raise ValueError(f"{VENDOR}: {r.name} is {m.group(2)}, not {r.current}.")
        lines.append(f"{r.name}=={r.eligible} --hash=sha256:{r.data['release']['sha256']}" if r else line)
    if updates:
        raise ValueError(f"{VENDOR}: no line for {min(updates)}.")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _regenerate_vendor(root)
    found = {}
    for d in path.parent.glob("*.dist-info"):
        name, version = d.name[:-len(".dist-info")].rsplit("-", 1)
        found[name.lower().replace("-", "_")] = version
    want = {n.lower().replace("-", "_"): v for n, v, _ in _vendor_pins(root)}
    if found != want:
        raise ValueError(f"lib/tools/vendor.py unpacked {found}, expected {want}.")



SETUP_NAME = re.compile(rf"^[ \t]*local name='nix-([0-9.]+)-{SYSTEM}'$", re.M)
SETUP_URL = re.compile(r'^[ \t]*local url="https://releases\.nixos\.org/nix/nix-([0-9.]+)/\$name\.tar\.xz"$', re.M)
SETUP_SHA = re.compile(r"^[ \t]*local sha256='([0-9a-f]{64})'$", re.M)


def _setup_pin(text: str) -> Tuple[str, str]:
    found = [p.findall(text) for p in (SETUP_NAME, SETUP_URL, SETUP_SHA)]
    if any(len(f) != 1 for f in found) or found[0][0] != found[1][0]:
        raise ValueError(f"{SETUP}: expected one Nix release name, URL and sha256 with the same version.")
    return found[0][0], found[2][0]


def _installer_hash(script: bytes, version: str) -> Optional[str]:
    m = re.search(rf"hash=([0-9a-f]{{64}})\s+path=\S*/nix-{re.escape(version)}-{SYSTEM}\.tar\.xz\s+system={SYSTEM}\b",
                  script.decode(errors="replace"))
    return m.group(1) if m else None


def _nix_versions() -> List[str]:
    xml = _get("https://nix-releases.s3.amazonaws.com/?delimiter=/&prefix=nix/").decode()
    if "<IsTruncated>false</IsTruncated>" not in xml:
        raise ValueError("The list of Nix releases is incomplete.")
    return [v for v in re.findall(r"<Prefix>nix/nix-([^/<]+)/</Prefix>", xml) if NUMERIC.fullmatch(v)]


def _scan_bootstrap(root: Path, now: datetime) -> Iterator[Pin]:
    current, sha = _setup_pin((root / SETUP).read_text(encoding="utf-8"))
    script = _get(f"{NIX}/nix-{current}/install")
    if _installer_hash(script, current) != sha:
        raise ValueError(f"{SETUP}: the sha256 of Nix {current} is not the one of its official installer.")
    locked = _locked_nix(root)
    releases = []
    for v in _nix_versions():
        url = f"https://github.com/NixOS/nix/compare/{current}...{v}"
        if _key(v) <= _key(current):
            releases.append(Release(v, None, url))
        elif _key(v) > _key(locked):
            releases.append(Release(v, None, url, f"newer than Nix {locked} of the locked Nixpkgs"))
        else:
            body, date = _get_dated(f"{NIX}/nix-{v}/install")
            h = _installer_hash(body, v)
            data = {"sha256": h, "url": f"{NIX}/nix-{v}/nix-{v}-{SYSTEM}.tar.xz"}
            releases.append(Release(v, date, url, "" if h else f"no {SYSTEM} build", data))
    yield _row("bootstrap", "nix", SETUP, current, releases, DEFAULT_COOLDOWN, now, {"locked": locked})


def check_installer(tarball: Path, version: str) -> None:
    """The setup patch of install-multi-user needs exactly one line `cat "$profile_target"`."""
    member = f"nix-{version}-{SYSTEM}/install-multi-user"
    try:
        with tarfile.open(tarball, "r:xz") as tar:
            f = tar.extractfile(member)
            text = f.read().decode(errors="replace") if f else ""
    except (tarfile.TarError, KeyError, OSError) as e:
        raise ValueError(f"cannot read {member} of the Nix tarball: {e}") from None
    n = sum(line.lstrip(" ") == PROFILE_LINE for line in text.splitlines())
    if n != 1:
        raise ValueError(f"Nix {version}: install-multi-user has {n} profile lines for the setup patch, expected one.")


def _apply_bootstrap(root: Path, rows: Sequence[Pin]) -> None:
    (r,) = rows
    release = r.data["release"]
    with tempfile.TemporaryDirectory(prefix="dotkit-nix-") as tmp:
        tarball = Path(tmp) / f"nix-{r.eligible}-{SYSTEM}.tar.xz"
        _download(release["url"], tarball)
        if _sha256(tarball) != release["sha256"]:
            raise ValueError(f"Nix {r.eligible}: the tarball does not match the sha256 of its official installer.")
        check_installer(tarball, r.eligible)
    path = root / SETUP
    text = path.read_text(encoding="utf-8")
    if _setup_pin(text)[0] != r.current:
        raise ValueError(f"{SETUP}: the Nix release is not {r.current}.")
    text = SETUP_NAME.sub(lambda m: m.group(0).replace(r.current, r.eligible), text)
    text = SETUP_URL.sub(lambda m: m.group(0).replace(r.current, r.eligible), text)
    text = SETUP_SHA.sub(lambda m: m.group(0).replace(m.group(1), release["sha256"]), text)
    path.write_text(text, encoding="utf-8")
    if _setup_pin(text) != (r.eligible, release["sha256"]):
        raise ValueError(f"{SETUP}: the Nix update did not write the expected pin.")
