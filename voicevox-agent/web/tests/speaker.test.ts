import { describe, it, expect } from "vitest";
import { speakerIdFromSelection } from "../src/speaker";

describe("speakerIdFromSelection", () => {
  it("空欄はランダム (null)", () => {
    expect(speakerIdFromSelection("")).toBeNull();
  });
  it("数値文字列はその ID", () => {
    expect(speakerIdFromSelection("3")).toBe(3);
    expect(speakerIdFromSelection("2")).toBe(2);
  });
  it("非数値・小数・負数はランダム扱い (NaNを送らない)", () => {
    expect(speakerIdFromSelection("abc")).toBeNull();
    expect(speakerIdFromSelection("1.5")).toBeNull();
    expect(speakerIdFromSelection("-1")).toBeNull();
    expect(speakerIdFromSelection(" 3")).toBeNull();
  });
});
