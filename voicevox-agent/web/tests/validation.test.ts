import { describe, it, expect } from "vitest";
import { validateMac, validateName, normalizeMac } from "../src/devices";

describe("validateMac", () => {
  it("コロン区切りを受け付ける", () => {
    expect(validateMac("AA:BB:CC:DD:EE:FF")).toBeNull();
    expect(validateMac("aa:bb:cc:dd:ee:ff")).toBeNull();
  });
  it("ハイフン区切りと区切りなしを受け付ける", () => {
    expect(validateMac("AA-BB-CC-DD-EE-FF")).toBeNull();
    expect(validateMac("AABBCCDDEEFF")).toBeNull();
  });
  it("空入力をエラーにする", () => {
    expect(validateMac("")).not.toBeNull();
    expect(validateMac("   ")).not.toBeNull();
  });
  it("桁数不足・不正文字・区切り混在をエラーにする", () => {
    expect(validateMac("AA:BB:CC:DD:EE")).not.toBeNull();
    expect(validateMac("AA:BB:CC:DD:EE:FF:00")).not.toBeNull();
    expect(validateMac("GG:BB:CC:DD:EE:FF")).not.toBeNull();
    expect(validateMac("AA:BB-CC:DD-EE:FF")).not.toBeNull();
  });
});

describe("normalizeMac", () => {
  it("小文字コロン区切りに正規化する", () => {
    expect(normalizeMac("AA-BB-CC-DD-EE-FF")).toBe("aa:bb:cc:dd:ee:ff");
    expect(normalizeMac("AABBCCDDEEFF")).toBe("aa:bb:cc:dd:ee:ff");
    expect(normalizeMac("Aa:Bb:Cc:Dd:Ee:Ff")).toBe("aa:bb:cc:dd:ee:ff");
  });
});

describe("validateName", () => {
  it("通常の氏名を受け付ける", () => {
    expect(validateName("山田太郎")).toBeNull();
    expect(validateName(" あ ")).toBeNull();
  });
  it("空と51文字以上をエラーにする", () => {
    expect(validateName("")).not.toBeNull();
    expect(validateName("   ")).not.toBeNull();
    expect(validateName("あ".repeat(51))).not.toBeNull();
    expect(validateName("あ".repeat(50))).toBeNull();
  });
});
