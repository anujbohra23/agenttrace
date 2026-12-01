"use client";

// W0: dark (default) / light / system. The server reads the same cookie, so the next page load renders the choice.

import { useEffect, useState } from "react";
import { Monitor, Moon, Sun } from "lucide-react";
import { applyTheme, readThemeCookie, type ThemePref } from "@/lib/theme";
import { cn } from "@/lib/cn";

const OPTIONS: { value: ThemePref; label: string; icon: typeof Sun }[] = [
  { value: "dark", label: "Dark", icon: Moon },
  { value: "light", label: "Light", icon: Sun },
  { value: "system", label: "System", icon: Monitor },
];

export default function ThemeToggle() {
  const [pref, setPref] = useState<ThemePref | null>(null);
  useEffect(() => { setPref(readThemeCookie(document.cookie)); }, []);
  const choose = (p: ThemePref) => { applyTheme(p); setPref(p); };
  return (
    <div role="radiogroup" aria-label="Theme" className="flex rounded-lg border border-line bg-bg/50 p-0.5">
      {OPTIONS.map(({ value, label, icon: Icon }) => (
        <button key={value} type="button" role="radio" aria-checked={pref === value} title={`${label} theme`}
          onClick={() => choose(value)}
          className={cn("flex flex-1 items-center justify-center gap-1 rounded-md px-2 py-1 text-[11px] transition-colors",
            pref === value ? "bg-panel-2 font-medium text-fg" : "text-muted hover:text-fg")}>
          <Icon className="h-3 w-3" aria-hidden />{label}
        </button>
      ))}
    </div>
  );
}
