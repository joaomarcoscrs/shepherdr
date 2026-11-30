import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { readScreen, ScreenWatch, starting, pressKeys, SCREEN } from "./screens.js";

const TRUST = [
  "Do you trust the files in this folder?",
  "",
  " ❯ 1. Yes, proceed",
  "   2. No, exit",
  "",
  "Enter to confirm · Esc to exit",
].join("\n");

const REPORTED_TRUST = [
  "────────────────────────────────────────",
  " Accessing workspace:",
  "",
  " /tmp/1234-5678/2026",
  "",
  " Quick safety check: Is this a project you created or one you trust?",
  "",
  " Claude Code'll be able to read, edit, and execute files here.",
  "",
  " Security guide",
  "",
  " ❯ No, exit",
  "   Yes, I trust this folder",
  "",
  " Enter to confirm · Esc to cancel",
].join("\n");

const UPDATE = [
  "    Update available · 0.171.0 → 0.172.0",
  "    Release notes: https://github.com/openai/codex/releases/latest",
  "",
  "› 1. Update now (runs `brew upgrade --cask codex`)",
  "  2. Skip",
  "  3. Skip until next version",
  "",
  "  enter continue · esc skip",
].join("\n");

function watchScreen(text, details = {}) {
  const store = new Map(), calls = [];
  const watch = new ScreenWatch({
    hc: async (args) => {
      calls.push(args);
      const stdout = { get: JSON.stringify(details), read: text }[args[0]] ?? "";
      return { code: 0, stdout };
    },
    cards: (addr) => store.get(addr) ?? [],
    save: (addr, cards) => store.set(addr, cards),
  });
  return { watch, calls, show: (value) => { text = value; } };
}

describe("a CLI's start screen, read the same by the window and the service", () => {
  test("its words and choices, the cursor's one", () => {
    expect(readScreen(TRUST)).toEqual({ words: "Do you trust the files in this folder?", choices: [{ label: "Yes, proceed" }, { label: "No, exit" }], at: 0 });
    expect(pressKeys(0, 1)).toEqual(["down", "enter"]);
  });
  test("starting: live, no status, no turn, a CLI", () => {
    expect(starting({ state: "live", foreground: { name: "claude" } })).toBe(true);
    expect(starting({ state: "live", status: { state: "working" }, foreground: { name: "claude" } })).toBe(false);
  });
  test("two matching reads put a card up; a press on it presses the choice", async () => {
    const store = new Map();
    const sent = [];
    const io = { hc: async (a) => (a[0] === "read" ? { code: 0, stdout: TRUST } : (sent.push(a), { code: 0, stdout: "" })), cards: (x) => store.get(x) ?? [], save: (x, l) => store.set(x, l) };
    const w = new ScreenWatch(io);
    const k = { address: "t1", state: "live", foreground: { name: "claude" }, created_ms: 0 };
    await w.tick("t1", k, 100000);
    expect(store.get("t1")).toBeUndefined();
    await w.tick("t1", k, 102000);
    const card = store.get("t1")[0];
    expect(card).toMatchObject({ cli: "Claude Code", state: "open", choices: [{ label: "Yes, proceed" }, { label: "No, exit" }] });
    expect(await w.press(card, 0)).toBe(null);
    expect(sent).toEqual([["keys", "t1", "enter"]]);
    expect(store.get("t1")[0]).toMatchObject({ state: "answered", how: SCREEN.answered("Yes, proceed") });
  });
  test("the window's chat watches with this core", () => {
    expect(readFileSync(join(import.meta.dir, "..", "mods/chat/screens.js"), "utf8")).toContain('from "./core/screens.js"');
  });
  test("Claude's reported trust prompt keeps the workspace path and defaults to No", async () => {
    const status = { app: "claude-code", state: "blocked", kind: "permission", msg: "trust this folder" };
    const { watch, calls } = watchScreen(REPORTED_TRUST, { status, cols: 200, created_ms: 1 });
    const k = { address: "t1", state: "live", agent: "claude-code", status: "blocked", turn: 0 };
    expect(starting(k)).toBe(true);
    await watch.tick(k.address, k, 100000);
    expect(watch.open(k.address)).toBeNull();
    await watch.tick(k.address, k, 102000);
    const card = watch.open(k.address);
    expect(card).toMatchObject({ cli: "Claude Code", at: 0, choices: [{ label: "No, exit" }, { label: "Yes, I trust this folder" }] });
    expect(card.words).toContain("Accessing workspace:\n\n/tmp/1234-5678/2026");
    expect(await watch.press(card, -1)).toBe(SCREEN.gone);
    expect(calls.some(([command]) => command === "keys")).toBe(false);
    expect(await watch.press(card, 1)).toBeNull();
    expect(calls.at(-1)).toEqual(["keys", "t1", "down", "enter"]);
  });
  test("Claude's other blocked permissions do not turn into startup cards", async () => {
    const status = { app: "claude-code", state: "blocked", kind: "permission", msg: "run a command" };
    const { watch, calls } = watchScreen(REPORTED_TRUST, { status, created_ms: 1 });
    const k = { address: "t1", state: "live", agent: "claude-code", status: "blocked", turn: 0 };
    await watch.tick(k.address, k, 100000);
    await watch.tick(k.address, k, 102000);
    expect(watch.open(k.address)).toBeNull();
    expect(calls.map(([command]) => command)).toEqual(["get", "get"]);
  });
  test("Codex's update card shows both versions and rechecks the prompt before pressing", async () => {
    const { watch, calls, show } = watchScreen(UPDATE);
    const k = { address: "t2", state: "live", agent: "codex", status: "idle", turn: 0, created_ms: 1 };
    await watch.tick(k.address, k, 100000);
    await watch.tick(k.address, k, 102000);
    const card = watch.open(k.address);
    expect(card.words).toBe("Update available · 0.171.0 → 0.172.0\nRelease notes: https://github.com/openai/codex/releases/latest");
    expect(card.choices).toEqual([
      { label: "Update now (runs `brew upgrade --cask codex`)" },
      { label: "Skip" },
      { label: "Skip until next version" },
    ]);
    show(UPDATE.replace("0.172.0", "0.173.0"));
    expect(await watch.press(card, 0)).toBe(SCREEN.changedNothing);
    expect(calls.some(([command]) => command === "keys")).toBe(false);
  });
  test("an idle Codex screen with other choices does not become an update card", async () => {
    const { watch } = watchScreen(TRUST);
    const k = { address: "t2", state: "live", agent: "codex", status: "idle", turn: 0, created_ms: 1 };
    await watch.tick(k.address, k, 100000);
    await watch.tick(k.address, k, 102000);
    expect(watch.open(k.address)).toBeNull();
  });
});
