# The Python tests of lib/ (the dotkit command and the migration wizard) for
# `nix flake check`, with the Python of Nixpkgs: newer than the macOS Python
# 3.9 that dotkit runs with. The scenarios of the command and the tests that
# need nix skip here; the python job of CI runs them with the Python of
# Nixpkgs, and all tests with the macOS Python.
{
  lib,
  runCommand,
  python3,
  git,
  zsh,
}:

runCommand "dotkit-migrate-tests"
  {
    nativeBuildInputs = [
      python3
      git
      zsh
    ];
    src = lib.fileset.toSource {
      root = ../.;
      fileset = lib.fileset.unions [
        ./dotkit
        ./run.py
        ./tests
        ./tools/pin_pr.py
        ../nix
        ../config
        ../templates/default
      ];
    };
  }
  ''
    cp -r $src work
    chmod -R u+w work
    cd work/lib
    export HOME=$TMPDIR/home
    mkdir -p $HOME
    python3 -m unittest discover -s tests -t . -v
    touch $out
  ''
