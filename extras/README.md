# Extras

Optional add-ons. Nix and `dotkit apply` do not install or link anything in
this folder, so each person decides what to use and keeps their own copy.

Your dotkit is a flake input in the Nix store, not a folder that you edit, so
get an extra from a fresh clone:

```sh
rm -rf /tmp/dotkit && git clone --depth 1 https://github.com/dotkit-framework/dotkit /tmp/dotkit
```

Each extra has a README with the steps to install it from that clone. The
steps are written so that you can give them to a coding agent:

> Clone dotkit to /tmp/dotkit as extras/README.md says, then install the
> extra in /tmp/dotkit/extras/<name>. Follow its README.

| Extra | What it is |
|---|---|
| [herdr-coordinator](herdr-coordinator/README.md) | A Herdr app layout with an agents sidebar that shows pi and pstack subagents as a tree under their parent |
