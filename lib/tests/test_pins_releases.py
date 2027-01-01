"""dotkit.pins.releases: the runtimes of config/mise.toml, the vendored wheels, and the bootstrap Nix, with
fake upstream records."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from dotkit.pins import releases

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
OLD = "2026-10-01"
NEW = "2026-12-06"
SHA = "a" * 64

MISE = """[tools]
node = "24.1.0"
python = "3.14.1"
ruby = { version = "3.4.1", minimum_release_age = "1d" }
uv = { version = "latest", minimum_release_age = "1d" }

[settings]
minimum_release_age = "7d"
"""
SETUP = f"""ensure_nix() {{
  local name='nix-2.35.2-aarch64-darwin'
  local url="https://releases.nixos.org/nix/nix-2.35.2/$name.tar.xz"
  local sha256='{SHA}'
}}
"""


def wheel(name, version, sha, requires=">=3.8", tag="py3-none-any", date=OLD, yanked=False):
    filename = f"{name}-{version}-{tag}.whl"
    return {"filename": filename, "packagetype": "bdist_wheel", "requires_python": requires, "yanked": yanked,
            "digests": {"sha256": sha}, "url": f"https://files.example/{filename}",
            "upload_time_iso_8601": date + "T00:00:00.000000Z"}


def installer(version, sha):
    return (f"hash={sha}\n        path=x/nix-{version}-aarch64-darwin.tar.xz\n"
            f"        system=aarch64-darwin\n").encode()


class Upstream:
    """The fake web: URL -> body."""

    def __init__(self):
        # Tool -> (version, days since release), as `mise latest` sees them.
        self.mise = {"node": [("24.1.0", 60), ("24.2.0", 30), ("25.0.0", 30)],
                     "python": [("3.14.1", 60), ("3.14.2", 2)],
                     "ruby": [("3.4.1", 60), ("3.4.2", 2)]}
        self.pypi = {"tomli": {"2.0.0": [wheel("tomli", "2.0.0", "1" * 64)],
                               "2.1.0": [wheel("tomli", "2.1.0", "2" * 64)],
                               "2.2.0": [wheel("tomli", "2.2.0", "3" * 64, requires=">=3.10")],
                               "3.0.0rc1": [wheel("tomli", "3.0.0rc1", "4" * 64)]}}
        self.vendor = "# c\ntomli==2.0.0 --hash=sha256:" + "1" * 64 + "\n"
        self.nix = ["2.35.2", "2.36.0", "2.37.0", "2.38pre1"]
        self.installers = {"2.35.2": installer("2.35.2", SHA), "2.36.0": installer("2.36.0", "b" * 64),
                           "2.37.0": installer("2.37.0", "c" * 64)}
        self.locked = "2.36.0"

    def get(self, url):
        if url.startswith("https://pypi.org/pypi/"):
            return json.dumps({"releases": self.pypi[url.split("/")[4]]}).encode()
        if url.startswith("https://nix-releases.s3"):
            return ("<IsTruncated>false</IsTruncated>"
                    + "".join(f"<Prefix>nix/nix-{v}/</Prefix>" for v in self.nix)).encode()
        if url.endswith("/install"):
            return self.installers[url.split("/")[-2][len("nix-"):]]
        raise AssertionError(url)

    def mise_latest(self, request, age):
        tool, _, prefix = request.partition("@")
        days = {"0s": 0, "1d": 1, "7d": 7}[age]
        found = [v for v, d in self.mise[tool] if d >= days and (not prefix or (v + ".").startswith(prefix + "."))]
        return max(found, key=lambda v: tuple(map(int, v.split("."))), default="")

    def get_dated(self, url):
        return self.get(url), NOW - timedelta(days=30)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.up = Upstream()
        self.write("config/mise.toml", MISE)
        self.write("lib/run.py", "if sys.version_info < (3, 9):\n    pass\n")
        self.write("scripts/setup", SETUP)
        for name, value in (("_now", lambda: NOW), ("_get", self.up.get), ("_get_dated", self.up.get_dated),
                            ("_locked_nix", lambda root: self.up.locked),
                            ("_mise_latest", self.up.mise_latest)):
            p = mock.patch.object(releases, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, path, text):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def rows(self, group="all"):
        self.write("lib/dotkit/_vendor/vendor.txt", self.up.vendor)
        return {r.name: r for r in releases.scan(self.root, group)}



class ScanTests(Base):
    def test_groups(self):
        self.assertEqual(set(self.rows("routine")), {"node", "python", "ruby", "tomli"})
        self.assertEqual(set(self.rows("bootstrap")), {"nix"})
        with self.assertRaises(ValueError):
            self.rows("other")

    def test_each_exact_pin_of_the_base_has_a_release_line(self):
        tools = releases._mise_toml(Path(__file__).resolve().parents[2])["tools"]
        exact = {k for k, v in tools.items()
                 if releases.NUMERIC.fullmatch(v.get("version", "") if isinstance(v, dict) else v)}
        self.assertLessEqual(exact, set(releases.LINES) & set(releases.NOTES))
        self.assertIn("bun", exact)

    def test_runtime_stays_on_its_line(self):
        r = self.rows()["node"]
        self.assertEqual((r.source, r.path, r.current, r.latest, r.eligible),
                         ("mise", "config/mise.toml", "24.1.0", "25.0.0", "24.2.0"))
        self.assertEqual(r.reason, "25.0.0: outside the 24 line")
        self.assertEqual(r.url, "https://github.com/nodejs/node/releases/tag/v24.2.0")

    def test_cooldown_holds_a_release(self):
        r = self.rows()["python"]
        self.assertEqual((r.latest, r.eligible, r.reason), ("3.14.2", "3.14.1", "3.14.2: in the 7d cooldown"))

    def test_tool_cooldown_replaces_the_default(self):
        r = self.rows()["ruby"]
        self.assertEqual((r.latest, r.eligible, r.reason), ("3.4.2", "3.4.2", "update"))

    def test_floating_tools_and_tracks_are_not_pins(self):
        self.write("config/mise.toml", MISE.replace('"3.14.1"', '"3.14"'))
        self.assertEqual(set(self.rows("routine")), {"node", "ruby", "tomli"})

    def test_unclassified_exact_pin_fails(self):
        self.write("config/mise.toml", MISE.replace("[tools]", '[tools]\ngo = "1.25.0"'))
        with self.assertRaisesRegex(ValueError, "no release line for the exact pin go"):
            self.rows()

    def test_current_pin_unknown_upstream_fails(self):
        self.write("config/mise.toml", MISE.replace("24.1.0", "24.0.9"))
        with self.assertRaisesRegex(ValueError, "node 24.0.9 is not a release that mise knows"):
            self.rows()

    def test_wheel_that_drops_python_39_is_held(self):
        r = self.rows()["tomli"]
        self.assertEqual((r.source, r.current, r.latest, r.eligible), ("vendor", "2.0.0", "2.2.0", "2.1.0"))
        self.assertEqual(r.reason, "2.2.0: needs Python >=3.10, dotkit supports 3.9")
        self.assertEqual(r.data["release"]["sha256"], "2" * 64)

    def test_wheel_cooldown_uses_the_wheel_upload(self):
        sdist = dict(wheel("tomli", "2.1.0", "5" * 64), packagetype="sdist", filename="tomli-2.1.0.tar.gz")
        self.up.pypi["tomli"]["2.1.0"] = [sdist, wheel("tomli", "2.1.0", "2" * 64, date=NEW)]
        r = self.rows()["tomli"]
        self.assertEqual((r.eligible, r.reason), ("2.0.0", "2.2.0: needs Python >=3.10, dotkit supports 3.9; "
                                                            "2.1.0: in the 7-day cooldown until 2026-12-13"))

    def test_minimum_python_comes_from_run_py(self):
        self.write("lib/run.py", "if sys.version_info < (3, 10):\n")
        self.assertEqual(self.rows()["tomli"].eligible, "2.2.0")

    def test_unsupported_wheels(self):
        self.up.pypi["tomli"]["2.1.0"] = [wheel("tomli", "2.1.0", "2" * 64, tag="cp39-cp39-macosx_11_0_arm64")]
        self.up.pypi["tomli"]["2.2.0"] = [wheel("tomli", "2.2.0", "3" * 64, tag="py310-none-any", requires="")]
        r = self.rows()["tomli"]
        self.assertEqual(r.eligible, "2.0.0")
        self.assertEqual(r.reason, "2.2.0: no pure Python wheel")

    def test_yanked_and_unreadable_metadata(self):
        self.up.pypi["tomli"]["2.1.0"] = [wheel("tomli", "2.1.0", "2" * 64, requires="python3 please")]
        self.up.pypi["tomli"]["2.2.0"] = [wheel("tomli", "2.2.0", "3" * 64, yanked=True)]
        r = self.rows()["tomli"]
        self.assertEqual(r.eligible, "2.0.0")
        self.assertEqual(r.reason, "2.2.0: yanked; 2.1.0: cannot read Requires-Python 'python3 please'")

    def test_vendor_hash_mismatch_fails(self):
        self.up.vendor = "tomli==2.0.0 --hash=sha256:" + "9" * 64 + "\n"
        with self.assertRaisesRegex(ValueError, "hash of tomli 2.0.0"):
            self.rows()

    def test_unreadable_vendor_line_fails(self):
        self.up.vendor = "tomli>=2.0.0\n"
        with self.assertRaisesRegex(ValueError, "cannot read the line"):
            self.rows()

    def test_bootstrap_waits_for_the_locked_nixpkgs(self):
        r = self.rows()["nix"]
        self.assertEqual((r.source, r.path, r.current, r.latest, r.eligible),
                         ("bootstrap", "scripts/setup", "2.35.2", "2.37.0", "2.36.0"))
        self.assertEqual(r.reason, "2.37.0: newer than Nix 2.36.0 of the locked Nixpkgs")
        self.assertEqual(r.data["release"], {"sha256": "b" * 64,
                                             "url": "https://releases.nixos.org/nix/nix-2.36.0/nix-2.36.0-aarch64-darwin.tar.xz"})

    def test_bootstrap_without_a_darwin_build(self):
        self.up.installers["2.36.0"] = b"hash=" + b"b" * 64 + b"\n path=x/nix-2.36.0-x86_64-linux.tar.xz\n system=x86_64-linux\n"
        r = self.rows()["nix"]
        self.assertEqual((r.eligible, r.reason), ("2.35.2", "2.37.0: newer than Nix 2.36.0 of the locked Nixpkgs; "
                                                               "2.36.0: no aarch64-darwin build"))

    def test_bootstrap_hash_not_official_fails(self):
        self.up.installers["2.35.2"] = installer("2.35.2", "f" * 64)
        with self.assertRaisesRegex(ValueError, "not the one of its official installer"):
            self.rows("bootstrap")

    def test_bootstrap_inconsistent_setup_fails(self):
        self.write("scripts/setup", SETUP.replace("nix/nix-2.35.2/", "nix/nix-2.35.1/"))
        with self.assertRaisesRegex(ValueError, "same version"):
            self.rows("bootstrap")


class LockedNixTests(unittest.TestCase):
    def test_drops_the_nixpkgs_patch_suffix(self):
        for version in ("2.36.1+1", "2.36.1"):
            done = subprocess.CompletedProcess([], 0, version.encode(), b"")
            with self.subTest(version), mock.patch.object(releases.subprocess, "run", return_value=done):
                self.assertEqual(releases._locked_nix(Path("/")), "2.36.1")


class ApplyTests(Base):
    def tarball(self, version, script):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:xz") as tar:
            data = script.encode()
            info = tarfile.TarInfo(f"nix-{version}-aarch64-darwin/install-multi-user")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def serve(self, files):
        def download(url, dest):
            dest.write_bytes(files[url])
        p = mock.patch.object(releases, "_download", download)
        p.start()
        self.addCleanup(p.stop)

    def test_mise_writes_only_the_versions(self):
        rows = self.rows("routine")
        self.assertEqual(rows["python"].eligible, rows["python"].current)
        releases.apply(self.root, [rows["node"], rows["ruby"], rows["python"]])
        self.assertEqual((self.root / "config/mise.toml").read_text(),
                         MISE.replace("24.1.0", "24.2.0").replace("3.4.1", "3.4.2"))

    def test_vendor_verifies_the_wheel_and_regenerates(self):
        row = self.rows()["tomli"]
        url = row.data["release"]["url"]

        def regenerate(root):
            (root / "lib/dotkit/_vendor/tomli-2.1.0.dist-info").mkdir()
        with mock.patch.object(releases, "_regenerate_vendor", regenerate):
            self.serve({url: b"wheel"})
            with self.assertRaisesRegex(ValueError, "does not match its PyPI hash"):
                releases.apply(self.root, [row])
            self.assertEqual((self.root / releases.VENDOR).read_text(), self.up.vendor)
            row.data["release"]["sha256"] = hashlib.sha256(b"wheel").hexdigest()
            releases.apply(self.root, [row])
        self.assertEqual((self.root / releases.VENDOR).read_text(),
                         f"# c\ntomli==2.1.0 --hash=sha256:{hashlib.sha256(b'wheel').hexdigest()}\n")

    def bootstrap(self, script):
        row = self.rows("bootstrap")["nix"]
        body = self.tarball("2.36.0", script)
        row.data["release"]["sha256"] = hashlib.sha256(body).hexdigest()
        self.serve({row.data["release"]["url"]: body})
        return row

    def test_bootstrap_checks_the_installer_patch(self):
        row = self.bootstrap('  cat "$profile_target"\n  cat "$profile_target"\n')
        with self.assertRaisesRegex(ValueError, "2 profile lines"):
            releases.apply(self.root, [row])
        self.assertEqual((self.root / "scripts/setup").read_text(), SETUP)

    def test_bootstrap_rewrites_the_setup_pin(self):
        row = self.bootstrap('x\n    cat "$profile_target"\n')
        releases.apply(self.root, [row])
        self.assertEqual((self.root / "scripts/setup").read_text(),
                         SETUP.replace("2.35.2", "2.36.0").replace(SHA, row.data["release"]["sha256"]))

    def test_bootstrap_tarball_mismatch(self):
        row = self.bootstrap('cat "$profile_target"\n')
        row.data["release"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "does not match the sha256"):
            releases.apply(self.root, [row])


if __name__ == "__main__":
    unittest.main()
