// W0: theme preference. Stored in a first-party cookie (not a credential, not sent to the API's authorization) so the
// server renders the right `data-theme` on <html>: no flash of the wrong theme and no inline script, which the
// nonce-based CSP (lib/security.ts) would otherwise have to allow.

export type ThemePref = "dark" | "light" | "system";

export const THEME_COOKIE = "agenttrace-theme";
export const THEME_PREFS: ThemePref[] = ["dark", "light", "system"];

/** Unknown or missing values fall back to dark, the existing visual identity. */
export function parseTheme(value: string | null | undefined): ThemePref {
  return value === "light" || value === "system" || value === "dark" ? value : "dark";
}

/** The `data-theme` attribute for <html>; "system" omits it so the CSS media query decides. */
export function themeAttribute(pref: ThemePref): "dark" | "light" | undefined {
  return pref === "system" ? undefined : pref;
}

export function themeCookie(pref: ThemePref): string {
  return `${THEME_COOKIE}=${pref}; Path=/; Max-Age=31536000; SameSite=Lax`;
}

/** Apply a preference in the browser immediately and remember it for server renders. */
export function applyTheme(pref: ThemePref, doc: Document = document): void {
  const attr = themeAttribute(pref);
  if (attr) doc.documentElement.setAttribute("data-theme", attr);
  else doc.documentElement.removeAttribute("data-theme");
  doc.cookie = themeCookie(pref);
}

export function readThemeCookie(cookie: string): ThemePref {
  const m = cookie.split(";").map((c) => c.trim()).find((c) => c.startsWith(`${THEME_COOKIE}=`));
  return parseTheme(m?.slice(THEME_COOKIE.length + 1));
}
