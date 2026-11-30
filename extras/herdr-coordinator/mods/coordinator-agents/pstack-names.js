// pstack names an hc sub-agent by its id (a + 16 hex). The description lives in the
// parent pi's session file, whose id is in the child's --session-dir:
// ~/.pi/agent/pstack/<parent session>/agents.
import { exec, hc } from "herdr";

const ID = /^a[0-9a-f]{16}$/;
const SESSION_DIR = /\/pstack\/([0-9a-f-]+)\/agents$/;
// A nested agent's parent is itself an agent, whose session file is under pstack/.
const LOOKUP = `grep -s -h -o -m1 "\\"id\\":\\"$1\\",\\"description\\":\\"[^\\"]*\\"" "$HOME"/.pi/agent/sessions/*/*_"$2".jsonl "$HOME"/.pi/agent/pstack/*/agents/*_"$2".jsonl`;

// terminals() comes from `hc ls`, which leaves out argv; `hc get` has it.
async function parentSession(address) {
  const r = await hc(["get", "--json", address]);
  const argv = JSON.parse(r.stdout).argv ?? [];
  const i = argv.indexOf("--session-dir");
  return i >= 0 ? SESSION_DIR.exec(argv[i + 1] ?? "")?.[1] : undefined;
}

export class PstackNames {
  names = new Map();

  // The description once known; starts the lookup the first time it sees the agent.
  name(k, cx) {
    if (!ID.test(k.name ?? "")) return undefined;
    if (this.names.has(k.name)) return this.names.get(k.name);
    this.names.set(k.name, undefined);
    cx.spawn(async (cx) => {
      const session = await parentSession(k.address).catch(() => undefined);
      if (!session) return;
      const r = await exec("sh", ["-c", LOOKUP, "sh", k.name, session]).catch(() => undefined);
      const m = /"description":"([^"]*)"/.exec(r?.stdout ?? "");
      if (!m) return;
      this.names.set(k.name, m[1]);
      cx.notify();
    });
    return undefined;
  }
}

