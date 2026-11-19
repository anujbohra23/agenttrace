import { Badge } from "@/components/ui";

const BASIS_TEXT: Record<string, string> = {
  gateway_verified: "Verified by AgentTrace: a server-side gateway decision matches this action.",
  gateway_mismatch: "Not verified: no consistent server-side gateway decision was found for this action.",
  unverified_claim: "Claimed by the reporting client only. AgentTrace did not verify any enforcement.",
};

/** Verified server enforcement vs a client's unverified claim (AD-16). The claim alone is never shown as enforced. */
export function EnforcementBadge({ enforcement, verified, basis }: {
  enforcement: string | null; verified?: boolean | null; basis?: string | null;
}) {
  if (verified === true) return <Badge tone="info" title={BASIS_TEXT.gateway_verified}>policy enforced · verified</Badge>;
  if (enforcement === "enforced")
    return <Badge tone="warn" title={BASIS_TEXT[basis ?? "unverified_claim"] ?? BASIS_TEXT.unverified_claim}>enforcement claimed · unverified</Badge>;
  return null;
}

const ISSUE_TEXT: Record<string, string> = {
  rejected_events: "events were rejected by ingestion",
  closed_by_runner: "the run was ended by a runner (timeout or crash)",
  reported_gap: "the reporter declared missing telemetry",
};

/** Known telemetry gaps make a trace's evidence incomplete: no PASS finding can be issued for it (AD-16). */
export function TelemetryBadge({ status, issues }: { status?: string | null; issues?: { kind?: string; count?: number }[] | null }) {
  if (status !== "incomplete") return null;
  const why = (issues ?? []).map((i) => `${ISSUE_TEXT[i.kind ?? ""] ?? i.kind}${i.count ? ` (${i.count})` : ""}`).join("; ");
  return <Badge tone="warn" title={`Telemetry incomplete: ${why || "known gaps"}. Policy PASS results become UNKNOWN. Completeness can never prove an agent disclosed every action.`}>telemetry incomplete</Badge>;
}
