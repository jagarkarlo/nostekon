export interface StoredObject { key: string; sha256: string; bytes: number }
export interface Acknowledgement extends StoredObject { acknowledgedAt: string }
export interface Evidence {
  version: number; scenario: string; expectedDocuments: number;
  databaseHealthy: boolean; objectStoreHealthy: boolean; databaseRestored: boolean; objectsRestored: boolean;
  documents: (StoredObject & { id: number })[]; objects: StoredObject[];
  freshness?: { recoveryTarget: string; acknowledged: Acknowledgement[] };
}
export interface Finding { code: string; key: string; detail: string }
export interface Review {
  restorePassed: boolean; healthPassed: boolean; rowCountPassed: boolean; consistent: boolean;
  freshnessChecked: boolean; fresh: boolean; passed: boolean;
  findings: Finding[]; freshnessFindings: Finding[];
}
export interface Source { name: string; source: string }
export interface ReviewedCase extends Source { evidence: Evidence; review: Review }

export async function fixtureSources(): Promise<Source[]> {
  const describe = async (key: string, content: string): Promise<StoredObject> => {
    const bytes = new TextEncoder().encode(content);
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    return { key, bytes: bytes.length, sha256: Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("") };
  };
  const manual = await describe("manual.txt", "Nostekon manual revision 2.\n");
  const invoice = await describe("invoice.txt", "Synthetic invoice INV-002: 42 EUR.\n");
  const early = await describe("manual.txt", "Nostekon manual revision 1.\n");
  const orphan = await describe("unreferenced.txt", "Synthetic unreferenced attachment.\n");
  const documents = [{ id: 1, ...manual }, { id: 2, ...invoice }];
  const freshness = { recoveryTarget: "2026-11-30T10:10:00.000000Z", acknowledged: [
    { ...early, acknowledgedAt: "2026-11-30T10:00:00.000000Z" },
    { ...invoice, acknowledgedAt: "2026-11-30T10:00:05.000000Z" },
    { ...manual, acknowledgedAt: "2026-11-30T10:05:00.000000Z" },
  ] };
  const cases: Record<string, [Evidence["documents"], StoredObject[]]> = {
    consistent: [documents, [invoice, manual]], missing: [documents, [manual]], stale: [documents, [invoice, early]],
    orphan: [documents, [invoice, manual, orphan]], outdated: [[{ id: 1, ...early }, { id: 2, ...invoice }], [invoice, early]],
  };
  return Object.entries(cases)
    .map(([scenario, [rows, objects]]) => ({ name: `${scenario}.json`, source: JSON.stringify({ version: 1, scenario, expectedDocuments: 2,
      databaseHealthy: true, objectStoreHealthy: true, databaseRestored: true, objectsRestored: true, documents: rows, objects, freshness }, null, 2) + "\n" }));
}

const isFindings = (value: unknown) => Array.isArray(value) && value.length <= 2000 && value.every(item => item && typeof item === "object"
  && ["code", "key", "detail"].every(key => typeof (item as Record<string, unknown>)[key] === "string"));

function isReview(value: unknown): value is Review {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return ["restorePassed", "healthPassed", "rowCountPassed", "consistent", "freshnessChecked", "fresh", "passed"].every(key => typeof record[key] === "boolean")
    && isFindings(record.findings) && isFindings(record.freshnessFindings);
}

export async function reviewSources(sources: Source[], evaluate: (source: string) => Promise<unknown>): Promise<ReviewedCase[]> {
  if (sources.length < 1 || sources.length > 8) throw new Error("Import 1 to 8 individual evidence files.");
  if (new Set(sources.map(item => item.name)).size !== sources.length) throw new Error("Evidence filenames must be unique.");
  const results: ReviewedCase[] = [];
  for (const item of sources) {
    if (new TextEncoder().encode(item.source).length > 1024 * 1024) throw new Error("Each evidence file must be at most 1 MiB.");
    const review = await evaluate(item.source);
    if (!isReview(review)) throw new Error("The engine returned an unexpected review.");
    const evidence = JSON.parse(item.source) as Evidence;
    if (!evidence || typeof evidence.scenario !== "string" || !Array.isArray(evidence.documents) || !Array.isArray(evidence.objects)) throw new Error("Invalid evidence structure.");
    results.push({ ...item, evidence, review });
  }
  return results;
}