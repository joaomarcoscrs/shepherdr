import { expect, mock, test } from "bun:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { LOG, Conversation, records } from "../core/chat-log.js";
import { words } from "../core/asks.js";
import { act } from "./actions.ts";
import { Compat } from "./compat.ts";
import { fakeGpuiBase, fakeGpuiKit } from "./fake-gpui";
import { fakeHerdr } from "./fake-herdr";

const timestamp = "2026-11-30T12:09:48.000Z";
const question = "Which screenshots should go in the PR?";
const options = [
  { label: "Both", description: "Show before and after." },
  { label: "After only", description: "Show the result." },
  { label: "Skip", description: "Leave the PR as is." },
];
const request = { tool_name: "AskUserQuestion", tool_input: { questions: [{ question, header: "PR screenshots", options }] } };
const call = {
  parentUuid: null, isSidechain: false, message: {
    id: "m1", role: "assistant", content: [{ type: "tool_use", id: "toolu_1", name: request.tool_name, input: request.tool_input }],
  }, type: "assistant", uuid: "a1", timestamp,
};
const result = (id: string, canceled = false) => ({
  parentUuid: "a1", isSidechain: false, type: "user",
  message: { role: "user", content: [{ type: "tool_result", tool_use_id: id, content: canceled ? "User canceled" : "User answered", is_error: canceled }] },
  ...(canceled ? {} : { toolUseResult: { ...request.tool_input, answers: { [question]: "Both" } } }),
  uuid: "u1", timestamp: "2026-11-30T13:32:32.000Z",
});

mock.module("herdr", () => fakeHerdr({
  exec: async () => ({ code: 1, stdout: "", stderr: "" }),
  shared: () => undefined, terminals: () => [],
}));
mock.module("gpui-kit", () => fakeGpuiKit());
mock.module("gpui-base", () => fakeGpuiBase());
const { default: Chat } = await import("../mods/chat/main.js");
const { AskCards } = await import("../mods/chat/cards.js");

async function replay(...lines: unknown[]) {
  const dir = mkdtempSync(join(tmpdir(), "claude-question-"));
  try {
    const path = join(dir, "session.jsonl");
    writeFileSync(path, lines.map((x) => JSON.stringify(x)).join("\n") + "\n");
    const proc = Bun.spawn(["sh", "-c", LOG, "log", "tail", path, "0"], { stdout: "pipe" });
    const output = await new Response(proc.stdout).text();
    expect(await proc.exited).toBe(0);
    const conv = new Conversation("claude");
    conv.feed(records(output).records);
    return conv;
  } finally { rmSync(dir, { recursive: true, force: true }); }
}

function fixture(conv: Conversation, status = "blocked") {
  const compat = new Compat();
  compat.snapshot({ host: "local", user: "fixture", machines: [], sections: [], rows: [], spaces: [
    { id: "original", name: "Original Assistant", assistant: "t7", folder: "/fixture/original" },
    { id: "other", name: "Other Assistant", assistant: "t8", folder: "/fixture/other" },
  ] });
  const reader = { addr: "t7", conv, kind: "claude", state: "ready", start: 0 };
  const terminal = { state: "live", status: { state: status, app: "claude-code" } };
  compat.reader = (addr) => addr === reader.addr ? reader : null;
  return { compat, reader, terminal, chat: () => compat.chat("p:original", reader, terminal) };
}

test("an expired Claude question retains its three choices in the originating Assistant chat", async () => {
  const { compat, reader, terminal, chat } = fixture(await replay(call));
  const shown = chat();
  const card = shown.messages.find((m) => m.question)?.question;
  expect(card).toMatchObject({ terminal: true, to: "p:original", choices: [] });
  for (const value of [question, ...options.flatMap((o) => [o.label, o.description])]) {
    expect(card?.screen).toContain(value);
  }
  expect(shown.blocked).toBeUndefined();
  expect(compat.chat("p:other", { ...reader, addr: "t8", conv: new Conversation("claude") }, terminal)
    .messages.some((m) => m.question)).toBe(false);
  expect(chat().messages.find((m) => m.question)?.question).toEqual(card);
});

test("the hook card keeps its controls until the request disappears", async () => {
  const { compat, chat } = fixture(await replay(call));
  const hook = { id: "t7.1796040588.99", words: words(request), at: Date.parse(timestamp) };
  const open = new Map([[hook.id, hook]]);
  compat.asks = { of: (addr) => addr === "t7" ? [...open.values()] : [], open };
  const cards = () => chat().messages.flatMap((m) => m.question ? [m.question] : []);
  expect(cards()).toEqual([expect.objectContaining({ id: hook.id, choices: options, other: true })]);
  open.delete(hook.id);
  expect(cards()).toEqual([expect.objectContaining({ terminal: true, choices: [] })]);
});

test.each([false, true])("the same tool result closes the fallback (canceled=%s)", async (canceled) => {
  const unrelated = fixture(await replay(call, result("toolu_unrelated", true)));
  expect(unrelated.chat().messages.some((m) => m.question?.terminal)).toBe(true);
  const { chat } = fixture(await replay(call, result("toolu_1", canceled)));
  expect(chat().messages.find((m) => m.text === question)).toMatchObject({ asked: canceled ? "dismissed" : "answered" });
  expect(chat().messages.some((m) => m.question)).toBe(false);
});

test("a previous turn or an inactive terminal does not provide a pending card", async () => {
  const { chat, terminal } = fixture(await replay(call), "idle");
  expect(chat().messages.some((m) => m.question)).toBe(false);
  terminal.status.state = "blocked";
  terminal.state = "exited";
  expect(chat().messages.some((m) => m.question)).toBe(false);

  const next = { ...result("toolu_1", true), message: { role: "user", content: "Next request" } };
  expect(fixture(await replay(call, next)).chat().messages.some((m) => m.question)).toBe(false);
});

test("desktop shows the same choices and opens only the original terminal", async () => {
  const opened: string[] = [];
  const hook = { id: "t7.1796040588.99", words: words(request), req: request };
  const chat = Object.assign(Object.create(Chat.prototype), {
    addr: "t7", kind: "claude", path: "/fixture/session.jsonl", claudeLog: "/fixture/session.jsonl", conv: await replay(call),
    phase: "ready", asks: [hook], queue: [],
    status: () => "blocked", nativeCursor: () => false, workerTasks: () => new Map(),
    cards: new AskCards({}, null), toTerminal: () => opened.push(chat.addr),
  });
  const [active] = chat.timelineCards();
  expect(active.owner).toBe(chat.cards);
  expect(active.strips.filter((s: any) => s.kind === "option").map((s: any) => s.label))
    .toEqual([...options.map((o) => o.label), "Other…", "Chat about this"]);

  chat.asks = [];
  const [expired] = chat.timelineCards();
  expect(expired.owner).toBeUndefined();
  expect(expired.strips[1].lines.join("\n")).toContain(question);
  expect(expired.strips[1].lines.filter((s: string) => /^\d\./.test(s))).toEqual(["1. Both", "2. After only", "3. Skip"]);
  const [terminal] = expired.strips[0].links;
  expect(terminal.label).toBe("Answer in terminal");
  terminal.fn();
  chat.addr = "t8";
  terminal.fn();
  expect(opened).toEqual(["t7"]);
  chat.claudeLog = null;
  expect(chat.timelineCards()).toEqual([]);
});

test("web messages wait during the native question, even if sent now", async () => {
  const { compat, terminal } = fixture(await replay(call));
  const sent: string[] = [];
  const hub = {
    terminals: new Map([["t7", terminal]]),
    send: async (_addr: string, body: string) => {
      sent.push(body);
      return { code: 0, stdout: '{"started":true}', stderr: "" };
    },
    call: async () => ({ code: 1, stdout: "", stderr: "No fixture terminal screen" }),
  } as any;
  const cid = "claude-question-held";
  try {
    expect(await act(hub, { type: "send", chat: "p:original", cid, text: "Send after the answer" }, compat))
      .toMatchObject({ waiting: true });
    await act(hub, { type: "held-now", cid }, compat);
    await Bun.sleep(1100);
    expect(sent).toEqual([]);
    terminal.status.state = "idle";
    await Bun.sleep(1100);
    expect(sent).toEqual(["Send after the answer"]);
  } finally {
    await act(hub, { type: "held-drop", cid }, compat).catch(() => {});
  }
});
