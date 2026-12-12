import { describe, it, expect } from "vitest";
import { TOPICS, topicById } from "../src/topics";

describe("TOPICS", () => {
  it("8件のプリセットがあり id が一意", () => {
    expect(TOPICS).toHaveLength(8);
    expect(new Set(TOPICS.map(t => t.id)).size).toBe(8);
  });
  it("全プリセットにラベルと空でないプロンプトがある", () => {
    for (const t of TOPICS) {
      expect(t.label.length).toBeGreaterThan(0);
      expect(t.prompt.trim().length).toBeGreaterThan(0);
    }
  });
  it("topicById で取得でき、未知の id は undefined", () => {
    expect(topicById(TOPICS[0].id)?.id).toBe(TOPICS[0].id);
    expect(topicById("no-such-topic")).toBeUndefined();
    expect(topicById(null)).toBeUndefined();
  });
});
