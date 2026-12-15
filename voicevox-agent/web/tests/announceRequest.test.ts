import { describe, it, expect } from "vitest";
import { buildAnnounceBody } from "../src/announceRequest";

describe("buildAnnounceBody", () => {
  it("生成モードは prompt と検索可否を送る", () => {
    expect(buildAnnounceBody("generate", "朝の挨拶をして", "無視される", "3", true))
      .toEqual({ prompt: "朝の挨拶をして", speaker_id: 3, speed_scale: 1.0, use_search: true });
    expect(buildAnnounceBody("generate", "朝の挨拶をして", "", "", false))
      .toEqual({ prompt: "朝の挨拶をして", speaker_id: null, speed_scale: 1.0, use_search: false });
  });
  it("直接読み上げモードは text のみを送る (prompt・use_search を含めない)", () => {
    const body = buildAnnounceBody("direct", "無視される", "お風呂が沸きました。", "", true);
    expect(body).toEqual({ text: "お風呂が沸きました。", speaker_id: null, speed_scale: 1.0 });
    expect(body).not.toHaveProperty("prompt");
    expect(body).not.toHaveProperty("use_search");
  });
});
