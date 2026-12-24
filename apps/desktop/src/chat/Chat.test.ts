import { describe, expect, it } from "vitest";
import { connectionRequest, bubblePosition, foldChat } from "./Chat";
import type { ChatEvent } from "../stage/runtime";

const fold = (events: ChatEvent[]) => events.reduce(foldChat, []);

describe("foldChat", () => {
  it("adds a user transcript line", () => {
    expect(fold([{ kind: "user", text: "Hey Hikari", turnId: "turn-1", via: "text" }])).toEqual([
      { kind: "user", text: "Hey Hikari", turnId: "turn-1", via: "text" },
    ]);
  });

  it("combines streamed reply chunks into one completed line", () => {
    const lines = fold([
      { kind: "her", text: "Hello", turnId: "turn-1", append: true },
      { kind: "her", text: ", ", turnId: "turn-1", append: true },
      { kind: "her", text: "there!", turnId: "turn-1", append: true },
      { kind: "end", text: "", turnId: "turn-1" },
    ]);

    expect(lines).toEqual([
      { kind: "her", text: "Hello, there!", turnId: "turn-1", via: undefined, done: true },
    ]);
  });

  it("keeps alternating speakers in separate transcript lines", () => {
    const lines = fold([
      { kind: "user", text: "Hi", turnId: "turn-1", via: "text" },
      { kind: "her", text: "Hello", turnId: "turn-1", append: true },
      { kind: "user", text: "How are you?", turnId: "turn-2", via: "text" },
      { kind: "her", text: "Doing well!", turnId: "turn-2", append: true },
    ]);

    expect(lines.map(({ kind, text }) => [kind, text])).toEqual([
      ["user", "Hi"],
      ["her", "Hello"],
      ["user", "How are you?"],
      ["her", "Doing well!"],
    ]);
  });
});

describe("bubblePosition", () => {
  it("identifies single, first, middle and last bubbles in speaker runs", () => {
    const lines = fold([
      { kind: "user", text: "Alone", turnId: "turn-1" },
      { kind: "her", text: "First", turnId: "turn-2" },
      { kind: "her", text: "Middle", turnId: "turn-2", append: false },
      { kind: "her", text: "Last", turnId: "turn-2", append: false },
      { kind: "user", text: "Again", turnId: "turn-3" },
    ]);

    expect(lines.map((_, index) => bubblePosition(lines, index))).toEqual([
      "single",
      "first",
      "middle",
      "last",
      "single",
    ]);
  });
});

it("routes only explicit agent commands and keeps multiline input intact", () => {
  expect(connectionRequest("/CoDeX review\nthese notes")).toEqual({ name: "codex", text: "review\nthese notes" });
  expect(connectionRequest("ask /claude for ideas")).toBeNull();
  expect(connectionRequest("/mcpX")).toBeNull();
  expect(connectionRequest("/mcp")).toEqual({ name: "mcp", text: "" });
});
