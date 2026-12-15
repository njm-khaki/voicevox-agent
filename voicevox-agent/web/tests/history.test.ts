import { describe, it, expect } from "vitest";
import { eventKindLabel, formatEventTime, describeEvent, periodQuery, totalPages, PAGE_SIZE, chartRange, fillDailySeries, formatAbsenceHours, type PresenceEvent } from "../src/history";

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

describe("periodQuery", () => {
  it("未指定なら空クエリ", () => {
    expect(periodQuery("", "")).toEqual({ query: {}, error: null });
  });
  it("開始日のみは since (当日の0時・日本時間)", () => {
    expect(periodQuery("2026-12-11", "").query).toEqual({ since: "2026-12-11T00:00:00+09:00" });
  });
  it("終了日のみは until (翌日の0時。終了日当日を丸ごと含める)", () => {
    expect(periodQuery("", "2026-12-11").query).toEqual({ until: "2026-12-12T00:00:00+09:00" });
  });
  it("月末・年末の終了日は翌月・翌年に繰り上がる", () => {
    expect(periodQuery("", "2026-12-31").query.until).toBe("2027-01-01T00:00:00+09:00");
    expect(periodQuery("", "2026-02-28").query.until).toBe("2026-03-01T00:00:00+09:00");
  });
  it("開始日と終了日が同じ日でもよい (その日1日分)", () => {
    const { query, error } = periodQuery("2026-12-11", "2026-12-11");
    expect(error).toBeNull();
    expect(query).toEqual({ since: "2026-12-11T00:00:00+09:00", until: "2026-12-12T00:00:00+09:00" });
  });
  it("開始日が終了日より後はエラー", () => {
    const { query, error } = periodQuery("2026-12-12", "2026-12-11");
    expect(error).not.toBeNull();
    expect(query).toEqual({});
  });
});

describe("totalPages", () => {
  it("50件ごとにページ数を求める", () => {
    expect(PAGE_SIZE).toBe(50);
    expect(totalPages(0)).toBe(1);
    expect(totalPages(1)).toBe(1);
    expect(totalPages(50)).toBe(1);
    expect(totalPages(51)).toBe(2);
    expect(totalPages(200)).toBe(4);
    expect(totalPages(201)).toBe(5);
  });
});

describe("absence chart helpers", () => {
  const today = new Date(2026, 11, 15); // 2026-12-15

  it("期間未指定は直近30日", () => {
    expect(chartRange("", "", today)).toEqual({ start: "2026-11-16", end: "2026-12-15" });
  });

  it("片側指定はもう片側を補う", () => {
    expect(chartRange("2026-12-01", "", today)).toEqual({ start: "2026-12-01", end: "2026-12-15" });
    expect(chartRange("", "2026-12-10", today)).toEqual({ start: "2026-11-11", end: "2026-12-10" });
  });

  it("終了日が未来なら今日までに丸める", () => {
    expect(chartRange("2026-12-01", "2027-01-31", today)).toEqual({ start: "2026-12-01", end: "2026-12-15" });
  });

  it("今日は日本時間で判定する", () => {
    // 2026-12-15T16:00Z は日本時間では12月16日01:00
    expect(chartRange("", "", new Date("2026-12-15T16:00:00Z")).end).toBe("2026-12-16");
  });

  it("長すぎる期間は直近92日に丸める", () => {
    expect(chartRange("2026-01-01", "2026-12-15", today)).toEqual({ start: "2026-09-15", end: "2026-12-15" });
  });

  it("記録のない日を0で埋める", () => {
    const series = fillDailySeries(
      [{ date: "2026-12-14", absence_sec: 3600, count: 1 }],
      "2026-12-13", "2026-12-15");
    expect(series).toEqual([
      { date: "2026-12-13", absence_sec: 0, count: 0 },
      { date: "2026-12-14", absence_sec: 3600, count: 1 },
      { date: "2026-12-15", absence_sec: 0, count: 0 },
    ]);
  });

  it("外出時間の短い表記", () => {
    expect(formatAbsenceHours(0)).toBe("0");
    expect(formatAbsenceHours(2700)).toBe("45分");
    expect(formatAbsenceHours(30600)).toBe("8.5時間");
  });
});
