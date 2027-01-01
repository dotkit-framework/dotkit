"""The plan of dotkit tidy: the default verbs, the text, and the check of an edited plan (TIDY.md, sections 4, 5,
and 8.1).

Pure: it reads the facts of the scan and the lists, and runs nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from ..context import expand, shell_path, tilde
from ..declared import Declared
from ..migrators import and_list
from .apps import App, TidyFacts
from .clis import PACKAGES, Tool
from .pkgs import Receipt, part_name

VERBS = ("add", "remove", "keep")
# The one-letter form of each verb, as in git rebase -i.
LETTERS = {verb[0]: verb for verb in VERBS}
# The verbs of older versions of tidy, and the verb that replaces each.
OLD_VERBS = {"adopt": "add", "replace": "add", "uninstall": "remove", "trash": "remove"}
# How a line does its verb, in the order of the plan. add: only the list changes, brew install --cask --adopt, or
# brew install --cask --force. remove: the package manager, pkgutil, brew uninstall --cask, or the Trash.
HOWS = ("adopt", "force", "list", "uninstall", "pkg", "brew", "trash", "")
# The ways that quit a running app first.
QUITS = ("force", "brew", "trash")
# The prefixes of a thing: cask:<token>, mas:<id>, and the kinds of tools.
THINGS = ("cask", "mas") + PACKAGES + ("go", "pkg")
PATH_WIDTH = 40

HEADER = """\
# dotkit tidy: {count}. Change a verb, save, and close the editor.
# An empty file stops tidy, and nothing changes. A line that you delete is keep.
#
# a, add     add the app to the lists. When no cask has it yet, brew installs the cask: in place
#            (--adopt) when the versions are the same or the cask auto-updates, else over the app (--force).
# r, remove  remove it: with its package manager (brew, npm, pipx, uv, cargo, pkgutil), else to the Trash.
# k, keep    change nothing.
#
# The comment of a line says what its verb does there. Before tidy changes the Mac, it shows the commands and
# asks. App data in ~/Library stays. add takes a cask, and you can change it: add cask:<token> <path>.
"""
TOOLS = ("# Command-line tools: old copies of tools that dotkit has, and files that no package manager knows. "
         "dotkit migrate\n# adds the tools that the lists do not have. remove uninstalls a package with its package "
         "manager, and\n# moves a file or a directory to the Trash.")
PKGS = ("# Installer packages (.pkg): remove pkg:<id> moves their files to the Trash and makes macOS forget the\n"
        "# package. It asks for your password. The App Store and Homebrew casks have their own packages.")
CHECK_REFERENCES = ("Before remove, check that nothing points into it: LaunchAgents, IDE interpreter settings, "
                    "git hooks")


@dataclass
class Line:
    verb: str
    path: str  # absolute
    thing: str = ""  # cask:<token>, mas:<id>, or a tool: npm:<package>
    note: str = ""  # the comment
    number: int = 0  # the line number in the edited plan; 0 for a default line

    @property
    def token(self) -> str:
        return self.thing[len("cask:"):] if self.thing.startswith("cask:") else ""

    @property
    def mas_id(self) -> int:
        rest = self.thing[len("mas:"):] if self.thing.startswith("mas:") else ""
        return int(rest) if rest.isdigit() else 0


def numbers(version: str) -> List[int]:
    """The numbers of a version, without zeros at the end: "7.2.2 (88465)" -> [7, 2, 2, 88465]."""
    out = [int(x) for x in re.findall(r"\d+", version)]
    while out and out[-1] == 0:
        out.pop()
    return out


def compare(app: str, cask: str) -> Optional[int]:
    """-1, 0, or 1 when the version of the app is older, the same, or newer than the cask's; None: unknown.

    The cask version is the part before the first comma ("2.2.1,430"). Homebrew's own check at
    `brew install --adopt` compares the Info.plist of the download, which the scan cannot see.
    """
    a, c = numbers(app), numbers(cask.split(",")[0])
    if not a or not c:
        return None
    return (a > c) - (a < c)


def source_text(app: App) -> str:
    if app.source == "pkg":
        return f"from the package {app.pkg_id}"
    return {"hand": "by hand", "mas": "from the App Store"}.get(app.source, app.source)


def install_how(app: App, token: str, t: TidyFacts) -> str:
    """How add cask:<token> installs the cask for an app that no cask has: adopt or force (TIDY.md, section 6).

    adopt also when dotkit cannot compare the versions: brew then stops when they differ, and nothing changes.
    """
    info = t.casks.get(token)
    if info is not None and info.pkg:
        return "force"
    if info is None or info.auto_updates:
        return "adopt"
    return "force" if compare(app.version, info.version) in (-1, 1) else "adopt"


def over(app: App, token: str, t: TidyFacts) -> str:
    """The versions of brew install --force: "3.7.21 of the cask over 3.6.14". A downgrade says so first."""
    info = t.casks.get(token)
    cv = info.version.split(",")[0] if info and info.version else "no version"
    text = f"{cv} of the cask over {app.version or 'no version'}"
    order = compare(app.version, info.version) if info else None
    if order == 1:
        return "DOWNGRADE: " + text
    return text + (": dotkit cannot compare them" if order is None else "")


def _cask_note(app: App, t: TidyFacts) -> Tuple[str, str]:
    """The default verb and comment of an app with a matching cask that you can change."""
    token = app.match
    info = t.casks.get(token)
    if info is None:
        return "keep", f"cask {token}: `brew info` has no data for it"
    if info.pkg:
        if compare(app.version, info.version) == 1:
            return "keep", (f"{app.version}, the cask {token} has {info.version.split(',')[0]}, so add would install "
                            "an older version over it")
        return "add", (f"brew runs the installer of the cask {token}, which can ask for your password: "
                       f"{over(app, token, t)}")
    if info.auto_updates:
        return "add", "the cask auto-updates, so brew adopts the app in place"
    v, cv = app.version or "no version", info.version.split(",")[0]
    order = compare(app.version, info.version)
    if order == 0:
        return "add", f"{v}, the same as the cask, so brew adopts the app in place"
    if order is not None and order < 0:
        return "add", f"add installs {over(app, token, t)}"
    if order is not None:
        return "keep", f"{v}, the cask {token} has {cv}, so add would install an older version over it"
    return "keep", (f"{v}: dotkit cannot compare it with {cv} of the cask {token}; add tries brew's adopt, which "
                     "stops when they differ")


def default_line(app: App, t: TidyFacts, declared: Declared) -> Optional[Line]:
    """The line of an app with its default verb (TIDY.md, section 4.2); None when the lists have the app."""
    p = app.path
    if app.source == "cask":
        if declared.brew(app.cask, "cask"):
            return None
        return Line("add", p, f"cask:{app.cask}", "from a cask, not in nix/casks.txt; add changes only the list")
    if app.source == "mas":
        if app.mas_id and declared.mas_id(app.mas_id):
            return None
        if not app.mas_id:
            return Line("keep", p, note="from the App Store; Spotlight has no App Store ID for it")
        if not t.mas:
            return Line("keep", p, note="from the App Store; run `dotkit add brew:mas`, then dotkit tidy again")
        cask = (f"; cask {app.match} has it too, but the App Store data and license do not carry over"
                if app.match else "")
        return Line("add", p, f"mas:{app.mas_id}", f"from the App Store, not in nix/mas.txt; add changes only the "
                                                  f"list{cask}")
    if app.source in ("setapp", "toolbox", "system"):
        return Line("keep", p, note={"setapp": "from Setapp, which manages it",
                                     "toolbox": "from JetBrains Toolbox, which manages it",
                                     "system": "from Apple"}[app.source])
    src = source_text(app)
    if app.system_parts:
        src += f", with system parts ({part_name(app.system_parts[0])}) that only the vendor's uninstaller removes"
    if not app.writable:
        alt = f"; or: add cask:{app.match}" if app.match else ""
        return Line("keep", p, note=f"{src}; owned by {app.owner or 'another user'}, so tidy does not change it{alt}")
    if app.editions:
        return Line("keep", p, note=f"{src}; {', '.join(app.editions)} has another bundle ID than "
                                    f"{app.bundle_id}, so the app data does not follow")
    if app.candidates:
        return Line("keep", p, note=f"{src}; several casks match: {', '.join(app.candidates)}")
    if not app.match:
        return Line("keep", p, note=f"{src}; no cask")
    verb, note = _cask_note(app, t)
    if not app.confirmed and app.bundle_id and app.cask_ids:
        # The cask copy may have another bundle ID, and then it does not find the app data. adopt keeps the app.
        note += (f"; the cask names {', '.join(app.cask_ids[:2])}, not {app.bundle_id}, so check that the app "
                 "data follows")
        if verb == "add" and install_how(app, app.match, t) == "force":
            verb, note = "keep", f"{note}; or: add cask:{app.match}"
    if verb == "add" and install_how(app, app.match, t) == "force" and app.running:
        note += "; it runs, and tidy quits it first"
    return Line(verb, p, f"cask:{app.match}" if verb != "keep" else "", f"{src}; {note}")


def provided(tool: Tool, declared: Declared) -> str:
    """What dotkit has instead of this copy of a tool, such as "jq (from Nix)"; "" for nothing."""
    if tool.kind == "brew":
        src = declared.brew(tool.name, "formula") or ""
        # The lists or the base have the formula itself: this is not a copy.
        if src.endswith(("(from Homebrew)", "(dotkit formula)")):
            return ""
        return src.replace("(dotkit, from ", "(from ")  # after "dotkit has"
    if tool.kind in ("npm", "pipx", "uv", "cargo"):
        key = ("pipx" if tool.kind == "uv" else tool.kind) + ":" + tool.name
        if declared.mise_key(key):
            return f"{key} (from mise)"
    for name in dict.fromkeys([tool.name] + tool.commands):
        src = declared.tool_source(name)
        if src:
            return src
    return ""


def default_tool_line(tool: Tool, t: TidyFacts, declared: Declared) -> Optional[Line]:
    """The line of a command-line tool with its default verb (TIDY.md, section 8.1); None when it is not a line."""
    p = tool.path
    if tool.kind == "manager":
        return Line("keep", p, note=f"{tool.name}, a {tool.where}; dotkit does not load it. {CHECK_REFERENCES}")
    src = provided(tool, declared)
    if tool.kind in PACKAGES:
        if not src:
            return None
        where = f"{tool.where}; " if tool.kind == "npm" else ""
        if not tool.uninstall:
            what = {"npm": "npm next to it", "uv": "uv"}.get(tool.kind, tool.kind)
            return Line("keep", p, note=f"{where}dotkit has {src}; no {what} to uninstall it")
        return Line("remove", p, tool.thing, f"{where}dotkit has {src}")
    owner = f"; owned by {tool.owner or 'another user'}" if not tool.writable else ""
    if tool.kind == "go":
        if not src:
            return None
        return Line("remove" if tool.writable else "keep", p, note=f"from go install; dotkit has {src}{owner}")
    what = f"a link to {tilde(tool.target, t.home)}" if tool.target else "a file from an installer"
    if src and tool.writable:
        return Line("remove", p, note=f"{what}; dotkit has {src}")
    return Line("keep", p, note=what + (f"; dotkit has {src}" if src else "") + owner)


def default_pkg_line(r: Receipt, t: TidyFacts) -> Optional[Line]:
    """The line of an installer package with its default verb (TIDY.md, section 8.2); None for a package of the
    App Store or of an installed cask."""
    if r.mas or r.cask:
        return None
    thing, p = f"pkg:{r.id}", r.path
    version = f"version {r.version}; " if r.version else ""
    stays = []
    if r.shared:
        stays.append(f"{len(r.shared)} that another package has too")
    if r.protected:
        stays.append(f"{len(r.protected)} in a system directory")
    rest = f"; {' and '.join(stays)} stay" if stays else ""
    if r.system_parts:
        return Line("keep", p, thing, f"{version}system parts ({part_name(r.system_parts[0])}) that only the "
                                      "vendor's uninstaller removes")
    if not r.present and not stays:
        return Line("remove", p, thing, f"{version}no files of it are left, so remove only forgets the package")
    if not r.present:
        return Line("keep", p, thing, f"{version}remove only forgets the package{rest}")
    n = len(r.present)
    return Line("keep", p, thing, f"{version}remove moves {n} item{'s' if n != 1 else ''} to the Trash{rest}")


def scan_thing(path: str, t: TidyFacts) -> str:
    """The thing of an app for add when the line has none: its cask, its App Store ID, or the cask of the scan."""
    app = next((a for a in t.apps if a.path == path), None)
    if app is None:
        return ""
    if app.source == "cask":
        return f"cask:{app.cask}"
    if app.source == "mas":
        return f"mas:{app.mas_id}" if app.mas_id else ""
    return f"cask:{app.match}" if app.match else ""


def how(x: Line, t: TidyFacts) -> str:
    """How tidy does the verb of a line that the check accepts: one of HOWS ("" for keep)."""
    if x.verb == "keep":
        return ""
    if x.thing.startswith("pkg:"):
        return "pkg"
    tool = next((y for y in t.tools if y.path == x.path), None)
    if tool is not None:
        return "uninstall" if tool.kind in PACKAGES else "trash"
    app = next((a for a in t.apps if a.path == x.path), None)
    if app is None:
        return ""
    if x.verb == "remove":
        return "brew" if app.source == "cask" else "trash"
    if x.mas_id or app.source == "cask" and x.token == app.cask:
        return "list"
    return install_how(app, x.token, t)


def _order(x: Line, t: TidyFacts) -> Tuple[int, int, str]:
    return VERBS.index(x.verb), HOWS.index(how(x, t)), x.path.rsplit("/", 1)[-1].lower()


def defaults(t: TidyFacts, declared: Declared) -> Tuple[List[Line], int]:
    """The lines with their default verbs: the apps, the tools, then the packages, each in the order of VERBS and
    HOWS. Also the number of apps that the lists have."""
    lines, listed = [], 0
    for app in t.apps:
        line = default_line(app, t, declared)
        if line is None:
            listed += 1
        else:
            lines.append(line)
    tools = [x for x in (default_tool_line(tool, t, declared) for tool in t.tools) if x is not None]
    receipts = [x for x in (default_pkg_line(r, t) for r in t.receipts) if x is not None]
    return [x for part in (lines, tools, receipts) for x in sorted(part, key=lambda x: _order(x, t))], listed


def render(lines: List[Line], t: TidyFacts, listed: int) -> str:
    """The plan text for the editor."""
    tools = {x.path for x in t.tools}
    n_pkgs = sum(1 for x in lines if x.thing.startswith("pkg:"))
    n_tools = sum(1 for x in lines if x.path in tools and not x.thing.startswith("pkg:"))
    parts = [(len(lines) - n_tools - n_pkgs, "app", "apps"), (n_tools, "command-line tool", "command-line tools"),
             (n_pkgs, "installer package", "installer packages")]
    count = and_list([f"{n} {one if n == 1 else many}" for n, one, many in parts if n]) or "nothing"
    out = HEADER.format(count=count).splitlines()
    if listed:
        out.append(f"# Not shown: {listed} app{'s' if listed != 1 else ''} that the lists have already.")
    for p in t.skipped:
        out.append(f"# Not shown: {p}, because its path has ` #` or a line break.")
    out.append("")
    width = max([len(x.thing) for x in lines] + [0])
    verb_width = max(len(x.verb) for x in lines)
    # The comments line up after the paths, up to a path of PATH_WIDTH characters.
    path_width = min(max(len(tilde(x.path, t.home)) for x in lines), PATH_WIDTH)
    first_tool = next((x for x in lines if x.path in tools and not x.thing.startswith("pkg:")), None)
    first_pkg = next((x for x in lines if x.thing.startswith("pkg:")), None)
    for x in lines:
        if x is first_tool:
            out += ["", *TOOLS.splitlines()]
        if x is first_pkg:
            out += ["", *PKGS.splitlines()]
        head = f"{x.verb:<{max(verb_width + 1, 8)}} " + (f"{x.thing:<{width}}  " if width else "")
        path = tilde(x.path, t.home)
        out.append(f"{head}{path:<{path_width}}  # {x.note}" if x.note else f"{head}{path}")
    return "\n".join(out) + "\n"


def parse(text: str, t: TidyFacts) -> Tuple[List[Line], List[str]]:
    """The lines of an edited plan, and the errors of their form: "line 3: ..."."""
    lines, errors = [], []
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        s = s.split(" #", 1)[0].strip()
        word, _, rest = s.partition(" ")
        rest = rest.strip()
        verb = LETTERS.get(word.lower(), word.lower())
        if verb in OLD_VERBS:
            new = OLD_VERBS[verb]
            errors.append(f"line {n}: `{word}` is an old verb. Use {new} or {new[0]}: tidy selects how from the scan.")
            continue
        if verb not in VERBS:
            errors.append(f"line {n}: `{word}` is not a verb. Use add, remove, or keep, or their first letters.")
            continue
        thing = ""
        if re.match(r"(?:" + "|".join(THINGS) + r"):\S", rest):
            thing, _, rest = rest.partition(" ")
            rest = rest.strip()
        if not rest:
            errors.append(f"line {n}: the line has no path.")
            continue
        path = expand(rest, t.home)
        lines.append(Line(verb, path, thing or (scan_thing(path, t) if verb == "add" else ""), number=n))
    return lines, errors


ERROR = "# ERROR: "
_AT_LINE = re.compile(r"line (\d+): (.*)", re.S)


def mark(text: str, errors: List[str]) -> str:
    """The edited plan for the next round of the editor, with each error in a comment above its line."""
    at: Dict[int, List[str]] = {}
    for e in errors:
        m = _AT_LINE.match(e)
        if m:
            at.setdefault(int(m[1]), []).append(ERROR + " ".join(m[2].split()))
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        out += at.get(n, []) + [raw]
    return "\n".join(out) + "\n"


def unmark(text: str) -> str:
    """The plan without the comments of mark, so that the next round has only its own errors."""
    return "".join(s for s in text.splitlines(keepends=True) if not s.startswith(ERROR))


def owned(where: str, name: str, owner: str) -> str:
    return f"{where}: {name} is owned by {owner or 'another user'}, so tidy cannot move it to the Trash."


def check_tool(x: Line, tool: Tool, t: TidyFacts) -> List[str]:
    """The errors of a line of a command-line tool (TIDY.md, section 8.1)."""
    where, name = f"line {x.number}", tilde(x.path, t.home)
    if x.verb == "add":
        return [f"{where}: add is for apps. Use remove or keep."]
    if x.verb == "remove":
        if x.thing and x.thing != tool.thing:
            what = tool.thing or ("a file" if tool.kind == "file" else f"a {tool.where}")
            return [f"{where}: {name} is {what}, not {x.thing}. Leave out the thing: remove <path>."]
        if tool.kind in PACKAGES and not tool.uninstall:
            return [f"{where}: the scan found no command that uninstalls {tool.thing}."]
        if tool.kind not in PACKAGES and not tool.writable:
            return [owned(where, name, tool.owner)]
    return []


def check_pkg(x: Line, r: Optional[Receipt], t: TidyFacts) -> List[str]:
    """The errors of a line of an installer package (TIDY.md, section 8.2)."""
    where, pkg_id = f"line {x.number}", x.thing[len("pkg:"):]
    if r is None:
        return [f"{where}: there is no package {pkg_id}."]
    if r.mas:
        return [f"{where}: {pkg_id} is a package of the App Store. The App Store app has its own line."]
    if r.cask:
        return [f"{where}: the cask {r.cask} has the package {pkg_id}. `dotkit remove cask:{r.cask}` uninstalls it."]
    if x.path != r.path:
        return [f"{where}: the path of {x.thing} is {tilde(r.path, t.home)}."]
    if x.verb == "add":
        return [f"{where}: add is not for packages. Use remove or keep."]
    if x.verb == "remove" and r.system_parts:
        return [f"{where}: {pkg_id} has system parts ({part_name(r.system_parts[0])}). Use the uninstaller of its "
                "vendor."]
    return []


def check_add(x: Line, app: App, t: TidyFacts) -> Tuple[List[str], List[str]]:
    """The errors and the notes of an add line of an app (TIDY.md, section 5)."""
    where = f"line {x.number}"
    if x.mas_id:
        if app.source != "mas" or x.mas_id != app.mas_id:
            return [f"{where}: {app.name} is not the App Store app {x.mas_id}."], []
        if not t.mas:
            return [f"{where}: mas is not on this Mac. Run `dotkit add brew:mas` first."], []
        return [], []
    token = x.token
    if not token:
        if x.thing:
            return [f"{where}: add takes cask:<token> or mas:<id> for an app, not {x.thing}."], []
        several = f" Several casks match: {', '.join(app.candidates)}." if app.candidates else ""
        return [f"{where}: the scan found no cask for {app.name}. Name one: add cask:<token> <path>.{several}"], []
    if not re.fullmatch(r"[a-z0-9][a-z0-9@._+-]*(?:/[a-z0-9._-]+){0,2}", token):
        return [f"{where}: `{token}` is not a cask token."], []
    if t.names and token not in t.names:
        return [f"{where}: Homebrew has no cask `{token}`."], []
    if app.source == "cask" and token == app.cask:
        return [], []
    notes = []
    if token != app.match:
        notes.append(f"{where}: you chose the cask {token}; the scan proposed {app.match or 'none'}.")
    if app.source == "mas":
        notes.append(f"{where}: {app.name} is from the App Store. The cask copy does not get its App Store data and "
                     "license.")
    return [], notes


def check_remove(x: Line, app: App, t: TidyFacts, declared: Declared) -> Tuple[List[str], List[str]]:
    """The errors and the notes of a remove line of an app (TIDY.md, section 5)."""
    where = f"line {x.number}"
    if app.source == "cask":
        if declared.brew(app.cask, "cask"):
            return [f"{where}: the lists have the cask {app.cask}, so dotkit apply would install it again. Use "
                    f"`dotkit remove cask:{app.cask}`."], []
        return [], []
    if app.source == "mas" and app.mas_id and declared.mas_id(app.mas_id):
        return [f"{where}: nix/mas.txt has {app.name}, so dotkit apply would install it again. Use "
                f"`dotkit remove mas:{app.mas_id}`."], []
    if not app.writable:
        return [owned(where, app.name, app.owner)], []
    if app.system_parts:
        return [], [f"{where}: remove moves only the app. Its package has system parts that only the vendor's "
                    "uninstaller removes."]
    return [], []


def check(lines: List[Line], t: TidyFacts, declared: Declared) -> Tuple[List[str], List[str]]:
    """The errors and the notes of the parsed lines against the scan (TIDY.md, sections 5, 8.1, and 8.2)."""
    apps: Dict[str, App] = {a.path: a for a in t.apps}
    tools: Dict[str, Tool] = {x.path: x for x in t.tools}
    receipts: Dict[str, Receipt] = {r.id: r for r in t.receipts}
    errors, notes, seen = [], [], set()
    removed: List[Tuple[Line, Receipt]] = []
    for x in lines:
        where = f"line {x.number}"
        if x.thing.startswith("pkg:"):
            if x.thing in seen:
                errors.append(f"{where}: {x.thing} has another line already.")
                continue
            seen.add(x.thing)
            r = receipts.get(x.thing[len("pkg:"):])
            found = check_pkg(x, r, t)
            errors += found
            if r is not None and not found and x.verb == "remove":
                removed.append((x, r))
            continue
        app = apps.get(x.path)
        tool = tools.get(x.path)
        if app is None and tool is None:
            errors.append(f"{where}: {tilde(x.path, t.home)} is not an app or a tool of the scan.")
            continue
        if x.path in seen:
            errors.append(f"{where}: {tilde(x.path, t.home)} has another line already.")
            continue
        seen.add(x.path)
        if tool is not None:
            errors += check_tool(x, tool, t)
            continue
        assert app is not None
        if x.verb == "keep":
            continue
        e, n = check_add(x, app, t) if x.verb == "add" else check_remove(x, app, t, declared)
        errors += e
        notes += n
    # remove pkg: moves the files of the package; no other line may change one of them.
    for x, r in removed:
        units = set(r.present)
        for y in lines:
            if y.verb != "keep" and not y.thing.startswith("pkg:") and y.path in units:
                errors.append(f"line {x.number}: remove {x.thing} moves {tilde(y.path, t.home)}, and line "
                              f"{y.number} has {y.verb} for it. Keep one of them.")
    return errors, notes


def commands(lines: List[Line], t: TidyFacts) -> List[str]:
    """What apply does, one line per plan line, for the confirmation and for -n."""
    apps = {a.path: a for a in t.apps}
    tools = {x.path: x for x in t.tools}
    out = []
    for x in lines:
        h = how(x, t)
        app = apps.get(x.path)
        tool = tools.get(x.path)
        name = tilde(x.path, t.home)
        quit_first = f"quit {app.name}, then " if app is not None and app.running and h in QUITS else ""
        if h == "pkg":
            r = next((r for r in t.receipts if f"pkg:{r.id}" == x.thing), None)
            n = len(r.present) if r else 0
            moves = f"move {n} item{'s' if n != 1 else ''} of it to the Trash, then " if n else ""
            out.append(f"sudo: {moves}pkgutil --forget {x.thing[len('pkg:'):]}")
        elif h == "uninstall" and tool is not None:
            out.append(" ".join(shell_path(tilde(a, t.home)) for a in tool.uninstall))
        elif h == "adopt":
            out.append(f"brew install --cask --adopt {x.token}    ({name})")
        elif h == "force" and app is not None:
            out.append(f"{quit_first}brew install --cask --force {x.token}    ({name}: {over(app, x.token, t)})")
        elif h == "brew" and app is not None:
            out.append(f"{quit_first}brew uninstall --cask {app.cask}    ({name}; its data stays)")
        elif h == "trash":
            out.append(f"{quit_first}trash {shell_path(name)}")
        elif h == "list":
            dest = "nix/casks.txt" if x.token else "nix/mas.txt"
            out.append(f"add {x.thing} to {dest}    ({name})")
    return out
