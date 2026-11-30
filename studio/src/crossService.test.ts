import { describe, expect, it } from "vitest";
import { fixtureSources, reviewSources } from "./crossService";

describe("cross-service evidence", () => {
  it("creates distinct synthetic faults without changing database records", async () => {
    const sources = await fixtureSources();
    const cases = sources.map(item => JSON.parse(item.source));
    expect(cases.map(item => item.scenario)).toEqual(["consistent", "missing", "stale", "orphan"]);
    expect(cases[0].documents).toEqual(cases[2].documents);
    expect(cases[1].objects).toHaveLength(1);
    expect(cases[3].objects).toHaveLength(3);
    expect(cases[2].objects.find((item: { key: string }) => item.key === "manual.txt").sha256)
      .not.toBe(cases[0].documents[0].sha256);
  });

  it("keeps original text and rejects partial or malformed reviews", async () => {
    const sources = await fixtureSources();
    const response = { restorePassed: true, healthPassed: true, rowCountPassed: true, consistent: true, passed: true, findings: [] };
    const results = await reviewSources(sources.slice(0, 1), async () => response);
    expect(results[0].source).toBe(sources[0].source);
    await expect(reviewSources(sources, async () => ({ passed: true }))).rejects.toThrow("unexpected review");
    await expect(reviewSources([], async () => response)).rejects.toThrow("1 to 8");
    await expect(reviewSources([...sources, ...sources], async () => response)).rejects.toThrow("unique");
  });
});