"use client";

// P1: a guided path from "nothing connected" to a first evaluation, diagnosis and improvement for one external agent.
// The checklist comes from the server (what it has actually received for this agent and source); the commands are
// for the developer's own environment: AgentTrace runs none of their code and never shows an existing key.

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, PageHeader } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { commands, ID_RE, INTEGRATIONS, onboardingApi, type Integration, type OnboardingStatus } from "@/lib/onboarding";

function Code({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="relative">
      <pre className="overflow-x-auto rounded border border-line bg-bg p-2 pr-16 text-xs" aria-label={label}>{text}</pre>
      <button type="button" className="absolute right-2 top-2 rounded border border-line px-1.5 text-[11px] text-muted hover:text-fg"
        onClick={async () => { try { await navigator.clipboard.writeText(text); setCopied(true); } catch { setCopied(false); } }}>
        {copied ? "copied" : "copy"}</button>
    </div>);
}

function Step({ n, title, done, children }: { n: number; title: string; done?: boolean; children: React.ReactNode }) {
  return (
    <Card data-testid={`step-${n}`}>
      <CardHeader title={`${n}. ${title}`} right={done === undefined ? undefined : done
        ? <Badge tone="ok">done</Badge> : <Badge tone="warn">to do</Badge>} />
      <div className="space-y-3 px-4 pb-4 text-sm">{children}</div>
    </Card>);
}

export function Onboarding() {
  const params = useSearchParams();
  const router = useRouter();
  const auth = useAuth();
  const [agent, setAgent] = useState(params.get("agent") ?? "");
  const [source, setSource] = useState(params.get("source") ?? "");
  const [endpoint, setEndpoint] = useState("http://127.0.0.1:8000");
  const [integration, setIntegration] = useState<Integration>("python");
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [checking, setChecking] = useState(false);
  const valid = ID_RE.test(agent) && ID_RE.test(source);
  const safeEndpoint = /^https?:\/\/[A-Za-z0-9.:[\]-]+(\/[A-Za-z0-9._~/-]*)?$/.test(endpoint) ? endpoint : "<endpoint>";
  const cmd = valid ? commands(agent, source, safeEndpoint, integration) : null;
  const oidc = auth.me?.mode === "oidc";
  const step = (k: string) => status?.steps.find((s) => s.key === k);

  const check = async () => {
    if (!valid) return;
    setChecking(true); setError(null);
    try {
      setStatus(await onboardingApi.status(agent, source));
      router.replace(`/onboarding?agent=${encodeURIComponent(agent)}&source=${encodeURIComponent(source)}`);
    } catch (e) { setError(e as ApiError); setStatus(null); } finally { setChecking(false); }
  };

  return (
    <div className="space-y-4" data-testid="onboarding">
      <PageHeader title="Get started" description="Connect an external agent: credentials, a first trace, a dataset and a first evaluation, then diagnosis and improvement. Your agent keeps running in your environment." />
      <InfoNote>AgentTrace never runs, hosts or proxies your agent. Your code sends telemetry with the SDK, and
        your own <code>agenttrace-runner</code> runs evaluations. A person approves every change, and nothing is
        deployed for you.</InfoNote>
      <p className="text-xs text-muted" data-testid="legend"><Badge tone="ok">done</Badge> confirmed by the server for this agent and source ·{" "}
        <Badge tone="warn">to do</Badge> not recorded yet · steps without a badge are guidance only (AgentTrace can&apos;t see your environment).
        Integration details: <Link className="underline" href="/settings/integrations">Settings → Integrations</Link>.</p>

      <Step n={1} title="Name your agent and its source" done={status ? true : undefined}>
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs">Agent id<input aria-label="Agent id" value={agent} onChange={(e) => setAgent(e.target.value.trim())}
            placeholder="support-triage" className="mt-1 block w-48 rounded border border-line bg-bg px-2 py-1 font-mono text-xs" /></label>
          <label className="text-xs">Source<input aria-label="Source" value={source} onChange={(e) => setSource(e.target.value.trim())}
            placeholder="support-prod" className="mt-1 block w-48 rounded border border-line bg-bg px-2 py-1 font-mono text-xs" /></label>
          <label className="text-xs">AgentTrace API endpoint (as your agent reaches it)<input aria-label="Endpoint" value={endpoint}
            onChange={(e) => setEndpoint(e.target.value.trim())} className="mt-1 block w-64 rounded border border-line bg-bg px-2 py-1 font-mono text-xs" /></label>
          <Button size="sm" disabled={!valid || checking} onClick={check}>Check</Button>
        </div>
        {(agent || source) && !valid && <p className="text-xs text-bad" data-testid="name-error">Use lowercase letters, digits and . _ : - (up to 64 characters) for both names.</p>}
        {error && <ErrorBox error={error} title="Status not available" />}
        <p className="text-xs text-muted">The source names the system that sends this agent&apos;s telemetry. Every key,
          dataset and evaluation below is bound to it.</p>
      </Step>

      <Step n={2} title="Create two source-bound keys">
        <p className="text-xs">An <b>SDK key</b> for your agent&apos;s telemetry and a <b>runner key</b> for evaluations.
          Each secret is shown once, when it is created. AgentTrace can never show an existing key again: if one is
          lost, rotate it.</p>
        {oidc ? <p className="text-xs" data-testid="keys-admin">An administrator creates them in{" "}
          <Link className="underline" href="/admin">Administration → API keys</Link>: type <code>sdk</code> and{" "}
          <code>runner</code>, source <code>{source || "<source>"}</code>, agent <code>{agent || "<agent>"}</code>.
          {!auth.me?.can_admin && " You are not an administrator: ask one to create them for you."}</p>
          : cmd && <><p className="text-xs" data-testid="keys-cli">On the AgentTrace host:</p><Code label="key commands" text={cmd.keys} /></>}
        {cmd && <><p className="text-xs">Store each secret in a private file. Never put it in code, on the command
          line or in an environment variable:</p><Code label="store keys" text={cmd.store} /></>}
      </Step>

      <Step n={3} title="Choose an integration and send a test trace" done={step("register")?.done && step("trace")?.done}>
        <div className="flex flex-wrap gap-2" role="tablist">
          {INTEGRATIONS.map((i) => <button key={i.key} type="button" role="tab" aria-selected={integration === i.key}
            onClick={() => setIntegration(i.key)}
            className={`rounded border px-2 py-1 text-xs ${integration === i.key ? "border-accent text-fg" : "border-line text-muted"}`}>{i.title}</button>)}
        </div>
        <p className="text-xs text-muted">{INTEGRATIONS.find((i) => i.key === integration)!.summary}. The examples are in{" "}
          <code>examples/onboarding</code> (see its README).</p>
        {cmd ? <Code label="test trace" text={cmd.install} /> : <p className="text-xs text-muted">Enter valid names above to see the commands.</p>}
      </Step>

      <Step n={4} title="Verify ingestion" done={status ? step("trace")?.done : undefined}>
        {!status ? <p className="text-xs text-muted">Press <b>Check</b> after sending the test trace.</p> : <div data-testid="ingestion">
          <p className="text-xs">{step("register")?.detail}</p>
          <p className="text-xs">{step("trace")?.detail}
            {status.traces.last && <> · <Link className="underline" href={`/runs/${status.traces.last.id}`}>open the last trace</Link></>}
            {status.traces.count > 0 && <> · <Link className="underline" href={`/runs?agent=${encodeURIComponent(agent)}`}>all of this agent&apos;s traces</Link></>}</p>
          {!step("trace")?.done && <p className="text-xs text-warn">Nothing yet. If the example printed &ldquo;NOT delivered&rdquo;,
            check that the key is an SDK key bound to <code>{source}</code>, and that the endpoint is reachable from your machine.</p>}
        </div>}
      </Step>

      <Step n={5} title="Create or choose an evaluation dataset" done={status ? step("dataset")?.done : undefined}>
        <p className="text-xs">Create a dataset for <code>{agent || "<agent>"}</code> / <code>{source || "<source>"}</code> in{" "}
          <Link className="underline" href="/datasets">Datasets</Link>, and upload a JSONL version.{" "}
          <code>examples/onboarding/cases/triage.jsonl</code> is a ready-made example: tools are served by fixtures,
          and <code>live</code> is never executed.</p>
        {status && status.datasets.length > 0 && <ul className="text-xs" data-testid="datasets">{status.datasets.map((d) =>
          <li key={d.id}><code>{d.name}</code> v{d.latest_version ?? "–"} · {d.cases} cases{" "}
            {d.role === "holdout" ? <Badge tone="warn">held-out: never for a first evaluation</Badge> : <span className="text-muted">(id {d.id})</span>}</li>)}</ul>}
      </Step>

      <Step n={6} title="Run a first evaluation (in your environment)" done={status ? step("evaluation")?.done : undefined}>
        {cmd && <Code label="evaluation command" text={cmd.evaluate} />}
        {status?.evaluations[0] && <p className="text-xs">Latest: <Link className="underline" href={`/agent-evaluations/${status.evaluations[0].id}`}>
          evaluation {status.evaluations[0].id.slice(0, 12)}</Link> ({status.evaluations[0].status})</p>}
      </Step>

      <Step n={7} title="Score, diagnose, improve" done={status ? step("diagnose")?.done : undefined}>
        <ol className="list-decimal space-y-1 pl-5 text-xs">
          <li><b>Score:</b> define a suite (what passing means; <code>examples/onboarding/suite.json</code>) and
            score the evaluation on its page. {step("score") && <span className="text-muted">{step("score")!.detail}</span>}</li>
          <li><b>Diagnose:</b> request a diagnosis of the scored evaluation. Facts are server-computed; model
            hypotheses are labelled. {step("diagnose")?.link && <Link className="underline" href={step("diagnose")!.link!}>open</Link>}</li>
          <li><b>Improve:</b> generate candidate changes from the diagnosis. Each needs a person&apos;s approval, and each
            experiment a separate one. Held-out validation and reviewed releases come after that. Nothing is
            deployed for you. {step("improve") && <span className="text-muted">{step("improve")!.detail}</span>}</li>
        </ol>
        <p className="text-xs"><Link className="underline" href="/agent-evaluations">Agent evaluations</Link></p>
      </Step>

      <Step n={8} title="Read the results and compare configurations" done={status ? step("score")?.done : undefined}>
        <p className="text-xs">An evaluation&apos;s page shows quality and safety per evaluator, failures by case with links to their traces, and
          any guardrail interventions. <b>Compare</b> runs a baseline against a candidate under a versioned gate: the gate decision
          (PASS, FAIL or INCONCLUSIVE) comes first, and a positive average never overrides a failing gate.</p>
        <p className="text-xs">{status?.evaluations[0] ? <Link className="underline" href={`/agent-evaluations/${status.evaluations[0].id}`}>open the latest evaluation</Link>
          : <span className="text-muted">No evaluation recorded yet.</span>} · <Link className="underline" href="/agent-evaluations/compare">Compare</Link></p>
      </Step>

      <Step n={9} title="Review improvements and release readiness" done={status ? step("improve")?.done : undefined}>
        <p className="text-xs">Proposals wait in the <Link className="underline" href="/improve">review queue</Link>; each experiment shows its measured
          change, gate verdict and release eligibility separately. A release needs a held-out validation PASS and a reviewer other than its
          author; <Link className="underline" href={`/release${valid ? `?agent=${encodeURIComponent(agent)}` : ""}`}>Release readiness</Link> shows
          where each candidate stands, and <Link className="underline" href={`/configurations/history${valid ? `?agent=${encodeURIComponent(agent)}` : ""}`}>configuration history</Link> every
          configuration by content hash. What you may approve depends on your role; the server decides.</p>
      </Step>

      {status && <p className="text-xs text-muted" data-testid="next-step">{status.next_step
        ? `Next: ${status.steps.find((s) => s.key === status.next_step)?.next}` : "Every step is done."} {status.labels.secrets}.</p>}
    </div>
  );
}
