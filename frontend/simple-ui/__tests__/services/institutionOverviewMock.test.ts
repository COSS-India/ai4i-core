import { buildInstitutionOverviewMock } from "../../src/services/mocks/institutionOverviewMock";
import { figureTrend, quotaStatus } from "../../src/utils/institutionOverviewModel";

// 17 Dec 2026, 14:20 IST
const NOW = Date.parse("2026-12-17T08:50:00.000Z");
const sum = (points: { value: number }[]) => points.reduce((a, p) => a + p.value, 0);

describe("institution overview mock", () => {
  it.each([
    [{ key: "today" as const }, "1h", 15],
    [{ key: "yesterday" as const }, "1h", 24],
    [{ key: "last_7_days" as const }, "1d", 7],
    [{ key: "custom" as const, range: { from: "2026-09-01", to: "2026-12-17" } }, "1w", 16],
  ])("keeps totals, outcomes, served breakdown and chart consistent for %o", (period, step, buckets) => {
    const d = buildInstitutionOverviewMock("t1", period, NOW);
    const { total, successful, failed, fallback } = d.requests;
    expect(successful.value + failed.value).toBe(total.value);
    expect(d.served.successfulOnPrimary + d.served.successfulAfterFallback).toBe(successful.value);
    expect(d.served.failedOnPrimary + d.served.failedAfterFallback).toBe(failed.value);
    expect(d.served.successfulAfterFallback + d.served.failedAfterFallback).toBe(fallback.value);
    expect(d.requestVolume.step).toBe(step);
    const [ok, bad] = d.requestVolume.series;
    expect(ok.points).toHaveLength(buckets);
    expect(sum(ok.points)).toBe(successful.value);
    expect(sum(bad.points)).toBe(failed.value);
    expect(total.previous).not.toBeNull();
  });

  it("is deterministic and bills the current month", () => {
    const a = buildInstitutionOverviewMock("t1", { key: "last_7_days" }, NOW);
    const b = buildInstitutionOverviewMock("t1", { key: "last_7_days" }, NOW);
    expect(a.requests).toEqual(b.requests);
    expect(a.quota.monthStart).toBe("2026-12-01");
    expect(a.quota.resetsOn).toBe("2027-01-01");
  });
});

describe("institution overview model", () => {
  it("describes the change against the previous period", () => {
    const fmt = String;
    expect(figureTrend({ value: 120, previous: 100 }, fmt)).toEqual({ text: "↑ 20%", direction: 1, previous: "Prev 100" });
    expect(figureTrend({ value: 5, previous: 0 }, fmt).text).toBe("New activity");
    expect(figureTrend({ value: 5, previous: 5 }, fmt).text).toBe("No change");
    expect(figureTrend({ value: 5, previous: null }, fmt).previous).toBeNull();
  });

  it("classifies quota use against the nearing threshold", () => {
    const q = (used: number) => ({ taskType: "LLM", unit: "tokens", quota: 100, used });
    expect(quotaStatus(q(0), 80)).toBe("unused");
    expect(quotaStatus(q(79), 80)).toBe("within");
    expect(quotaStatus(q(80), 80)).toBe("nearing");
    expect(quotaStatus(q(100), 80)).toBe("exhausted");
  });
});
