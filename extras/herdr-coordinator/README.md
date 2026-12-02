# Herdr coordinator layout

A layout for the Herdr app (`herdr-app`) built for running coding agents
with subagents. It is a fork of the coordinator layout in
[petekp/coordinator](https://github.com/petekp/coordinator) (MIT, see
`LICENSE`), with changes for pi and pstack.

![The layout](layouts/coordinator.png)

The window has the same structure as Herdr's default `main` layout: the
sidebar, the tab bar, panes, the Files and Changes panel, and the status bar.
The differences are in the sidebar lists and the pane header.

## What it gives you

Agents list (`coordinator-agents`):

- Agents are grouped by space. Tabs without an agent show only under a pinned
  agent of the same space.
- Subagents show as a tree under the agent that started them. Click an
  agent's icon to fold its subagents; Option-click folds them for every
  agent. A parent shows as working while a subagent works.
- A pstack subagent shows its task description, not its ID (`a1b2...`).
- Clicking a subagent opens it as a split pane to the right of the current
  pane, not as a peek over the tab.
- Pin agents and drag them into your own order. When the shown tab has a
  pinned agent, the tab bar is hidden.
- Each agent keeps a color from the theme, also after a restart.
- **Cmd-K** opens the list as a popup to jump to an agent.
- The **+** in the list header starts an agent: select a space, then a
  program.

Spaces list (`coordinator-spaces`):

- The section folds to its header, to give the agents list more room.
- A branch and ahead/behind count show only when they are unusual.
- Git changes made outside Herdr show while the window is in front.

Top bar (`coordinator-topbar`): search and the sidebar toggle, without
Herdr's logo. The upstream daily update check is off, because an upstream
update would replace the changes of this fork.

Pane header (`coordinator-pane`): the close button, **Cmd-Shift-W**, and
**Cmd-S X** park a subagent's pane. The pane goes away and the subagent
continues to run under its parent; click its row to show it again. Other
panes close as usual.

Two features read labels that only petekp's Claude Code plugins set (the
inbox counts and the "waiting" state). Without those plugins, they show
nothing.

## Requirements

- The Herdr app, tested with herdr-app 0.1.18 and hc 0.1.22.
- For the subagent tree with pi: pstack with its agent host set to hc (see
  [pstack subagents](#pstack-subagents)). Without it, pstack subagents run
  as hidden processes and are not in the list.

## Install

These steps are for you or a coding agent. Herdr's own guide,
`~/.config/herdr-app/AGENTS.md`, explains layouts, mods, and keys.

1. Make sure that these names are not in use. Do not overwrite them if they
   are:
   - `~/.config/herdr-app/layouts/coordinator.json`
   - `~/.config/herdr-app/mods/coordinator-agents`
   - `~/.config/herdr-app/mods/coordinator-spaces`
   - `~/.config/herdr-app/mods/coordinator-topbar`
   - `~/.config/herdr-app/mods/coordinator-pane`

   If they exist, you have an earlier install. See [Update](#update).
2. Clone dotkit, then copy the files. Copy them, do not link them: Herdr
   writes into its own folder, and the layout is yours to change after the
   copy.

   ```sh
   rm -rf /tmp/dotkit && git clone --depth 1 https://github.com/dotkit-framework/dotkit /tmp/dotkit
   cp /tmp/dotkit/extras/herdr-coordinator/layouts/coordinator.{json,png} ~/.config/herdr-app/layouts/
   cp -R /tmp/dotkit/extras/herdr-coordinator/mods/coordinator-* ~/.config/herdr-app/mods/
   ```

3. Add the `layout:coordinator` section of `keys.json` in this folder to
   `~/.config/herdr-app/keys.json`. Keep the other sections of that file. If
   your `keys.json` is a link into your dotfiles repository, edit the file
   in the repository. Without this step, Cmd-K does not open the jumper, and
   Cmd-Shift-W stops a subagent instead of parking it.
4. Check each mod. Each command must print `check passed`:

   ```sh
   for m in coordinator-agents coordinator-spaces coordinator-topbar coordinator-pane; do
     herdr-app check ~/.config/herdr-app/mods/$m
   done
   ```

5. Switch to the layout, then make sure that `errors` is empty:

   ```sh
   herdr-app do layout.switch '{"name":"coordinator"}'
   herdr-app status
   ```

To go back to the default layout, run `herdr-app do layout.switch
'{"name":"main"}'` or press Ctrl-Shift-L to cycle the layouts.

## pstack subagents

pstack starts subagents as hidden processes by default. To start them as
herdr-core terminals, which the agents list can show, add this line to
`~/.pi/agent/pstack-models.md` (`/setup-pstack` writes that file; create it
if it does not exist):

```text
pi agent host: hc
```

This applies only to a pi that runs in a Herdr terminal. Elsewhere, pstack
starts subagents as before. To test it, ask pi to start a background
subagent that runs `sleep 60`. It shows under that pi in the agents list.

A subagent's terminal is the pi TUI. Do not press Escape in it unless you
want to stop its current turn: pi cancels the turn on Escape.

When a subagent ends, pstack removes its terminal, so the tree shows only
running subagents.

## Update

The layout and mods in `~/.config/herdr-app` are your copies. To get a newer
version from dotkit, clone it again as in step 2 of Install, then compare
your copy with the clone, for example with
`diff -r /tmp/dotkit/extras/herdr-coordinator/mods/coordinator-agents
~/.config/herdr-app/mods/coordinator-agents`. Keep your own changes, then
copy the changed files and do steps 4 and 5 again.

Do not copy `gpui-kit.d.ts` or `jsconfig.json` into this folder. Herdr
writes them into each mod folder at start.

## Uninstall

Switch to another layout, then remove the layout and the four mod folders
from `~/.config/herdr-app` and the `layout:coordinator` section from
`keys.json`.
