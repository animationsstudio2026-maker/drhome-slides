import { describe, expect, it } from "vitest";
import { addDays, dayKey, hhmm, weekStart, zonedToUtc } from "./time";

const LA = "America/Los_Angeles";

describe("time zone helpers", () => {
  it("converts wall time to UTC like the server", () => {
    expect(zonedToUtc("2027-06-08", "18:30", LA).toISOString()).toBe("2027-06-09T01:30:00.000Z");
    // Spring-forward gap moves to 03:00 PDT; fall-back ambiguity takes the first (PDT) one.
    expect(zonedToUtc("2027-03-14", "02:30", LA).toISOString()).toBe("2027-03-14T10:00:00.000Z");
    expect(zonedToUtc("2027-11-07", "01:30", LA).toISOString()).toBe("2027-11-07T08:30:00.000Z");
  });

  it("formats in the zone, not the browser's", () => {
    const at = new Date("2027-06-09T01:30:00Z");
    expect(dayKey(at, LA)).toBe("2027-06-08");
    expect(hhmm(at, LA)).toBe("18:30");
    expect(dayKey(at, "Europe/London")).toBe("2027-06-09");
  });

  it("does day math", () => {
    expect(addDays("2027-02-27", 2)).toBe("2027-03-01");
    expect(weekStart("2027-06-10")).toBe("2027-06-07");
    expect(weekStart("2027-06-07")).toBe("2027-06-07");
  });
});
