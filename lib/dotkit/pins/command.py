from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import fields
from pathlib import Path

from ..cli import Parser
from ..core import proc


def git(root, *args, input=proc.DEVNULL):
    result = proc.run(['git', *args], cwd=root, stdin=input, stdout=proc.CAPTURE, stderr=proc.CAPTURE)
    if not result.ok:
        raise ValueError(f"git {args[0]}: {result.err.strip()}")
    return result.out


def clean_head(root):
    if Path(git(root, 'rev-parse', '--show-toplevel').strip()).resolve() != root.resolve():
        raise ValueError('Run the writer from a dotkit source checkout.')
    if git(root, 'status', '--porcelain', '--untracked-files=all'):
        raise ValueError('The dotkit checkout has local changes. Use a clean checkout for --write.')
    return git(root, 'rev-parse', 'HEAD').strip()


def allowed(path, sources):
    if path == 'config/mise.toml':
        return 'mise' in sources
    if path in ('flake.nix', 'flake.lock'):
        return 'plugin' in sources
    if path == 'scripts/setup':
        return 'bootstrap' in sources
    if path.startswith('lib/dotkit/_vendor/'):
        return 'vendor' in sources and path not in ('lib/dotkit/_vendor/__init__.py', 'lib/dotkit/_vendor/README.md')
    if path == 'nix/mise.nix':
        return 'overlay' in sources
    p = Path(path)
    return ('action' in sources and p.parent == Path('templates/default/.github/workflows')
            and p.suffix in ('.yml', '.yaml'))


def write_updates(root, head, updates, writers):
    if not updates:
        return
    with tempfile.TemporaryDirectory(prefix='dotkit-pins-') as tmp:
        stage = Path(tmp) / 'checkout'
        git(root, 'clone', '--quiet', '--no-hardlinks', '--no-checkout', str(root), str(stage))
        git(stage, 'checkout', '--quiet', '--detach', head)
        for writer, rows in writers:
            if rows:
                writer(stage, rows)
        git(stage, 'add', '-A')
        paths = git(stage, 'diff', '--cached', '--name-only', '--no-renames', '-z').split('\0')[:-1]
        if not paths:
            raise ValueError('Updates are available, but the writer produced no changes.')
        sources = {r.source for r in updates}
        for path in paths:
            if not allowed(path, sources) or (stage / path).is_symlink():
                raise ValueError(f'Unexpected file in pin update: {path}')
        missing = {r.path for r in updates}.difference(paths)
        if missing:
            raise ValueError(f'No change to the pin in {min(missing)}.')
        patch = git(stage, 'diff', '--cached', '--binary', '--full-index', '--no-renames', '--no-ext-diff')
        if clean_head(root) != head:
            raise ValueError('The dotkit checkout changed during the update. Run the command again.')
        git(root, 'apply', '--whitespace=nowarn', '-', input=patch)


def main(root, argv):
    parser = Parser(prog='dotkit pins', description='Check tool pins in the dotkit source checkout.')
    parser.add_argument('--group', choices=('all', 'routine', 'bootstrap', 'overlay'), default='all', help='Select the pins to check.')
    parser.add_argument('--write', action='store_true', help='Write eligible dotkit-owned updates in a clean checkout.')
    parser.add_argument('--json', action='store_true', help='Print the report as JSON.')
    args = parser.parse(argv)
    from . import gitpins, overlay, releases

    head = clean_head(root) if args.write else None
    rows, writers, errors = [], [], []
    for module in (releases, gitpins, overlay):
        found = []
        try:
            for row in module.scan(root, args.group):
                found.append(row)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            errors.append(f'{module.__name__.split(".")[-1]}: {exc}')
        rows.extend(found)
        writers.append((module.apply, [r for r in found if r.owner == 'dotkit' and r.eligible != r.current]))
    if not errors and args.write:
        write_updates(root, head, [r for _, batch in writers for r in batch], writers)
    rows.sort(key=lambda r: (r.source, r.name, r.path))
    if args.json:
        report = [{f.name: getattr(r, f.name) for f in fields(r) if f.name != 'data'} for r in rows]
        print(json.dumps(report, indent=2))
    else:
        for r in rows:
            print(f'{r.name}: {r.current} -> {r.eligible} (latest {r.latest}; {r.owner})\n  {r.path}: {r.reason}')
    for message in errors:
        print(f'dotkit pins: {message}', file=sys.stderr)
    return int(bool(errors))
