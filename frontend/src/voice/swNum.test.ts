import { describe, expect, it } from "vitest";
import { swNum } from "./swNum";

describe("swNum", () => {
  it("translates the numbers used by the voice triggers", () => {
    expect(swNum(0)).toBe("sifuri");
    expect(swNum(7)).toBe("saba");
    expect(swNum(10)).toBe("kumi");
    expect(swNum(15)).toBe("kumi na tano");
    expect(swNum(40)).toBe("arobaini");
    expect(swNum(99)).toBe("tisini na tisa");
    expect(swNum(100)).toBe("mia moja");
    expect(swNum(123)).toBe("mia moja na ishirini na tatu");
  });
});