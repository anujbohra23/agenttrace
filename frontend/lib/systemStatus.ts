// P5: what the sidebar says about models. Provider *connectivity* (a local Ollama answers) is not feature
// *availability*: with AGENTTRACE_MODEL_FEATURES=false nothing in AgentTrace calls a model, whatever the provider says.
import type { Ready } from "@/lib/api";

/** ok: true = available (green), false = expected but broken (red), undefined = not in use / unknown (grey). */
export interface StatusLine { ok: boolean | undefined; label: string; title?: string }

/** Whether this deployment offers model-backed features: the readiness report first, then the signed-in identity. */
export function modelsEnabled(ready: Ready | null | undefined, meSays: boolean): boolean {
  return ready?.model_features ?? meSays;
}

export function modelStatus(ready: Ready | null | undefined, meSays: boolean): StatusLine {
  const llm = ready?.checks?.llm_provider;
  if (!modelsEnabled(ready, meSays)) {
    // never green: disabled features are not "available", even if a local provider happens to be reachable
    const provider = llm?.ok === undefined ? "" : llm.ok ? " A model provider is reachable but unused." : "";
    return { ok: undefined, label: "Model features · off",
      title: `Model-backed features (diagnosis hypotheses, proposal generation, improvement loops) are disabled in this deployment; nothing calls a model.${provider}` };
  }
  if (!ready) return { ok: undefined, label: "Model provider" };
  if (!llm?.ok) return { ok: false, label: "Model provider offline" };
  if (llm.default_model && llm.default_model_available === false) {
    return { ok: false, label: `Ollama · ${llm.default_model} not installed` };
  }
  return { ok: true, label: llm.default_model ? `Ollama · ${llm.default_model}` : "Model provider" };
}

export function retrievalLabel(ready: Ready | null | undefined): string {
  const r = ready?.checks?.retrieval_models;
  return `Retrieval models · ${r?.state ?? (r?.ok === undefined ? "…" : r.ok ? "ready" : "not ready")}`;
}
