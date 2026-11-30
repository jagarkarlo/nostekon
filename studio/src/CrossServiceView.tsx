import { ArrowRight, CheckCircle2, CircleDashed, Clock, Database, Download, FileCheck2, FlaskConical, HardDrive, LoaderCircle, RefreshCw, Upload, XCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { strToU8, zipSync } from "fflate";
import { request } from "./api";
import { fixtureSources, reviewSources } from "./crossService";
import type { ReviewedCase, Source } from "./crossService";

function Verdict({ passed }: { passed: boolean }) {
  return <span className={`cross-verdict ${passed ? "ok" : "bad"}`}>{passed ? <CheckCircle2 size={15} /> : <XCircle size={15} />}{passed ? "Pass" : "Fail"}</span>;
}

function FreshnessVerdict({ review }: { review: ReviewedCase["review"] }) {
  if (!review.freshnessChecked) return <span className="cross-verdict unchecked"><CircleDashed size={15} />Not checked</span>;
  return <Verdict passed={review.fresh} />;
}

const formatRpoSeconds = (seconds: number) => `${Number.isInteger(seconds) ? seconds : seconds.toFixed(2).replace(/\.?0+$/, "")}s`;

function RpoVerdict({ rpo }: { rpo: ReviewedCase["review"]["rpo"] }) {
  if (!rpo) return <span className="cross-verdict unchecked"><CircleDashed size={15} />Not measured</span>;
  if (rpo.lost === 0 && rpo.holes === 0) return <span className="cross-verdict ok"><CheckCircle2 size={15} />0s</span>;
  const suffix = rpo.holes > 0 ? ` · ${rpo.holes} ${rpo.holes === 1 ? "hole" : "holes"}` : ` · ${rpo.lost} lost`;
  return <span className="cross-verdict bad"><XCircle size={15} />{formatRpoSeconds(rpo.seconds)}{suffix}</span>;
}

function download(bytes: Uint8Array, name: string, type: string) {
  const link = document.createElement("a");
  const buffer = new Uint8Array(bytes).buffer;
  link.href = URL.createObjectURL(new Blob([buffer], { type }));
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function CrossServiceView({ onReachability }: { onReachability: (online: boolean) => void }) {
  const [cases, setCases] = useState<ReviewedCase[]>([]);
  const [selected, setSelected] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [origin, setOrigin] = useState<"fixture" | "import">("fixture");
  const input = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController | null>(null);
  const generation = useRef(0);
  useEffect(() => () => { generation.current++; controller.current?.abort(); }, []);

  async function load(sources: () => Promise<Source[]>, kind: "fixture" | "import") {
    const current = ++generation.current;
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setBusy(true); setError(""); setCases([]); setSelected(0); setOrigin(kind);
    try {
      const result = await reviewSources(await sources(), async source => {
        let response: Response;
        try {
          response = await request("/api/v1/cross-service/review", source, AbortSignal.any([abort.signal, AbortSignal.timeout(10000)]));
          if (current === generation.current) onReachability(true);
        } catch (reason) {
          if (current === generation.current && !abort.signal.aborted) onReachability(false);
          throw reason;
        }
        const body = await response.json();
        if (!response.ok) throw new Error(Array.isArray(body.errors) ? body.errors.join("; ") : `Review failed (HTTP ${response.status}).`);
        return body;
      });
      if (current === generation.current) setCases(result);
    } catch (reason) {
      if (current === generation.current) setError(reason instanceof Error ? reason.message : "Could not review evidence.");
    } finally { if (current === generation.current) setBusy(false); }
  }

  const active = cases[selected];
  const keys = active ? [...new Set([...active.evidence.documents.map(item => item.key), ...active.evidence.objects.map(item => item.key)])] : [];
  const latestAcknowledged = (key: string) => {
    const contract = active?.evidence.freshness;
    if (!contract) return undefined;
    const target = Date.parse(contract.recoveryTarget);
    return contract.acknowledged.filter(item => item.key === key && Date.parse(item.acknowledgedAt) <= target)
      .sort((left, right) => Date.parse(right.acknowledgedAt) - Date.parse(left.acknowledgedAt))[0];
  };
  const findings = active ? [...active.review.findings, ...active.review.freshnessFindings] : [];
  return <main className="run-library cross-workspace">
    <header className="library-heading">
      <div><p className="workspace-label"><FlaskConical size={14} /> Cross-service experiment</p><h1>Recovery consistency</h1></div>
      <div className="library-actions">
        <button className="primary" type="button" disabled={busy} onClick={() => void load(fixtureSources, "fixture")}><FlaskConical size={15} /> Run fixtures</button>
        <button className="tool" type="button" disabled={busy} onClick={() => input.current?.click()}><Upload size={15} /> Import evidence</button>
        <button className="icon-button" type="button" title="Re-evaluate originals" aria-label="Re-evaluate originals" disabled={busy || !cases.length} onClick={() => void load(async () => cases, origin)}><RefreshCw size={16} /></button>
        <button className="icon-button" type="button" title="Export original evidence ZIP" aria-label="Export original evidence ZIP" disabled={busy || !cases.length} onClick={() => download(zipSync(Object.fromEntries(cases.map((item, index) => [`evidence-${index + 1}.json`, strToU8(item.source)])), { level: 0 }), "cross-service-originals.zip", "application/zip")}><Download size={16} /></button>
      </div>
    </header>
    <input ref={input} data-testid="cross-evidence-input" type="file" multiple accept=".json,application/json" hidden onChange={event => {
      const files = Array.from(event.target.files ?? []);
      event.target.value = "";
      if (files.length) void load(async () => {
        if (files.length > 8 || files.some(file => file.size > 1024 * 1024)) throw new Error("Import at most 8 files, each at most 1 MiB.");
        return Promise.all(files.map(async file => ({ name: file.name, source: new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer()) })));
      }, "import");
    }} />
    <div className="cross-topology" aria-label="Recovery dependencies">
      <div><Database size={24} /><strong>PostgreSQL</strong><span>Document records</span></div>
      <ArrowRight className="cross-arrow" size={20} aria-hidden="true" />
      <div><FileCheck2 size={24} /><strong>Document contract</strong><span>Reference + SHA-256 + size</span></div>
      <ArrowRight className="cross-arrow" size={20} aria-hidden="true" />
      <div><HardDrive size={24} /><strong>Object store</strong><span>Restored object observations</span></div>
      <ArrowRight className="cross-arrow" size={20} aria-hidden="true" />
      <div><Clock size={24} /><strong>Acknowledgements</strong><span>External revision record</span></div>
    </div>
    <div className="cross-status" role="status">
      {busy ? <><LoaderCircle size={16} className="spin" /> Evaluating original evidence</> : cases.length ? <><span>{cases.length} cases reviewed</span><strong>{cases.filter(item => !item.review.passed).length} failed</strong><span>{origin === "fixture" ? "Synthetic fixtures; no Docker execution" : "Imported observations; capture not authenticated"}</span></> : <span>No evidence evaluated</span>}
    </div>
    {error && <p className="profile-problem" role="alert"><XCircle size={16} />{error}</p>}
    {!!cases.length && <>
      <table className="cross-matrix" aria-label="Recovery check matrix">
        <thead><tr><th>Case</th><th>Restore</th><th>Health</th><th>Row count</th><th>Cross-service</th><th>Freshness</th><th>Exact RPO</th></tr></thead>
        <tbody>{cases.map((item, index) => <tr key={item.name} data-selected={selected === index}>
          <th scope="row"><button type="button" className="cross-case" aria-pressed={selected === index} onClick={() => setSelected(index)}>{item.evidence.scenario}</button></th>
          <td data-label="Restore"><Verdict passed={item.review.restorePassed} /></td>
          <td data-label="Health"><Verdict passed={item.review.healthPassed} /></td>
          <td data-label="Row count"><Verdict passed={item.review.rowCountPassed} /></td>
          <td data-label="Cross-service"><Verdict passed={item.review.consistent} /></td>
          <td data-label="Freshness"><FreshnessVerdict review={item.review} /></td>
          <td data-label="Exact RPO"><RpoVerdict rpo={item.review.rpo} /></td>
        </tr>)}</tbody>
      </table>
      {active && <section className="cross-detail" aria-label="Selected recovery case">
        <header><h2>{active.evidence.scenario}</h2><Verdict passed={active.review.passed} /><span>{active.evidence.documents.length} records / {active.evidence.objects.length} objects</span></header>
        {active.evidence.freshness ? <p className="cross-target"><Clock size={15} /><span>Recovery target <code>{active.evidence.freshness.recoveryTarget}</code></span><span>{active.evidence.freshness.acknowledged.length} acknowledged revisions</span></p>
          : <p className="cross-target"><CircleDashed size={15} />No acknowledgement record supplied; an outdated but mutually consistent restore cannot be detected.</p>}
        {active.review.rpo && <p className="cross-target">
          <span>Exact cross-store RPO <code>{formatRpoSeconds(active.review.rpo.seconds)}</code></span>
          <span>{active.review.rpo.recovered}/{active.review.rpo.acknowledged} acknowledged revisions jointly recovered</span>
          <span>{active.review.rpo.holes} point-in-time {active.review.rpo.holes === 1 ? "hole" : "holes"}</span>
        </p>}
        {findings.length ? <ul className="cross-findings">{findings.map((finding, index) => <li key={index}><XCircle size={16} /><div><strong>{finding.key}</strong><code>{finding.code}</code><p>{finding.detail}</p></div></li>)}</ul> : <p className="ok">No cross-service or freshness findings in the supplied observations.</p>}
        <div className="cross-objects">{keys.map(key => {
          const record = active.evidence.documents.find(item => item.key === key);
          const object = active.evidence.objects.find(item => item.key === key);
          const acknowledged = latestAcknowledged(key);
          const matches = !!record && !!object && record.sha256 === object.sha256 && record.bytes === object.bytes
            && (!acknowledged || (acknowledged.sha256 === record.sha256 && acknowledged.bytes === record.bytes));
          return <details key={key}><summary><span>{key}</span><Verdict passed={matches} /></summary><dl>
            <dt>Database digest</dt><dd><code>{record?.sha256 ?? "No document record"}</code></dd>
            <dt>Object digest</dt><dd><code>{object?.sha256 ?? "Object missing"}</code></dd>
            {active.evidence.freshness && <><dt>Latest acknowledged digest</dt><dd><code>{acknowledged?.sha256 ?? "Not acknowledged by target"}</code></dd></>}
            <dt>Expected / observed bytes</dt><dd>{record?.bytes ?? "absent"} / {object?.bytes ?? "absent"}</dd>
          </dl></details>;
        })}</div>
      </section>}
    </>}
  </main>;
}