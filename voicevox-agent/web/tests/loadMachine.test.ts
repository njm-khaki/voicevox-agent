import { describe, expect, it } from "vitest";
import { createActor } from "xstate";
import { createLoadMachine, isLoading, loadData, type LoadStateValue } from "../src/loadMachine";
import { InvalidTransitionError, sendChecked } from "../src/stateMachine";

const machine = createLoadMachine<number[]>("testLoad");

function startLoad() {
  return createActor(machine).start();
}

describe("createLoadMachine", () => {
  it("loading → ready / error", () => {
    const actor = startLoad();
    expect(actor.getSnapshot().value).toBe("loading");
    expect(isLoading(actor.getSnapshot().value as LoadStateValue)).toBe(true);
    expect(loadData("loading", actor.getSnapshot().context)).toBeNull();
    sendChecked(actor, { type: "LOADED", data: [1, 2] });
    expect(actor.getSnapshot().value).toBe("ready");
    expect(loadData("ready", actor.getSnapshot().context)).toEqual([1, 2]);

    const b = startLoad();
    sendChecked(b, { type: "LOAD_FAILED", message: "失敗" });
    expect(b.getSnapshot().value).toBe("error");
    expect(b.getSnapshot().context.message).toBe("失敗");
  });

  it("再取得中・エラー時も前回データを保持する", () => {
    const actor = startLoad();
    sendChecked(actor, { type: "LOADED", data: [1, 2] });
    sendChecked(actor, { type: "LOAD" });
    expect(actor.getSnapshot().value).toBe("loading");
    expect(loadData("loading", actor.getSnapshot().context)).toEqual([1, 2]);
    sendChecked(actor, { type: "LOAD_FAILED", message: "失敗" });
    expect(actor.getSnapshot().value).toBe("error");
    expect(loadData("error", actor.getSnapshot().context)).toEqual([1, 2]);
  });

  it("エラー状態から再取得できる", () => {
    const actor = startLoad();
    sendChecked(actor, { type: "LOAD_FAILED", message: "失敗" });
    sendChecked(actor, { type: "LOAD" });
    expect(actor.getSnapshot().value).toBe("loading");
  });

  it("取得中の再取得でも前回データを保持する", () => {
    const actor = startLoad();
    sendChecked(actor, { type: "LOADED", data: [1, 2] });
    sendChecked(actor, { type: "LOAD" });
    sendChecked(actor, { type: "LOAD" });
    expect(actor.getSnapshot().value).toBe("loading");
    expect(loadData("loading", actor.getSnapshot().context)).toEqual([1, 2]);
  });

  it("取得中でない状態への結果通知は許可されない", () => {
    const actor = startLoad();
    sendChecked(actor, { type: "LOADED", data: [] });
    expect(() => sendChecked(actor, { type: "LOADED", data: [] })).toThrow(InvalidTransitionError);
    expect(() => sendChecked(actor, { type: "LOAD_FAILED", message: "x" })).toThrow(InvalidTransitionError);
  });
});
