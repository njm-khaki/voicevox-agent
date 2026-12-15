import { describe, expect, it } from "vitest";
import { createActor } from "xstate";
import {
  announceMachine,
  announceStatusView,
  isAnnounceBusy,
  type AnnounceStateValue,
} from "../src/announceMachine";
import { InvalidTransitionError, sendChecked } from "../src/stateMachine";

function startAnnounce() {
  return createActor(announceMachine).start();
}

describe("announceMachine", () => {
  it("正常系: idle → submitting → polling → completed", () => {
    const actor = startAnnounce();
    expect(actor.getSnapshot().value).toBe("idle");
    sendChecked(actor, { type: "SUBMIT" });
    expect(actor.getSnapshot().value).toBe("submitting");
    sendChecked(actor, { type: "ACCEPTED", announcementId: "abc" });
    expect(actor.getSnapshot().value).toBe("polling");
    expect(actor.getSnapshot().context.announcementId).toBe("abc");
    sendChecked(actor, { type: "POLL_UPDATE", serverState: "playing" });
    expect(actor.getSnapshot().value).toBe("polling");
    expect(actor.getSnapshot().context.serverState).toBe("playing");
    sendChecked(actor, { type: "POLL_COMPLETED", text: "おはようなのだ" });
    expect(actor.getSnapshot().value).toBe("completed");
    expect(actor.getSnapshot().context.text).toBe("おはようなのだ");
  });

  it("送信失敗・ポーリング失敗・タイムアウトは failed になる", () => {
    const a = startAnnounce();
    sendChecked(a, { type: "SUBMIT" });
    sendChecked(a, { type: "SUBMIT_FAILED", message: "x" });
    expect(a.getSnapshot().value).toBe("failed");
    expect(a.getSnapshot().context.message).toBe("x");

    const b = startAnnounce();
    sendChecked(b, { type: "SUBMIT" });
    sendChecked(b, { type: "ACCEPTED", announcementId: "abc" });
    sendChecked(b, { type: "POLL_FAILED", message: "y" });
    expect(b.getSnapshot().value).toBe("failed");

    const c = startAnnounce();
    sendChecked(c, { type: "SUBMIT" });
    sendChecked(c, { type: "ACCEPTED", announcementId: "abc" });
    sendChecked(c, { type: "POLL_TIMEOUT" });
    expect(c.getSnapshot().value).toBe("failed");
    expect(c.getSnapshot().context.message).toContain("完了しませんでした");
  });

  it("完了・失敗からは再送信できる", () => {
    const actor = startAnnounce();
    sendChecked(actor, { type: "SUBMIT" });
    sendChecked(actor, { type: "ACCEPTED", announcementId: "abc" });
    sendChecked(actor, { type: "POLL_COMPLETED", text: "t" });
    sendChecked(actor, { type: "SUBMIT" });
    expect(actor.getSnapshot().value).toBe("submitting");
  });

  it("処理中の再送信は許可されない (二重送信を状態で防ぐ)", () => {
    const actor = startAnnounce();
    sendChecked(actor, { type: "SUBMIT" });
    expect(() => sendChecked(actor, { type: "SUBMIT" })).toThrow(InvalidTransitionError);
    sendChecked(actor, { type: "ACCEPTED", announcementId: "abc" });
    expect(() => sendChecked(actor, { type: "SUBMIT" })).toThrow(InvalidTransitionError);
  });

  it("順序の組み立てミスは即座に検出される", () => {
    const actor = startAnnounce();
    expect(() => sendChecked(actor, { type: "ACCEPTED", announcementId: "x" })).toThrow(InvalidTransitionError);
    sendChecked(actor, { type: "SUBMIT" });
    expect(() => sendChecked(actor, { type: "POLL_COMPLETED", text: "t" })).toThrow(InvalidTransitionError);
  });
});

describe("announceStatusView / isAnnounceBusy", () => {
  const ctx = { announcementId: null, serverState: "pending", text: "", message: "" };

  it("idle では何も表示しない", () => {
    expect(announceStatusView("idle", ctx)).toBeNull();
    expect(isAnnounceBusy("idle")).toBe(false);
  });

  it("polling ではサーバー状態に応じた進捗を表示する", () => {
    expect(announceStatusView("polling", ctx)).toEqual({ message: "キュー待ちです…", tone: "busy" });
    expect(announceStatusView("polling", { ...ctx, serverState: "playing" }))
      .toEqual({ message: "再生しています…", tone: "busy" });
    expect(isAnnounceBusy("polling")).toBe(true);
  });

  it("直接読み上げモードでは generating を「生成しています」と表示しない", () => {
    const generating = { ...ctx, serverState: "generating" };
    expect(announceStatusView("polling", generating, "generate")?.message).toBe("文章を生成しています…");
    expect(announceStatusView("polling", generating, "direct")?.message).toBe("読み上げを準備しています…");
    // 他の状態の表示はモードによらない
    expect(announceStatusView("polling", { ...ctx, serverState: "playing" }, "direct")?.message)
      .toBe("再生しています…");
  });

  it("エラー判定はメッセージ文字列ではなく状態で行う", () => {
    const failed: AnnounceStateValue = "failed";
    expect(announceStatusView(failed, { ...ctx, message: "状態を取得できませんでした。" })?.tone).toBe("error");
    expect(announceStatusView("completed", { ...ctx, text: "エラーについて説明するのだ" })?.tone).toBe("done");
  });

  it("未知の状態値は即座に失敗させる", () => {
    expect(() => announceStatusView("bogus" as AnnounceStateValue, ctx)).toThrow();
  });
});
