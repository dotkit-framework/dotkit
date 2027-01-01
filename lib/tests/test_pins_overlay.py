"""dotkit.pins.overlay: the mise release that nix/mise.nix builds, with fake GitHub releases and a fake Nix."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from dotkit.core import proc
from dotkit.core.env import DOTKIT
from dotkit.pins import overlay

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
OLD_SRC, OLD_CRATES, SRC, CRATES = ("sha256-" + c * 43 + "=" for c in "abcd")


def release(version, days, **more):
    return {"tag_name": version, "published_at": (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "html_url": f"https://github.com/jdx/mise/releases/tag/{version}", "draft": False, "prerelease": False, **more}


class OverlayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / overlay.PATH
        self.file.parent.mkdir()
        self.text = ('let\n  version = "2026.12.15";\nin\n'
                     f'  hash = "{OLD_SRC}";\n  hash = "{OLD_CRATES}";\n')
        self.file.write_text(self.text)
        self.releases = [release("v2026.12.23", 1), release("v2026.12.20", 9, prerelease=True),
                         release("vfox-v2026.12.19", 9), release("v2026.12.18", 8), release("v2026.12.15", 15)]
        self.locked = "2026.11.6"
        for name, value in (("_now", lambda: NOW), ("github_releases", lambda repo, until: self.releases),
                            ("_locked_version", lambda root, package: self.locked)):
            p = mock.patch.object(overlay, name, value)
            p.start()
            self.addCleanup(p.stop)

    def row(self):
        (row,) = overlay.scan(self.root, "overlay")
        return row

    def nix(self, root, attr):
        """Nix: a wrong hash fails the build and names the real one."""
        want = {"src": SRC, "cargoDeps": CRATES}[attr]
        if want in self.file.read_text():
            return proc.Result(0)
        return proc.Result(1, "", f"error: hash mismatch\n  specified: {overlay.FAKE}\n     got:    {want}\n")

    def test_the_file_of_dotkit_parses(self):
        path = DOTKIT / overlay.PATH
        if path.exists():
            overlay._pin(path.read_text())

    def test_only_its_groups(self):
        self.assertEqual(len(list(overlay.scan(self.root, "all"))), 1)
        self.assertEqual(list(overlay.scan(self.root, "routine")), [])
        self.file.unlink()
        self.assertEqual(list(overlay.scan(self.root, "overlay")), [])

    def test_the_newest_release_after_the_cooldown(self):
        row = self.row()
        self.assertEqual((row.current, row.eligible, row.latest), ("2026.12.15", "2026.12.18", "2026.12.23"))
        self.assertIn("2026.12.23: in the 7-day cooldown", row.reason)

    def test_no_update_when_nixpkgs_has_the_version(self):
        for self.locked in ("2026.12.15", "2026.12.16"):
            with self.subTest(self.locked):
                row = self.row()
                self.assertEqual(row.eligible, row.current)
                self.assertEqual(row.reason, f"Nixpkgs has {self.locked}: remove nix/mise.nix and its overlay")

    def test_apply_writes_the_version_and_both_hashes(self):
        with mock.patch.object(overlay, "_build", self.nix):
            overlay.apply(self.root, [self.row()])
        self.assertEqual(self.file.read_text(), self.text.replace("2026.12.15", "2026.12.18")
                         .replace(OLD_SRC, SRC).replace(OLD_CRATES, CRATES))

    def test_apply_stops_without_a_hash(self):
        row = self.row()
        for result in (proc.Result(1, "", "error: cannot download"), proc.Result(0)):
            self.file.write_text(self.text)
            with self.subTest(result), mock.patch.object(overlay, "_build", lambda root, attr: result):
                with self.assertRaisesRegex(ValueError, "cannot read the hash of ci-mise.src"):
                    overlay.apply(self.root, [row])

    def test_a_file_of_another_shape_fails(self):
        self.file.write_text(self.text.replace(OLD_CRATES, "x"))
        with self.assertRaisesRegex(ValueError, "expected one version"):
            self.row()


if __name__ == "__main__":
    unittest.main()
