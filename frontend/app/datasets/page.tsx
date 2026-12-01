"use client";

// E2: versioned evaluation datasets. Operators create datasets and upload JSONL versions; everyone with read access
// can browse them. A version never changes: identical content returns the existing version, anything else is new.

import Link from "next/link";
import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Database, Upload } from "lucide-react";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, PageHeader, Skeleton } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { datasetsApi, shortHash, type Dataset, type DatasetVersion } from "@/lib/datasets";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

const input = "mt-1 block h-9 rounded-md border border-line-2 bg-bg px-2 text-sm";

function CreateDataset({ onCreated }: { onCreated: (d: Dataset) => void }) {
  const [name, setName] = useState("");
  const [agent, setAgent] = useState("");
  const [source, setSource] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Card>
      <CardHeader title="New dataset" subtitle="A dataset belongs to one agent and one source; only runner keys bound to that source can read it." />
      <form className="flex flex-wrap items-end gap-3 px-4 pb-4" onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true); setError(null);
        try { onCreated(await datasetsApi.create({ name, agent_id: agent, source, description: description || undefined })); setName(""); }
        catch (err) { setError(err as ApiError); } finally { setBusy(false); }
      }}>
        <label className="text-xs text-muted">Name<input aria-label="Dataset name" value={name} onChange={(e) => setName(e.target.value)} className={`${input} w-48`} placeholder="support-regression" /></label>
        <label className="text-xs text-muted">Agent id<input aria-label="Dataset agent" value={agent} onChange={(e) => setAgent(e.target.value)} className={`${input} w-48`} /></label>
        <label className="text-xs text-muted">Source<input aria-label="Dataset source" value={source} onChange={(e) => setSource(e.target.value)} className={`${input} w-48`} /></label>
        <label className="text-xs text-muted">Description<input aria-label="Dataset description" value={description} onChange={(e) => setDescription(e.target.value)} className={`${input} w-64`} /></label>
        <Button type="submit" scope="operate" disabled={busy || !name || !agent || !source}><Database className="h-4 w-4" />Create</Button>
      </form>
      {error && <div className="px-4 pb-4"><ErrorBox error={error} title="Dataset not created" /></div>}
    </Card>
  );
}

function UploadVersion({ dataset, onUploaded }: { dataset: Dataset; onUploaded: (v: DatasetVersion) => void }) {
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const [result, setResult] = useState<DatasetVersion | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const details = (error?.details as { line?: number; error: string }[] | undefined) ?? [];
  return (
    <Card>
      <CardHeader title="Upload a version" subtitle="JSONL, one case per line: {id, input, expected?, tool_modes?, fixtures?, note?}. Tool mode 'live' is refused." />
      <div className="space-y-2 px-4 pb-4">
        <input type="file" accept=".jsonl,.json,application/x-ndjson" aria-label="Cases file"
               onChange={async (e) => { const f = e.target.files?.[0]; if (f) setText(await f.text()); }} className="text-sm" />
        <textarea aria-label="Cases JSONL" value={text} onChange={(e) => setText(e.target.value)} rows={6}
                  className="block w-full rounded-md border border-line-2 bg-bg p-2 font-mono text-xs" placeholder='{"id": "c1", "input": {"question": "…"}}' />
        <div className="flex items-end gap-3">
          <label className="text-xs text-muted">Note<input aria-label="Version note" value={note} onChange={(e) => setNote(e.target.value)} className={`${input} w-80`} /></label>
          <Button scope="operate" disabled={busy || !text.trim()} onClick={async () => {
            setBusy(true); setError(null); setResult(null);
            try { const v = await datasetsApi.upload(dataset.id, text, note); setResult(v); onUploaded(v); }
            catch (err) { setError(err as ApiError); } finally { setBusy(false); }
          }}><Upload className="h-4 w-4" />Upload</Button>
        </div>
        {result && <p data-testid="upload-result" className="text-sm">{result.created
          ? <>Created version <b>v{result.version}</b> ({result.case_count} cases, <code>{shortHash(result.content_hash)}</code>).</>
          : <>Identical to existing version <b>v{result.version}</b>; nothing changed.</>}</p>}
        {error && <ErrorBox error={error} title="Version not created" />}
        {details.length > 0 && <ul className="list-disc pl-5 text-xs text-bad">{details.map((d, i) => <li key={i}>{d.line ? `line ${d.line}: ` : ""}{d.error}</li>)}</ul>}
      </div>
    </Card>
  );
}

function DatasetDetail({ id }: { id: string }) {
  const d = useResource(() => datasetsApi.get(id), [id]);
  const versions = useResource(() => datasetsApi.versions(id), [id]);
  const [shown, setShown] = useState<number | null>(null);
  const version = useResource(() => (shown ? datasetsApi.version(id, shown) : Promise.resolve(null)), [id, shown]);
  if (d.error) return <ErrorBox error={d.error} />;
  if (!d.data) return <Skeleton className="h-40" />;
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title={d.data.name} subtitle={d.data.description ?? undefined}
                    right={<span className="flex items-center gap-3 text-xs text-muted">agent <code>{d.data.agent_id}</code> · source <code>{d.data.source}</code>
                      <Link className="underline" href={`/agent-evaluations?dataset=${d.data.id}`} data-testid="dataset-evaluations">Evaluations</Link></span>} />
        <div className="px-4 pb-4">
          {!versions.data ? <Skeleton className="h-16" /> : versions.data.items.length === 0 ? <p className="text-sm text-muted">No versions yet.</p> : (
            <table className="w-full text-sm" data-testid="versions-table">
              <thead><tr className="text-left text-xs text-faint"><th className="py-2">Version</th><th>Cases</th><th>Content hash</th><th>Note</th><th>Created</th><th /></tr></thead>
              <tbody>{versions.data.items.map((v) => (
                <tr key={v.id} className="border-t border-line">
                  <td className="py-1.5"><Badge>v{v.version}</Badge></td><td>{v.case_count}</td>
                  <td className="font-mono text-xs" title={v.content_hash}>{shortHash(v.content_hash)}</td>
                  <td className="text-xs text-muted">{v.note}</td><td className="text-xs text-muted">{ago(v.created_at)} · {v.created_by}</td>
                  <td className="text-right"><Button size="sm" variant="ghost" onClick={() => setShown(v.version)}>View cases</Button></td>
                </tr>))}</tbody>
            </table>)}
        </div>
      </Card>
      <UploadVersion dataset={d.data} onUploaded={() => { versions.reload(); d.reload(); }} />
      {version.data && (
        <Card>
          <CardHeader title={`v${version.data.version} cases`} subtitle={`${version.data.case_count} cases · immutable`} />
          <div className="max-h-96 overflow-auto px-4 pb-4"><pre data-testid="cases-view" className="font-mono text-[11px]">
            {(version.data.cases ?? []).slice(0, 200).map((c) => JSON.stringify(c)).join("\n")}</pre></div>
        </Card>)}
    </div>
  );
}

function Datasets() {
  const params = useSearchParams();
  const router = useRouter();
  const selected = params.get("id");
  const list = useResource(() => datasetsApi.list(), []);
  return (
    <>
      <PageHeader title="Datasets" description="Versioned evaluation cases for external agents. Versions are immutable and content-hashed; runners record which version they ran." />
      <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
        <div className="space-y-4">
          <Card>
            <CardHeader title="Datasets" />
            <div className="px-2 pb-2">
              {list.error ? <ErrorBox error={list.error} /> : !list.data ? <Skeleton className="h-24" /> : list.data.items.length === 0
                ? <Empty title="No datasets yet">A dataset holds the cases your agent is evaluated on. See{" "}
                  <a className="underline" href="/onboarding">Get started</a> for an example JSONL file.</Empty> : list.data.items.map((d) => (
                  <button key={d.id} type="button" onClick={() => router.push(`/datasets?id=${d.id}`)} data-testid={`dataset-${d.name}`}
                          className={`block w-full rounded-md px-2 py-2 text-left text-sm hover:bg-panel-2 ${selected === d.id ? "bg-panel-2" : ""}`}>
                    <div className="font-medium">{d.name}</div>
                    <div className="text-xs text-faint">{d.agent_id} · {d.latest_version ? `v${d.latest_version.version}, ${d.latest_version.case_count} cases` : "no versions"}</div>
                  </button>))}
            </div>
          </Card>
        </div>
        <div className="space-y-4">
          <CreateDataset onCreated={(d) => { list.reload(); router.push(`/datasets?id=${d.id}`); }} />
          {selected && <DatasetDetail id={selected} />}
        </div>
      </div>
    </>
  );
}

export default function DatasetsPage() {
  return <Suspense fallback={null}><Datasets /></Suspense>;
}
