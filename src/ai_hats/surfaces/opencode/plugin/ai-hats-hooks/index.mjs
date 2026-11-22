// ai-hats session dispatcher for OpenCode v2.
//
// Materialized as a directory and registered through the session config's
// `plugins` array. v2 loads a default export with an id and setup(); a named
// export and a bare .mjs file do not run. The composed hook list stays in
// <AI_HATS_SESSION_CACHE_DIR>/opencode/hooks.json.
//
// This plugin does not judge. It hands the call to the Python dispatcher and
// throws the refusal it is given, before the tool runs.
//   - no AI_HATS_SESSION_CACHE_DIR pin  -> inert (hookless composition)
//   - manifest present, no rows for the event -> no spawn
//   - anything else                     -> the dispatcher decides, including a
//                                          missing or foreign manifest

const MANIFEST_VERSION = 1;

async function loadManifest(cacheDir, sessionId) {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const manifestPath = path.join(cacheDir, "opencode", "hooks.json");
  let raw;
  try {
    raw = fs.readFileSync(manifestPath, "utf8");
  } catch {
    return { state: "missing" };
  }
  let manifest;
  try {
    manifest = JSON.parse(raw);
  } catch {
    return { state: "invalid", path: manifestPath };
  }
  if (manifest.version !== MANIFEST_VERSION) {
    return { state: "invalid", path: manifestPath };
  }
  const session = manifest.session || {};
  if (session.id !== sessionId) {
    return { state: "foreign", path: manifestPath };
  }
  return { state: "ready", hooks: manifest.hooks || {} };
}

async function judge(event, nativeTool, args) {
  const { spawnSync } = await import("node:child_process");
  const python = process.env.AI_HATS_PYTHON;
  if (!python) {
    return {
      decision: "deny",
      reason:
        "[ai-hats] AI_HATS_PYTHON is unset, so no gate can be consulted; " +
        "this session predates the dispatcher — restart it.",
    };
  }
  const request = JSON.stringify({
    event,
    payload: {
      session_id: process.env.AI_HATS_SESSION_ID,
      tool_name: nativeTool,
      tool_input: args ?? {},
      hook_event_name: event,
    },
  });
  const ceiling = Number(process.env.AI_HATS_HOOK_SURFACE_TIMEOUT_MS) || 300000;
  const run = spawnSync(python, ["-m", "ai_hats.surfaces.opencode.hook_dispatcher"], {
    input: request,
    encoding: "utf8",
    timeout: ceiling,
    killSignal: "SIGKILL",
    env: process.env,
  });
  try {
    const verdict = JSON.parse(run.stdout);
    if (verdict && typeof verdict.decision === "string") return verdict;
  } catch {
    // fall through to the refusal below
  }
  return {
    decision: "deny",
    reason: `[ai-hats] the hook dispatcher did not answer: ${String(run.stderr || "").trim()}`,
  };
}

export default {
  id: "ai-hats.hooks",
  async setup(ctx) {
    const cacheDir = process.env.AI_HATS_SESSION_CACHE_DIR;
    if (!cacheDir) return; // hookless composition: nothing composed

    const manifest = await loadManifest(cacheDir, process.env.AI_HATS_SESSION_ID);
    const bound = manifest.state === "ready" ? manifest.hooks || {} : null;

    await ctx.tool.hook("execute.before", async (event) => {
      if (bound && !(Array.isArray(bound.PreToolUse) && bound.PreToolUse.length)) return;
      const verdict = await judge("PreToolUse", event?.tool, event?.input ?? {});
      for (const nudge of verdict.nudges || []) {
        if (nudge && nudge.text) console.warn(`[ai-hats] ${nudge.hook || "guard"}: ${nudge.text}`);
      }
      if (verdict.decision === "allow") return;
      const detail = String(verdict.reason || "blocked by an ai-hats guard").trim();
      throw new Error(`[ai-hats] ${verdict.hook || "guard"}: ${detail}`);
    });
  },
};
