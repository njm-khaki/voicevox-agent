import { describe, it, expect } from "vitest";
import { eventKindLabel, formatEventTime, describeEvent, type PresenceEvent } from "../src/history";

const base: PresenceEvent = {
  id: 1, device_id: 1, mac: "aa:bb:cc:dd:ee:ff", name: "のじま",
  kind: "returned", at: "2026-12-08T19:05:00+09:00", absence_sec: 3661, absence_text: "1時間1分",
};

describe("history helpers", () => {
  it("種別ラベル", () => {
    expect(eventKindLabel("returned")).toBe("入室");
    expect(eventKindLabel("left")).toBe("退出");
  });
  it("時刻の整形", () => {
    expect(formatEventTime("2026-12-08T19:05:00+09:00")).toMatch(/2026\/12\/08 \d{2}:05/);
    expect(formatEventTime("not-a-date")).toBe("not-a-date");
  });
  it("入室時の説明文", () => {
    expect(describeEvent(base)).toBe("外出時間は 1時間1分");
    expect(describeEvent({ ...base, absence_text: null })).toBe("外出時間は不明");
    expect(describeEvent({ ...base, kind: "left" })).toBe("");
  });
});
