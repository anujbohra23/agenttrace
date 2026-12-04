"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { CheckCircle2, CircleDashed, ExternalLink, Loader2, Play, Stethoscope, XCircle, Zap } from "lucide-react";
import { api, newKey, type Agent, type ConfigVersion, type Dataset, type DatasetCase, type Diagnosis, type Execution, type Page, type Ready, type TraceDetail } from "@/lib/api";
import { isActive, useResource } from "@/lib/hooks";
import { modelFeatures, useAuth } from "@/lib/auth";
import { modelsEnabled } from "@/lib/systemStatus";
import { label, ms } from "@/lib/format";
import { cn } from "@/lib/cn";
import { Badge, Button, ButtonLink, Card, CardHeader, ErrorBox, InfoNote, PageHeader, Select, StatusBadge } from "@/components/ui";
import AnswerPanel from "@/components/AnswerPanel";
import EvaluatePanel from "@/components/EvaluatePanel";

const NODE_TEXT: Record<string, string> = {
  plan: "Interpret the question and plan searches (LLM)", search: "Search the corpus (tool → retrieval pipeline)",
  inspect: "Read passages and judge sufficiency (tool + LLM)", followup: "Optional follow-up search",
  synthesize: "Write a cited answer (LLM)", verify: "Verify every citation (deterministic)",
};

export default function PlaygroundPage() {
  const router = useRouter();
  const { me } = useAuth();
  const agents = useResource(() => api.get<Page<Agent>>("/agents"), []);
  const ready = useResource(() => api.get<Ready>("/ready"), []);
  const datasets = useResource(() => api.get<Page<Dataset>>("/datasets"), []);
  const dsId = datasets.data?.items[0]?.dataset_id;
  const cases = useResource(dsId ? () => api.get<{ cases: DatasetCase[] }>(`/datasets/${dsId}`) : null, [dsId]);
  const agent = agents.data?.items.find((a) => a.agent_id === "research_agent");

  const [question, setQuestion] = useState("Why did the Gullhaven battery fail to restart the grid during the January 2025 blackout?");
  const [strategy, setStrategy] = useState("hybrid_rerank");
  const [model, setModel] = useState("qwen2.5:7b-instruct");
  const [prompt, setPrompt] = useState("v1");
  const [followups, setFollowups] = useState("1");
  const [fault, setFault] = useState("");
  const activeCfg = useResource(() => api.get<ConfigVersion>("/agents/research_agent/active-configuration"), []);
  const ac = activeCfg.data?.config as Record<string, unknown> | undefined;
  useEffect(() => {
    if (!ac) return;
    setStrategy(String(ac.retrieval_strategy)); setModel(String(ac.model)); setPrompt(String(ac.prompt_variant));
    setFollowups(String(ac.max_followups));
  }, [ac]);
  const overrides: Record<string, unknown> = {};
  if (ac) {
    if (strategy !== ac.retrieval_strategy) overrides.retrieval_strategy = strategy;
    if (model !== ac.model) overrides.model = model;
    if (prompt !== ac.prompt_variant) overrides.prompt_variant = prompt;
    if (Number(followups) !== ac.max_followups) overrides.max_followups = Number(followups);
  }
  const [execId, setExecId] = useState<string | null>(null);
  const [startErr, setStartErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const exec = useResource(execId ? () => api.get<Execution>(`/executions/${execId}`) : null, [execId],
    { pollMs: 1000, pollWhile: (e) => isActive(e.status) });
  const traceId = exec.data?.trace_id;
  const trace = useResource(traceId ? () => api.get<TraceDetail>(`/traces/${traceId}`) : null, [traceId],
    { pollMs: 1000, pollWhile: (t) => t.trace.status === "RUNNING" });

  const llm = ready.data?.checks?.llm_provider;
  const models = llm?.models ?? [];
  const llmOk = llm?.ok;
  // P5: the research agent calls a model on every run; with model features off the run is not offered at all,
  // even when a local provider answers (connectivity is not availability).
  const modelsOn = modelsEnabled(ready.data, modelFeatures(me));

  async function start() {
    setBusy(true); setStartErr(null); setExecId(null);
    try {
      // Start from the active registry version; send only what the user changed.
      const cfg: Record<string, unknown> = ac ? { ...overrides } : { retrieval_strategy: strategy, model, prompt_variant: prompt, max_followups: Number(followups) };
      if (fault) cfg.fault = fault;
      const ex = await api.post<Execution>("/executions", { agent_id: "research_agent", input: { question }, config: cfg }, newKey("play"));
      setExecId(ex.execution_id);
    } catch (e) { setStartErr((e as Error).message); } finally { setBusy(false); }
  }

  async function diagnose() {
    if (!traceId) return;
    const d = await api.post<Diagnosis>("/diagnoses", { trace_id: traceId }, newKey("diag"));
    router.push(`/diagnoses/${d.diagnosis_id}`);
  }

  const nodeState = useMemo(() => {
    const spans = trace.data?.spans ?? [];
    const st: Record<string, { status: string; ms: number | null; count: number }> = {};
    for (const s of spans.filter((x) => x.kind === "node")) {
      const n = s.name.replace("node.", "");
      st[n] = { status: s.status, ms: (st[n]?.ms ?? 0) + (s.duration_ms ?? 0), count: (st[n]?.count ?? 0) + 1 };
    }
    return st;
  }, [trace.data]);
  const lastSpans = (trace.data?.spans ?? []).filter((s) => s.kind !== "node" && s.kind !== "agent").slice(-6).reverse();
  const status = exec.data?.status;

  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Agent playground" title="Run the research agent"
        description="The agent answers questions about a synthetic document collection on Kestrel Island's energy cooperative. It plans searches, retrieves passages, writes a cited answer with a local LLM and verifies its citations. Every step is recorded as a trace." />
      {!modelsOn && <div className="mb-4" data-testid="models-off"><InfoNote>Model features are off in this deployment, so the research agent (which calls a model at every step) can&apos;t run here. Recorded traces, evaluations and deterministic diagnoses remain available.</InfoNote></div>}
      {modelsOn && ready.data && llm && !llmOk && <div className="mb-4"><ErrorBox title="LLM provider unavailable" error={{ message: `Ollama is not reachable (${llm.error ?? "unknown error"}). Runs will fail with a provider error — history, evaluations and diagnoses remain available.` }} /></div>}
      <div className="grid gap-5 lg:grid-cols-[420px_1fr]">
        <Card className="self-start">
          <CardHeader title={agent?.name ?? "Research Agent"} subtitle={agent ? `v${agent.version} · LangGraph · ${agent.graph_nodes.length} nodes` : undefined} />
          <div className="space-y-4 px-5 py-4">
            <label className="block">
              <span className="mb-1 block text-xs font-medium text-muted">Question</span>
              <textarea value={question} onChange={(e) => setQuestion(e.target.value)} rows={3} maxLength={1000}
                className="w-full resize-y rounded-lg border border-line-2 bg-panel-2 px-3 py-2 text-sm outline-none focus:border-accent" />
            </label>
            {cases.data && (
              <Select label="…or pick a dataset question (enables correctness scoring)" value="" onChange={(v) => v && setQuestion(v)}
                options={[{ value: "", label: "Choose an evaluation question" }, ...cases.data.cases.map((c) => ({ value: c.question, label: `${c.case_key} · ${c.question.slice(0, 70)}` }))]} />
            )}
            <div className="grid grid-cols-2 gap-3">
              <Select label="Retrieval strategy" value={strategy} onChange={setStrategy} options={(agent?.retrieval_strategies ?? []).map((s) => ({ value: s.value, label: s.label }))} />
              <Select label="Model (Ollama)" value={model} onChange={setModel} options={(models.length ? models : [model]).map((m) => ({ value: m, label: m }))} />
              <Select label="Prompt variant" value={prompt} onChange={setPrompt} options={[{ value: "v1", label: "v1 · baseline" }, { value: "v2", label: "v2 · conflict-aware" }]} />
              <Select label="Follow-up searches" value={followups} onChange={setFollowups} options={[{ value: "0", label: "0 (none)" }, { value: "1", label: "up to 1" }, { value: "2", label: "up to 2" }]} />
            </div>
            {activeCfg.data && <div className="rounded-lg border border-line bg-bg/50 px-3 py-2 text-xs text-muted">
              {Object.keys(overrides).length === 0 && !fault
                ? <>Using the <Link className="text-accent hover:underline" href="/configurations">active configuration v{activeCfg.data.version}</Link>{(ac?.synthesis_instructions as string[] | undefined)?.length ? <> (synthesis instructions: {(ac?.synthesis_instructions as string[]).join(", ")})</> : null}.</>
                : <>Overriding the active configuration v{activeCfg.data.version}: {[...Object.keys(overrides), ...(fault ? ["fault"] : [])].join(", ")}. This run won&apos;t be attributed to a registry version.</>}
            </div>}
            <div>
              <Select label="Failure injection (synthetic, for diagnosis demos)" value={fault} onChange={setFault}
                options={[{ value: "", label: "None — normal run" }, ...(agent?.faults ?? []).map((f) => ({ value: f.value, label: label(f.value) }))]} />
              {fault && <p className="mt-1.5 text-xs text-accent-2"><Zap className="mr-1 inline h-3 w-3" />{agent?.faults.find((f) => f.value === fault)?.description} The trace will be labelled synthetic.</p>}
            </div>
            <Button scope="operate" onClick={start} disabled={!modelsOn || busy || question.trim().length < 3 || isActive(status)} className="w-full">
              {isActive(status) ? <><Loader2 className="h-4 w-4 animate-spin" />Running…</> : <><Play className="h-4 w-4" />Run agent</>}
            </Button>
            <ErrorBox error={startErr ? { message: startErr } : null} title="Could not start execution" />
            <InfoNote>Runs are queued in PostgreSQL and executed by a background worker, so refreshing this page never starts a duplicate. A typical run takes 20–40 s on a local 7B model.</InfoNote>
          </div>
        </Card>

        <div className="min-w-0 space-y-5">
          {!execId && <Card><div className="px-6 py-16 text-center text-sm text-muted">Configure a run and press <b className="text-fg">Run agent</b>. Progress below comes from spans as they are written to the database.</div></Card>}
          {execId && (
            <Card>
              <CardHeader title="Execution progress" subtitle={status === "PENDING" ? "Queued — waiting for the worker" : "Live from recorded spans"}
                right={<>{exec.data && <StatusBadge status={status} />}{traceId && <ButtonLink href={`/runs/${traceId}`} size="sm">Open trace <ExternalLink className="h-3 w-3" /></ButtonLink>}</>} />
              <ol className="space-y-1 px-5 py-4">
                {(agent?.graph_nodes ?? []).map((n) => {
                  const s = nodeState[n];
                  const Icon = !s ? CircleDashed : s.status === "RUNNING" ? Loader2 : s.status === "ERROR" ? XCircle : CheckCircle2;
                  return (
                    <li key={n} className={cn("flex items-center gap-3 rounded-lg px-2 py-1.5", s?.status === "RUNNING" && "bg-info/5")}>
                      <Icon className={cn("h-4 w-4", !s ? "text-faint" : s.status === "RUNNING" ? "animate-spin text-info" : s.status === "ERROR" ? "text-bad" : "text-ok")} />
                      <span className={cn("font-mono text-xs", s ? "text-fg" : "text-faint")}>{n}</span>
                      <span className="text-xs text-muted">{NODE_TEXT[n]}</span>
                      {s && s.count > 1 && <Badge>{s.count}×</Badge>}
                      <span className="ml-auto text-xs tabular-nums text-faint">{s && s.status !== "RUNNING" ? ms(s.ms) : ""}</span>
                    </li>
                  );
                })}
              </ol>
              {lastSpans.length > 0 && (
                <div className="border-t border-line px-5 py-3">
                  <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-faint">Latest operations</div>
                  <ul className="space-y-1">{lastSpans.map((s) => (
                    <li key={s.span_id} className="flex items-center gap-2 text-xs">
                      <StatusBadge status={s.status} /><span className="font-mono text-fg">{s.name}</span>
                      {s.input_tokens !== null && <span className="text-faint">{s.input_tokens}→{s.output_tokens} tok</span>}
                      <span className="ml-auto tabular-nums text-faint">{ms(s.duration_ms)}</span>
                    </li>))}
                  </ul>
                </div>
              )}
            </Card>
          )}
          {exec.data && (status === "FAILED" || status === "TIMED_OUT") && (
            <div role="alert" className="flex flex-wrap items-start gap-3 rounded-xl border border-bad/30 bg-bad/5 px-4 py-3">
              <XCircle className="mt-0.5 h-5 w-5 text-bad" />
              <div className="min-w-0 flex-1">
                <div className="font-medium text-bad">Execution {status === "TIMED_OUT" ? "timed out" : "failed"} · {label(exec.data.error_category)}</div>
                <div className="mt-0.5 break-words text-sm text-muted">{exec.data.error_message}</div>
              </div>
              <Button scope="operate" onClick={diagnose}><Stethoscope className="h-4 w-4" />Diagnose failure</Button>
            </div>
          )}
          {exec.data?.output && <AnswerPanel output={exec.data.output} />}
          {exec.data && status === "COMPLETED" && (
            <div className="grid gap-5 md:grid-cols-2">
              <EvaluatePanel executionId={exec.data.execution_id} evaluation={null} />
              <Card><CardHeader title="Next steps" />
                <div className="space-y-2 px-5 py-4 text-sm text-muted">
                  <p>Inspect every span in the <Link className="text-accent hover:underline" href={`/runs/${traceId}`}>trace view</Link>.</p>
                  <p>Something look wrong? <button className="text-accent hover:underline" onClick={diagnose}>Ask the Failure Investigator</button>.</p>
                  <p>Measure a change across the whole dataset in <Link className="text-accent hover:underline" href="/experiments">Experiments</Link>.</p>
                </div>
              </Card>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
