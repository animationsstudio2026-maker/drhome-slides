import { describe, expect, it } from "vitest";
import { parseTags, renderCaption } from "./captions";

describe("captions", () => {
  it("parses hashtags from free text", () => {
    expect(parseTags("#shorts, money  #Tips")).toEqual(["shorts", "money", "Tips"]);
  });

  it("appends hashtags that are not already in the caption", () => {
    expect(renderCaption("Save first #money", ["money", "shorts"])).toBe("Save first #money\n\n#shorts");
    expect(renderCaption("", ["a"])).toBe("#a");
    expect(renderCaption("x", [])).toBe("x");
  });
});
