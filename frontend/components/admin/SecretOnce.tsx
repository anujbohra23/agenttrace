"use client";

// S1.3c: the one moment a key's secret exists in the browser. It lives only in the parent's React state; it is never
// written to a URL, localStorage, sessionStorage, IndexedDB, the console or any later request, and closing this dialog
// discards it (the API cannot show it again).

import { useState } from "react";
import { Check, Copy, KeyRound } from "lucide-react";

export function SecretOnce({ secret, keyName, onClose }: { secret: string; keyName: string; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const [stored, setStored] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
    } catch {
      setCopied(false); // the user can still select the text
    }
  }
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 px-4" role="dialog" aria-modal="true"
         aria-labelledby="secret-once-title" data-testid="secret-once">
      <div className="w-full max-w-lg rounded-xl border border-line bg-panel p-5 shadow-xl">
        <div className="mb-2 flex items-center gap-2">
          <KeyRound className="h-4 w-4 text-accent" />
          <h2 id="secret-once-title" className="text-base font-semibold">Store the secret for “{keyName}” now</h2>
        </div>
        <p className="text-sm text-muted">
          This is the only time it is shown. AgentTrace stores only a hash, so it cannot be displayed again; if it is
          lost, rotate the key.
        </p>
        <div className="mt-3 flex items-center gap-2 rounded-lg border border-line-2 bg-bg px-3 py-2">
          <code data-testid="secret-value" className="min-w-0 flex-1 select-all break-all font-mono text-xs">{secret}</code>
          <button type="button" onClick={copy} aria-label="Copy secret"
                  className="inline-flex h-7 items-center gap-1 rounded-md border border-line-2 px-2 text-xs hover:bg-panel-2">
            {copied ? <Check className="h-3.5 w-3.5 text-ok" /> : <Copy className="h-3.5 w-3.5" />}{copied ? "Copied" : "Copy"}
          </button>
        </div>
        <label className="mt-4 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={stored} onChange={(e) => setStored(e.target.checked)} />
          I have stored this secret somewhere safe
        </label>
        <div className="mt-4 flex justify-end">
          <button type="button" onClick={onClose} disabled={!stored}
                  className="inline-flex h-9 items-center rounded-lg bg-accent px-3.5 text-sm font-medium text-on-accent disabled:opacity-50">
            Done
          </button>
        </div>
      </div>
    </div>
  );
}
