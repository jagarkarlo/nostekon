import { describe, expect, it } from "vitest";
import { fixtureSources, reviewSources } from "./crossService";

describe("cross-service evidence", () => {
  it("creates distinct synthetic faults without changing database records", async () => {
    const sources = await fixtureSources();
    const cases = sources.map(item => JSON.parse(item.source));
    expect(cases.map(item => item.scenario)).toEqual(["consistent", "missing", "stale", "orphan", "outdated", "skew"]);
    expect(cases[0].documents).toEqual(cases[2].documents);
    expect(cases[1].objects).toHaveLength(1);
    expect(cases[3].objects).toHaveLength(3);
    expect(cases[2].objects.find((item: { key: string }) => item.key === "manual.txt").sha256)
      .not.toBe(cases[0].documents[0].sha256);
    expect(cases[5].expectedDocuments).toBe(3);
    expect(cases[5].documents).toHaveLength(2);
    expect(cases[5].objects.map((item: { key: string }) => item.key)).toEqual(["invoice.txt", "manual.txt", "receipt.txt"]);
  });

  it("restores an outdated pair that agrees across stores but trails acknowledgements", async () => {
    const outdated = JSON.parse((await fixtureSources())[4].source);
    const manual = outdated.documents.find((item: { key: string }) => item.key === "manual.txt");
    expect(outdated.objects.find((item: { key: string }) => item.key === "manual.txt").sha256).toBe(manual.sha256);
    const revisions = outdated.freshness.acknowledged.filter((item: { key: string }) => item.key === "manual.txt");
    expect(revisions[0].sha256).toBe(manual.sha256);
    expect(revisions.at(-1).sha256).not.toBe(manual.sha256);
  });

  it("keeps original text and rejects partial or malformed reviews", async () => {
    const sources = await fixtureSources();
    const response = { restorePassed: true, healthPassed: true, rowCountPassed: true, consistent: true, freshnessChecked: true, fresh: true, passed: true, findings: [], freshnessFindings: [] };
    const results = await reviewSources(sources.slice(0, 1), async () => response);
    expect(results[0].source).toBe(sources[0].source);
    await expect(reviewSources(sources, async () => ({ passed: true }))).rejects.toThrow("unexpected review");
    await expect(reviewSources(sources.slice(0, 1), async () => ({ ...response, freshnessFindings: undefined }))).rejects.toThrow("unexpected review");
    await expect(reviewSources(sources.slice(0, 1), async () => ({ ...response, rpo: { seconds: "bad" } }))).rejects.toThrow("unexpected review");
    const withRpo = await reviewSources(sources.slice(0, 1), async () => ({ ...response, rpo: { seconds: 0, acknowledged: 3, recovered: 3, lost: 0, holes: 0, consistent: true, recoveryPoint: "2026-11-30T10:05:00Z", firstLostAt: null, resolutionSeconds: null } }));
    expect(withRpo[0].review.rpo?.recovered).toBe(3);
    await expect(reviewSources([], async () => response)).rejects.toThrow("1 to 8");
    await expect(reviewSources([...sources.slice(0, 2), ...sources.slice(0, 2)], async () => response)).rejects.toThrow("unique");
  });
});