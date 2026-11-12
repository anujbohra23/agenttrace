"use client";

import { Eye, RotateCcw, Wand2 } from "lucide-react";
import { Badge } from "@/components/ui";

const ORDER = ["OBSERVE", "REPLAY", "OPTIMIZE"] as const;
const ICON = { OBSERVE: Eye, REPLAY: RotateCcw, OPTIMIZE: Wand2 };
const HELP = {
  OBSERVE: "Traces, tool calls, handoffs, state changes and policy checks on recorded evidence",
  REPLAY: "A trusted adapter can safely re-execute parts of this agent in a sandbox",
  OPTIMIZE: "Typed, allow-listed configuration knobs can be tested and promoted with approval",
};

/** Shows the server-granted level; capabilities the agent declared but was not granted are struck through. */
export function CapabilityBadges({ level, declared }: { level: string; declared?: string[] }) {
  const granted = ORDER.slice(0, ORDER.indexOf(level as (typeof ORDER)[number]) + 1);
  return (
    <span className="inline-flex flex-wrap gap-1">
      {ORDER.map((c) => {
        const I = ICON[c];
        const has = granted.includes(c);
        const wanted = declared?.includes(c);
        if (!has && !wanted) return null;
        return <Badge key={c} tone={has ? (c === "OPTIMIZE" ? "violet" : c === "REPLAY" ? "info" : "ok") : "neutral"}
          title={has ? HELP[c] : `${c} declared by the agent but not granted: no trusted adapter`} className={has ? "" : "line-through opacity-60"}>
          <I className="h-3 w-3" />{c.toLowerCase()}</Badge>;
      })}
    </span>
  );
}
