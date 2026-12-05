import { describe, expect, it } from "vitest";
import { fileId, partRanges } from "./multipart";

describe("multipart", () => {
  it("splits a file into numbered parts", () => {
    expect(partRanges(10, 4)).toEqual([[1, 0, 4], [2, 4, 8], [3, 8, 10]]);
    expect(partRanges(8, 4)).toEqual([[1, 0, 4], [2, 4, 8]]);
  });
  it("keys resume state by name, size and mtime", () => {
    expect(fileId({ name: "a.mp4", size: 3, lastModified: 7 })).toBe("pp.mpu.a.mp4.3.7");
  });
});
