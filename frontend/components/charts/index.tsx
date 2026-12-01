"use client";

import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { SINGLE, STATUS } from "@/lib/colors";
import { label } from "@/lib/format";

const axis = { stroke: "var(--color-faint)", fontSize: 11, tickLine: false, axisLine: false } as const;
const tooltipStyle = {
  contentStyle: { background: "var(--color-panel-2)", border: "1px solid var(--color-line-2)", borderRadius: 8, fontSize: 12, color: "var(--color-fg)" },
  labelStyle: { color: "var(--color-muted)" }, cursor: { fill: "rgba(124,140,255,0.06)" },
};

/** Single-series horizontal bars (category -> count). The title names the series; no legend. */
export function CategoryBars({ data, height = 220, color = SINGLE }: { data: { category: string; count: number }[]; height?: number; color?: string }) {
  const rows = [...data].sort((a, b) => b.count - a.count).map((d) => ({ name: label(d.category), count: d.count }));
  return (
    <ResponsiveContainer width="100%" height={Math.max(height, rows.length * 30 + 20)}>
      <BarChart data={rows} layout="vertical" margin={{ left: 8, right: 24, top: 4, bottom: 4 }} barCategoryGap={6}>
        <CartesianGrid horizontal={false} stroke="var(--color-line)" />
        <XAxis type="number" allowDecimals={false} {...axis} />
        <YAxis type="category" dataKey="name" width={150} {...axis} tick={{ fill: "var(--color-muted)", fontSize: 11 }} />
        <Tooltip {...tooltipStyle} formatter={(v) => [v as number, "count"]} />
        <Bar isAnimationActive={false} dataKey="count" fill={color} radius={[0, 4, 4, 0]} maxBarSize={18} label={{ position: "right", fill: "var(--color-muted)", fontSize: 11 }} />
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Executions per day, stacked completed/failed (status colours + legend). */
export function DailyRuns({ data }: { data: { date: string; executions: number; failed: number }[] }) {
  const rows = data.map((d) => ({ date: d.date.slice(5), Completed: d.executions - d.failed, Failed: d.failed }));
  return (
    <ResponsiveContainer width="100%" height={200}>
      <BarChart data={rows} margin={{ left: -16, right: 8, top: 8, bottom: 0 }} barCategoryGap="30%">
        <CartesianGrid vertical={false} stroke="var(--color-line)" />
        <XAxis dataKey="date" {...axis} />
        <YAxis allowDecimals={false} {...axis} />
        <Tooltip {...tooltipStyle} />
        <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 11, color: "var(--color-muted)" }} />
        <Bar isAnimationActive={false} dataKey="Completed" stackId="a" fill={STATUS.ok} stroke="var(--color-panel)" strokeWidth={2} maxBarSize={28} />
        <Bar isAnimationActive={false} dataKey="Failed" stackId="a" fill={STATUS.bad} stroke="var(--color-panel)" strokeWidth={2} radius={[4, 4, 0, 0]} maxBarSize={28} />
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Baseline vs candidate grouped bars for a set of metrics on the same 0..1 scale. */
export function PairedBars({ data, baselineLabel, candidateLabel, colors }: {
  data: { metric: string; baseline: number | null; candidate: number | null }[]; baselineLabel: string; candidateLabel: string;
  colors: { baseline: string; candidate: string };
}) {
  const rows = data.map((d) => ({ metric: d.metric, [baselineLabel]: d.baseline ?? 0, [candidateLabel]: d.candidate ?? 0 }));
  return (
    <ResponsiveContainer width="100%" height={240}>
      <BarChart data={rows} margin={{ left: -16, right: 8, top: 8, bottom: 0 }} barGap={2} barCategoryGap="25%">
        <CartesianGrid vertical={false} stroke="var(--color-line)" />
        <XAxis dataKey="metric" {...axis} />
        <YAxis domain={[0, 1]} {...axis} />
        <Tooltip {...tooltipStyle} formatter={(v) => (v as number).toFixed(3)} />
        <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 11, color: "var(--color-muted)" }} />
        <Bar isAnimationActive={false} dataKey={baselineLabel} fill={colors.baseline} radius={[4, 4, 0, 0]} maxBarSize={26} />
        <Bar isAnimationActive={false} dataKey={candidateLabel} fill={colors.candidate} radius={[4, 4, 0, 0]} maxBarSize={26} />
      </BarChart>
    </ResponsiveContainer>
  );
}
