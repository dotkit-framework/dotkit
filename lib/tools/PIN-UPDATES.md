# Pin updates (maintainers)

`.github/workflows/pins.yml` runs `./dotkit pins --group <group> --write --json`
for three groups of pins and keeps one pull request open for each group that
has an eligible update. `routine` has the mise tools, the vendored wheels, the
Zsh plugin commits in `flake.nix`, and the actions of the template workflows.
`bootstrap` has the Nix version and tarball hash in `scripts/setup`. `overlay`
has the mise release that `nix/mise.nix` builds while Nixpkgs has an older one.
After a merge of it, each Mac builds mise from source once, for about 20
minutes, so merge it for a fix that matters and not each week. When Nixpkgs has
the version, `dotkit pins` says to remove the overlay. Each group publishes on its own, so a failed bootstrap check does not hold the routine
updates. Nothing merges by itself.

Dependabot keeps the actions of `.github/workflows/` and the branch inputs of
`flake.lock` (`.github/dependabot.yml`). `dotkit pins` reports them with the
owner `dependabot`, and the workflow does not change them.

## Check a checkout

From the dotkit checkout, run `./dotkit pins` to see the current, eligible,
and latest versions and the reason for each hold. Use `--json` for scripts.
A lookup failure exits nonzero. Available updates alone do not. To use the
`dk` shell abbreviation, set `DOTKIT_DIR` to the dotkit checkout so that the
launcher does not select the installed release. The command does not need
`DOTFILES` and does not install tools.

Use `./dotkit pins --group routine --write` (or `bootstrap`, or `overlay`)
to reproduce a proposed diff in a clean checkout. The command does not commit
or push. On a regular week you need only review the PR.

## What a run does

1. `prepare`, on macOS with a read-only `GITHUB_TOKEN`: runs `lib/tools/pin_pr.py prepare`.
   It runs `dotkit pins --write`, stages the change, checks it, and uploads the
   report, the patch, and the commit as the artifact `pins-<group>`. A lookup
   or validation failure fails the job and shows in its summary.
2. `publish`, on Linux with a GitHub App token: runs `lib/tools/pin_pr.py publish`
   from the same commit. It applies the patch in a separate worktree, checks
   it again, and then:
   - Pushes `dotkit-pins/<group>` and opens a pull request, when there is no
     open one.
   - Pushes again and edits the pull request, when the change differs from
     the branch. With the same change it only edits the description, so CI
     does not run again.
   - Closes the pull request and deletes the branch, when the group has no
     eligible update.

Closing an update PR does not exclude that release. A later run proposes it
again if it still qualifies. Turn off the schedule to pause publication.

The pull request lists the old and new pins with release links, the held
updates with their reasons, the changed files, and the checks. CI runs on it
as on any pull request, because the App and not `GITHUB_TOKEN` pushes the branch.

## Security boundaries

- Candidate code never runs with a write token. `prepare`, which downloads
  and checks the candidates, has `contents: read`. `publish` treats the
  artifact as untrusted data. It runs only the publisher of the workflow's
  commit, applies the patch with `git apply`, and commits with `--no-verify`.
- The publisher allows only the files of each source of its group, with the
  same file modes. `routine`: `config/mise.toml`, `flake.nix`, `flake.lock`,
  `lib/dotkit/_vendor/**` (not `__init__.py` or `README.md`), and
  `templates/default/.github/workflows/*.yml`. `bootstrap`: `scripts/setup`.
  `overlay`: `nix/mise.nix`.
  It rejects `.github/` of dotkit, because a workflow there would run on the
  pull request. It also rejects symlinks, submodules, and an update from a
  source outside the group. `SOURCE_FILES` in `pin_pr.py` is the list. Extend
  it when `dotkit pins` gets a new source.
- The publisher pushes only to `dotkit-pins/<group>`, with
  `--force-with-lease`. It never pushes to `main`. Before it changes a branch,
  it checks that each commit there has the App as author and the trailer
  `Dotkit-Pins-Group: <group>`. A commit by a person stops the run with an
  error. Merge or close that pull request, or delete the branch.
- `concurrency: pin-updates` runs one workflow run at a time.
- The App token is limited to this repository and to `contents: write` and
  `pull-requests: write`. It expires at the end of the job. The key is in the
  `pin-updates` environment, which only `main` can use.

## One-time setup

You need admin access to the repository or the organization.

1. Create a GitHub App owned by the organization. Turn off the webhook. Give
   it the repository permissions **Contents: Read and write** and **Pull
   requests: Read and write**. Do not give it **Workflows**: GitHub checks
   that permission only for `.github/workflows/` at the repository root, and
   the publisher never writes there. Install the App on this repository only.
2. Generate a private key for the App.
3. In the repository settings, create the environment `pin-updates`. Set its
   deployment branches to `main` only. Add the secret
   `PIN_UPDATES_APP_PRIVATE_KEY` with the key.
4. Add the repository variable `PIN_UPDATES_APP_CLIENT_ID` with the client ID
   of the App. Without it, the workflow prepares and shows the result, but
   publishes nothing.
5. If a ruleset protects `main`, do not add the App to its bypass list.
6. Run **Pin updates** from the Actions tab on `main`. Review the pull
   requests that it opens and check that CI ran on them.
7. Turn on the weekly schedule: add the repository variable
   `PIN_UPDATES_SCHEDULE` with the value `weekly`. Delete the variable to turn
   it off.

With the `publish` input turned off, a manual run only prepares the changes
and shows them in the job summaries.

## Test the publisher

```sh
cd lib && /usr/bin/python3 -B -m unittest tests.test_pin_pr
```

The tests use a local bare repository as the remote and a fake GitHub. They
cover the allowed files per group, a tampered patch, a symlink, the clean
result, a repeated run with the same change, a refresh, a commit by a person,
and failures of `gh` and `git apply`.
