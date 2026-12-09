"""dotkit pins: plugin, flake, and action pins against local git repositories as upstreams."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dotkit.pins import gitpins

DAY = 86400
NOW = time.time()


def run(cwd, *args, when=None):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    if when is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{int(when)} +0000"
    p = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, env=env,
                       capture_output=True, text=True, check=True)
    return p.stdout.strip()


class Upstream:
    """A repository at UP/owner/repo, with branch main."""

    def __init__(self, up, repo):
        self.dir = up / repo
        self.dir.mkdir(parents=True)
        run(self.dir, "init", "--quiet", "-b", "main")

    def commit(self, days_ago, tag=None):
        n = len(list(self.dir.glob("f*")))
        (self.dir / f"f{n}").write_text(str(n))
        run(self.dir, "add", "-A")
        run(self.dir, "commit", "--quiet", "-m", f"c{n}", when=NOW - days_ago * DAY)
        if tag:
            run(self.dir, "tag", tag)
        return run(self.dir, "rev-parse", "HEAD")


def lock(inputs):
    nodes = {"root": {"inputs": {n: n for n in inputs}}}
    for name, (repo, rev, ref) in inputs.items():
        owner, r = repo.split("/")
        original = {"owner": owner, "repo": r, "type": "github"}
        original.update({"rev": rev} if ref is None else {"ref": ref})
        nodes[name] = {"locked": {"lastModified": 1, "narHash": "sha256-x", "owner": owner, "repo": r,
                                  "rev": rev, "type": "github"}, "original": original}
        if ref is None:
            nodes[name]["flake"] = False
    return {"nodes": nodes, "root": "root", "version": 7}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.up = Path(tmp.name) / "up"
        self.root = Path(tmp.name) / "root"
        self.root.mkdir()
        for patch in (mock.patch.object(gitpins, "GITHUB", f"{self.up}/"),
                      mock.patch.object(gitpins, "now", lambda: NOW)):
            patch.start()
            self.addCleanup(patch.stop)

    def flake(self, plugins, branches=None, comment=True):
        """plugins: name -> (repo, rev, describe)."""
        blocks = "".join(f"    {n} = {{\n" + (f"      # {d}. Some note.\n" if comment else "")
                         + f'      url = "github:{repo}/{rev}";\n      flake = false;\n    }};\n'
                         for n, (repo, rev, d) in plugins.items())
        (self.root / "flake.nix").write_text("{\n  inputs = {\n" + blocks + "  };\n}\n")
        inputs = {n: (repo, rev, None) for n, (repo, rev, _) in plugins.items()}
        inputs.update(branches or {})
        (self.root / "flake.lock").write_text(json.dumps(lock(inputs), indent=2) + "\n")

    def scan(self):
        return {(r.source, r.name, r.path): r for r in gitpins.scan(self.root, "all")}


class PluginTests(Case):
    def test_update_stops_at_the_cooldown_and_rewrites_the_comment(self):
        up = Upstream(self.up, "o/plug")
        pinned = up.commit(30, tag="v1.0.0")
        ripe = up.commit(10)
        fresh = up.commit(1)
        self.flake({"plug": ("o/plug", pinned, "v1.0.0")})
        row = self.scan()[("plugin", "plug", "flake.nix")]
        self.assertEqual((row.current, row.latest, row.eligible, row.owner), (pinned, fresh, ripe, "dotkit"))
        self.assertEqual(row.data["describe"], "v1.0.0-1")
        self.assertIn("cooldown", row.reason)

        def fake_nix(*args, cwd=None):
            if args[:2] == ("flake", "lock"):
                data = json.loads((cwd / "flake.lock").read_text())
                node = data["nodes"]["plug"]
                node["original"]["rev"] = node["locked"]["rev"] = ripe
                node["locked"].update(narHash="sha256-new", lastModified=5)
                (cwd / "flake.lock").write_text(json.dumps(data, indent=2) + "\n")
                return ""
            return json.dumps({"hash": "sha256-new", "locked": {"lastModified": 5}})

        with mock.patch.object(gitpins, "nix", fake_nix):
            gitpins.apply(self.root, [row])
        text = (self.root / "flake.nix").read_text()
        self.assertIn(f'url = "github:o/plug/{ripe}";', text)
        self.assertIn("# v1.0.0-1. Some note.", text)
        self.assertNotIn(pinned, text)

    def test_new_commits_inside_the_cooldown_hold_the_pin(self):
        up = Upstream(self.up, "o/plug")
        pinned = up.commit(30, tag="v1.0.0")
        up.commit(2)
        self.flake({"plug": ("o/plug", pinned, "v1.0.0")})
        row = self.scan()[("plugin", "plug", "flake.nix")]
        self.assertEqual(row.eligible, pinned)
        self.assertTrue(row.reason.startswith("held:"), row.reason)

    def test_pin_on_a_side_branch_merged_after_the_cutoff_is_held(self):
        up = Upstream(self.up, "o/plug")
        up.commit(40, tag="v1.0.0")
        run(up.dir, "checkout", "--quiet", "-b", "side")
        pinned = up.commit(30)
        run(up.dir, "checkout", "--quiet", "main")
        up.commit(20)  # past the cutoff on main, without the pinned commit
        run(up.dir, "merge", "--quiet", "--no-ff", "-m", "merge", "side", when=NOW - 2 * DAY)
        self.flake({"plug": ("o/plug", pinned, "v1.0.0-1")})
        row = self.scan()[("plugin", "plug", "flake.nix")]
        self.assertEqual(row.eligible, pinned)
        self.assertTrue(row.reason.startswith("held:"), row.reason)

    def test_rewritten_history_is_held(self):
        up = Upstream(self.up, "o/plug")
        up.commit(40, tag="v1.0.0")
        pinned = up.commit(30)
        run(up.dir, "reset", "--quiet", "--hard", "HEAD~1")
        up.commit(20)
        self.flake({"plug": ("o/plug", pinned, "v1.0.0-1")})
        row = self.scan()[("plugin", "plug", "flake.nix")]
        self.assertEqual(row.eligible, pinned)
        self.assertIn("does not contain the pinned commit", row.reason)

    def test_missing_comment_fails(self):
        up = Upstream(self.up, "o/plug")
        pinned = up.commit(30, tag="v1.0.0")
        self.flake({"plug": ("o/plug", pinned, "v1.0.0")}, comment=False)
        with self.assertRaisesRegex(ValueError, "describe"):
            self.scan()

    def test_unclassified_input_fails(self):
        self.flake({})
        data = json.loads((self.root / "flake.lock").read_text())
        data["nodes"]["root"]["inputs"]["odd"] = "odd"
        data["nodes"]["odd"] = {"locked": {"type": "tarball", "url": "https://x"}, "original": {"type": "tarball"}}
        (self.root / "flake.lock").write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "odd"):
            self.scan()


class FlakeTests(Case):
    def test_branch_input_reports_the_head_without_fetching(self):
        up = Upstream(self.up, "o/pkgs")
        old = up.commit(20)
        head = up.commit(1)
        self.flake({}, branches={"pkgs": ("o/pkgs", old, "main")})
        calls = []
        real = gitpins.git

        def spy(*args, cwd=None):
            calls.append(args[0])
            return real(*args, cwd=cwd)

        with mock.patch.object(gitpins, "git", spy):
            row = self.scan()[("flake", "pkgs", "flake.lock")]
        self.assertEqual(calls, ["ls-remote"])
        self.assertEqual((row.current, row.latest, row.eligible, row.owner), (old, head, old, "dependabot"))
        with self.assertRaisesRegex(ValueError, "not a dotkit update"):
            gitpins.apply(self.root, [row])


class ActionTests(Case):
    def setUp(self):
        super().setUp()
        self.flake({})
        self.up_repo = Upstream(self.up, "o/act")
        self.v1 = self.up_repo.commit(60, tag="v1.0.0")
        self.v11 = self.up_repo.commit(50, tag="v1.1.0")
        self.published = {"v1.0.0": 60, "v1.1.0": 20}

    def releases(self, repo):
        return [{"tag_name": t, "draft": False, "prerelease": False,
                 "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - d * DAY))}
                for t, d in self.published.items()]

    def workflows(self, root_line, template_line):
        for d, line in ((self.root / ".github/workflows", root_line),
                        (self.root / "templates/default/.github/workflows", template_line)):
            d.mkdir(parents=True, exist_ok=True)
            (d / "ci.yml").write_text(f"jobs:\n  a:\n    steps:\n      - uses: ./local\n      - uses: {line}\n")

    def scan(self):
        with mock.patch.object(gitpins, "github_releases", self.releases):
            return super().scan()

    def test_owners_and_update(self):
        self.workflows(f"o/act@{self.v1} # v1.0.0", f"o/act/sub@{self.v1} # v1.0.0")
        rows = self.scan()
        root = rows[("action", "o/act", ".github/workflows/ci.yml")]
        tpl = rows[("action", "o/act", "templates/default/.github/workflows/ci.yml")]
        self.assertEqual((root.owner, tpl.owner), ("dependabot", "dotkit"))
        self.assertEqual((tpl.current, tpl.latest, tpl.eligible), ("v1.0.0", "v1.1.0", "v1.1.0"))
        gitpins.apply(self.root, [tpl])
        text = (self.root / "templates/default/.github/workflows/ci.yml").read_text()
        self.assertIn(f"uses: o/act/sub@{self.v11} # v1.1.0\n", text)
        self.assertIn(self.v1, (self.root / ".github/workflows/ci.yml").read_text())
        with self.assertRaisesRegex(ValueError, "not a dotkit update"):
            gitpins.apply(self.root, [root])

    def test_cooldown_counts_from_the_release_not_the_old_commit(self):
        self.published["v1.1.0"] = 1
        self.workflows(f"o/act@{self.v1} # v1.0.0", f"o/act@{self.v1} # v1.0.0")
        row = self.scan()[("action", "o/act", "templates/default/.github/workflows/ci.yml")]
        self.assertEqual((row.latest, row.eligible), ("v1.1.0", "v1.0.0"))
        self.assertTrue(row.reason.startswith("held:"), row.reason)

    def test_tag_without_release_and_prerelease_are_not_candidates(self):
        self.up_repo.commit(40, tag="v2.0.0")
        self.workflows(f"o/act@{self.v1} # v1.0.0", f"o/act@{self.v1} # v1.0.0")
        row = self.scan()[("action", "o/act", "templates/default/.github/workflows/ci.yml")]
        self.assertEqual((row.latest, row.eligible), ("v1.1.0", "v1.1.0"))

    def test_comment_that_does_not_match_the_commit_fails(self):
        self.workflows(f"o/act@{self.v1} # v1.1.0", f"o/act@{self.v1} # v1.0.0")
        with self.assertRaisesRegex(ValueError, "not the commit of tag v1.1.0"):
            self.scan()

    def test_unpinned_action_fails(self):
        self.workflows("o/act@v1", f"o/act@{self.v1} # v1.0.0")
        with self.assertRaisesRegex(ValueError, "full commit"):
            self.scan()

    def test_unparsed_uses_line_fails(self):
        self.workflows("o", f"o/act@{self.v1} # v1.0.0")
        with self.assertRaisesRegex(ValueError, "does not parse"):
            self.scan()


class LockCheckTests(unittest.TestCase):
    OLD = lock({"a": ("o/a", "1" * 40, None), "b": ("o/b", "2" * 40, None)})

    def new(self, **changes):
        new = json.loads(json.dumps(self.OLD))
        node = new["nodes"]["a"]
        node["original"]["rev"] = node["locked"]["rev"] = "3" * 40
        node["locked"].update(narHash="sha256-good", lastModified=9)
        for name, rev in changes.items():
            new["nodes"][name]["locked"]["rev"] = rev
        return new

    def test_expected_change_passes(self):
        gitpins.check_lock(self.OLD, self.new(), {"a": ("3" * 40, "sha256-good", 9)})

    def test_hash_mismatch_fails(self):
        with self.assertRaisesRegex(ValueError, "node a"):
            gitpins.check_lock(self.OLD, self.new(), {"a": ("3" * 40, "sha256-other", 9)})

    def test_unrelated_lock_change_fails(self):
        with self.assertRaisesRegex(ValueError, "unexpected change in b"):
            gitpins.check_lock(self.OLD, self.new(b="4" * 40), {"a": ("3" * 40, "sha256-good", 9)})


class GroupTests(unittest.TestCase):
    def test_bootstrap_has_no_git_pins(self):
        self.assertEqual(list(gitpins.scan(Path("/nonexistent"), "bootstrap")), [])


if __name__ == "__main__":
    unittest.main()
