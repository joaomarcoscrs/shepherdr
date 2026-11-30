import { expect, mock, test } from "bun:test";
import { fakeHerdr } from "./fake-herdr";
import { fakeGpuiBase, fakeGpuiKit } from "./fake-gpui";

let terminal: Record<string, unknown>;
const missingLog = async () => ({ code: 1, stdout: "", stderr: "" });
mock.module("herdr", () => fakeHerdr({
  exec: missingLog,
  hc: async () => ({ code: 0, stdout: JSON.stringify(terminal), stderr: "" }),
  spaces: () => [], panes: () => [], terminals: () => [terminal],
}));
mock.module("gpui-kit", () => fakeGpuiKit());
mock.module("gpui-base", () => fakeGpuiBase());

const { default: Chat } = await import("../mods/chat/main.js");

function openWithoutLog(cli: string, status: Record<string, string> | null, runThere = missingLog) {
  terminal = { address: "t1", state: "live", turn: 0, status, foreground: { name: cli, pid: 123 } };
  const chat = Object.assign(Object.create(Chat.prototype), {
    addr: "t1", phase: "finding", path: null, loadFirst() {}, assistant: () => false, runThere,
  });
  return chat.locate({ spawn() {}, notify() {} }).then(() => chat);
}

test.each([
  ["claude", { app: "claude-code", state: "blocked", kind: "permission", msg: "trust this folder" }],
  ["codex", { app: "codex", state: "idle" }],
] as const)("%s does not open a ready composer before a reported startup screen is confirmed", async (cli, status) => {
  const chat = await openWithoutLog(cli, status);
  expect(chat.phase).not.toBe("ready");
  expect(chat.conv).toBeUndefined();
});

test("an unreported start can still open the empty conversation", async () => {
  const chat = await openWithoutLog("claude", null);
  expect(chat.phase).toBe("ready");
  expect(chat.conv).toBeDefined();
});

test("a known Claude session can open the composer before it writes its transcript", async () => {
  const chat = await openWithoutLog("claude", { app: "claude-code", state: "idle" },
    async () => ({ code: 0, stdout: "pending\n", stderr: "" }));
  expect(chat.phase).toBe("ready");
  expect(chat.conv).toBeDefined();
});
