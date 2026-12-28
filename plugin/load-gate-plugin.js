// OpenCode plugin: wrap heavy shell commands (browsers, test runners, renders, audits) in the
// load-gate queue so that many agents together do not saturate the machine.
//   LOAD_GATE_BIN           path to the load-gate executable (default: "load-gate" on PATH)
//   LOAD_GATE_OFF           disable the plugin when the value is 1/true/yes/on (case-insensitive)
//   LOAD_GATE_EXCLUDE_DIRS  colon-separated directory prefixes that are never wrapped
import { realpathSync } from "node:fs";
import { homedir } from "node:os";
import { resolve } from "node:path";

export const CLASSES = [
  ["lighthouse", /\b(lighthouse|lhci)\b/],
  ["browser", /\b(playwright|chrome-headless-shell|puppeteer|chromium\s+--headless)\b/],
  ["render", /\b(ffmpeg|blender\s+-b)\b/],
  ["tests", /\b(vitest|jest|pytest|(pnpm|npm|yarn|bun)\s+(run\s+)?test|cargo\s+test|go\s+test)\b/],
];
const q = (s) => "'" + String(s).replace(/'/g, "'\\''") + "'";

const OFF_VALUES = new Set(["1", "true", "yes", "on"]);
const off = (v) => OFF_VALUES.has(String(v ?? "").toLowerCase());

// The same folder may be written with ~, from the project folder or through a link.
function forms(base, dir) {
  const path = resolve(base, dir.replace(/^~(?=\/|$)/, homedir()));
  try { return [path, realpathSync(path)]; } catch { return [path]; }
}

export function wrap(cmd, dirs = [], env = process.env, base = ".") {
  if (off(env.LOAD_GATE_OFF) || typeof cmd !== "string" || !cmd.trim()) return null;
  if (/(^|[\s;&|('"\/])load-gate['"]?\s+(run|status|shim)\b/.test(cmd)) return null;
  const excluded = (env.LOAD_GATE_EXCLUDE_DIRS || "").split(":").filter(Boolean).flatMap((e) => forms(base, e));
  if (dirs.some((d) => typeof d === "string" && forms(base, d).some((f) => excluded.some((e) => (f + "/").startsWith(e.endsWith("/") ? e : e + "/"))))) return null;
  const hit = CLASSES.find(([, re]) => re.test(cmd));
  if (!hit) return null;
  return `${q(env.LOAD_GATE_BIN || "load-gate")} run --class ${hit[0]} -- /bin/bash -c ${q(cmd)}`;
}

function hook(tool, args, dirs) {
  if ((tool !== "bash" && tool !== "shell") || !args || typeof args !== "object") return;
  try {
    const wrapped = wrap(args.command, [args.workdir, ...dirs], process.env, dirs[0]);
    if (wrapped) args.command = wrapped;
  } catch {}
}

// OpenCode 1 calls server(); OpenCode 2 calls setup() and ignores server().
export default {
  id: "load-gate",
  async server(ctx) {
    return { "tool.execute.before": async (input, output) => hook(input?.tool, output?.args, [ctx?.directory, ctx?.worktree]) };
  },
  async setup(ctx) {
    const dirs = [ctx.location?.directory, ctx.location?.project?.directory];
    await ctx.tool.hook("execute.before", (event) => hook(event.tool, event.input, dirs));
  },
};
