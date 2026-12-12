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
});
