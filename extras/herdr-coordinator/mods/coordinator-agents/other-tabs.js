import { div, svg } from "gpui-kit";
import { h_flex } from "gpui-base";
import { agents, panes, spaces, focused, run } from "herdr";
import { icon } from "./icon.js";
import { leadPanes, title } from "./tab-names.js";

// Tabs with no agent, in space order: they have no row in the agents list.
// Two in one space that would read the same get their position added.
// A settled tab (put away on this screen) is left out unless it is the shown one.
export function otherTabs() {
  const shownTab = focused()?.tab;
  const agentTabs = new Set(agents().map((a) => a.tab));
  const leads = leadPanes(panes());
  const found = spaces().flatMap((space) => space.tabs
    .filter((tab) => !agentTabs.has(tab.id) && (!tab.settled || tab.id === shownTab))
    .map((tab) => {
      const lead = leads.get(tab.id);
      const named = title(tab, lead);
      const folder = lead?.cwd?.replace(/\/+$/, "").split("/").pop();
      const name = /^\d+$/.test(named) ? [lead?.program?.name, folder].filter(Boolean).join(" · ") || named : named;
      return { tab, space, lead, name };
    }));
  const readings = Map.groupBy(found, (o) => `${o.space.id}\u0000${o.name}`);
  return found.map((o) => (readings.get(`${o.space.id}\u0000${o.name}`).length > 1 ? { ...o, name: `${o.name} #${o.tab.index}` } : o));
}

// The tabs of a pinned agent's space, by its first pinned agent. Tabs of other spaces are not shown.
export function tabsByPinnedAgent(tabs, pinned) {
  const owner = new Map();
  for (const a of pinned) if (!owner.has(a.space)) owner.set(a.space, a.address);
  return Map.groupBy(tabs.filter((o) => owner.has(o.space.id)), (o) => owner.get(o.space.id));
}

// The tree lines in front of a nested row.
export const treeLines = (t, lines) => lines.map((l) => div().self_start().mt(-4).w(9).h(17).mr(4).flex_none()
  .when(Boolean(l), (el) => el.border_l(1.5).border_color(t.input))
  .when(l === "└" || l === "├", (el) => el.border_b(1.5).rounded_bl(6)));

// Sub-agent lines for a tree that goes on with a sibling after its last sub-agent.
export function continued(subs) {
  const last = subs.findLastIndex((s) => s.lines.length === 1);
  const open = (l) => (l === "└" ? "├" : l === "" ? "│" : l);
  return subs.map((s, i) => (i < last ? s : { ...s, lines: [open(s.lines[0]), ...s.lines.slice(1)] }));
}

const nestedRow = (id, lines) => h_flex().id(id).pl(39).pr(8).h(26).flex_none().rounded(8).items_center().text_size(13.5)
  .cursor_pointer().children(lines);

// A tab with no agent, hung under a pinned agent like a sub-agent: its program's icon (a terminal for a shell) and its name, dimmer than an agent.
function tabRow(t, o, lines) {
  const { tab, lead, name } = o;
  const on = tab.id === focused()?.tab;
  const pic = (lead?.program?.shell ? null : icon(lead?.program, 14, t.muted, true)) ?? svg("mods/workspace-chrome/terminal.svg").size(14).flex_none().text_color(t.dim);
  return nestedRow(`tab-${tab.id}`, treeLines(t, lines)).child(div().mr(8).child(pic))
    .when(on, (el) => el.bg(t.selected))
    .hover((s) => s.bg(t.hover))
    .on_click(() => (lead ? run("pane.focus", { pane: lead.pane }) : run("tab.select", { id: tab.id })))
    .child(div().flex_1().min_w(0).truncate().text_color(on ? t.foreground : t.muted).child(name));
}

// Under a pinned agent: a folded "n tabs" row that opens to that space's tabs.
export function tabsSection(t, tabs, open, toggle) {
  const toggleRow = nestedRow(`tabs-${tabs[0].space.id}`, treeLines(t, ["└"]))
    .hover((s) => s.bg(t.hover))
    .on_click(toggle)
    .child(div().mr(8).child(svg(`mods/workspace-chrome/chevron-${open ? "down" : "right"}.svg`).size(14).flex_none().text_color(t.muted)))
    .child(div().text_color(t.muted).child(tabs.length === 1 ? "1 tab" : `${tabs.length} tabs`));
  return [toggleRow, ...(open ? tabs.map((o, i) => tabRow(t, o, ["", i === tabs.length - 1 ? "└" : "├"])) : [])];
}
