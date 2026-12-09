import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dotkit import cli
from dotkit.core.env import DOTKIT
from dotkit.pins import command
from dotkit.pins.model import Pin


NODE = Pin('mise', 'node', 'config/mise.toml', '1', '2', '2', 'update', 'https://nodejs.org')


class PinsTests(unittest.TestCase):
    def test_hidden_from_normal_users(self):
        self.assertNotIn('pins', cli.COMMANDS)
        self.assertNotIn('pins', cli.usage().split())
        self.assertNotIn('pins', (DOTKIT / 'nix/completions/_dotkit').read_text())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git = lambda *args: command.git(self.root, *args)
        self.git('init', '-q')
        (self.root / 'config').mkdir()
        self.path = self.root / NODE.path
        self.path.write_text('1\n')
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.com', '-c', 'commit.gpgsign=false',
                 'commit', '-qm', 'seed')
        self.head = command.clean_head(self.root)

    def write(self, callback):
        command.write_updates(self.root, self.head, [NODE], [(callback, [NODE])])

    def test_write_only_changes_worktree(self):
        self.write(lambda root, rows: (root / NODE.path).write_text('2\n'))
        self.assertEqual(self.path.read_text(), '2\n')
        self.assertEqual(self.git('diff', '--cached'), '')

    def test_writer_failure_leaves_checkout_untouched(self):
        def writer(root, rows):
            (root / NODE.path).write_text('2\n')
            (root / 'unrelated').touch()
        with self.assertRaisesRegex(ValueError, 'Unexpected file'):
            self.write(writer)
        self.assertEqual(command.clean_head(self.root), self.head)

    def test_does_not_replace_concurrent_edit(self):
        def writer(root, rows):
            (root / NODE.path).write_text('2\n')
            self.path.write_text('mine\n')
        with self.assertRaisesRegex(ValueError, 'local changes'):
            self.write(writer)
        self.assertEqual(self.path.read_text(), 'mine\n')

    def test_no_write_when_lookup_fails(self):
        out = io.StringIO()
        with patch('dotkit.pins.releases.scan', return_value=[NODE]), \
             patch('dotkit.pins.gitpins.scan', side_effect=ValueError('offline')), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(command.main(self.root, ['--write', '--json']), 1)
        self.assertIn('offline', err.getvalue())
        self.assertEqual(json.loads(out.getvalue())[0]['eligible'], '2')
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_do_not_write_delegated_updates(self):
        delegated = Pin('flake', 'nixpkgs', 'flake.lock', 'a', 'b', 'b', '', '', 'dependabot')
        with patch('dotkit.pins.releases.scan', return_value=[]), \
             patch('dotkit.pins.gitpins.scan', return_value=[delegated]), \
             patch('dotkit.pins.gitpins.apply') as apply, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(command.main(self.root, ['--write']), 0)
        apply.assert_not_called()
