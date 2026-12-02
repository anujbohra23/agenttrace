#!/usr/bin/env python3
"""P5: build the pilot's static landing page and developer docs into ``site/dist`` (plain files, no JavaScript).

    python scripts/build_site.py --preview                  # local preview: placeholders allowed, marked "preview"
    python scripts/build_site.py --contact-email you@example.com --app-url https://host.tailnet.ts.net
    python scripts/build_site.py --check                    # CI: docs consistent with the code; no output written
    python scripts/build_site.py --write-api                # regenerate docs/pilot/API_PILOT.md from the allowlist

Rules (each enforced here, so a published page can't drift from the product):

* every ``/api/...`` route named in a published doc exists in the API (OpenAPI paths), so docs never invent routes;
* ``docs/pilot/API_PILOT.md`` equals what the server's member allowlist (``app.auth.scope.ALLOWED``) generates;
* a publish build refuses unfilled ``<placeholders>`` (values come from a file outside the repo) and needs real
  screenshots;
* markdown is rendered with raw HTML disabled; relative links to pages that are not published are rendered as text
  (the repository is private), external links get ``rel="noopener noreferrer"``; nothing is fetched from a CDN.

Needs the backend importable (``PYTHONPATH=backend``) for the route checks; ``markdown-it-py`` is pinned in
``backend/constraints.txt``. Nothing is uploaded: hosting is the owner's step (docs/pilot/LAUNCH_CHECKLIST.md).
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
OUT = SITE / "dist"
API_DOC = ROOT / "docs/pilot/API_PILOT.md"

# (source markdown, output file, title shown in the docs navigation)
PAGES: list[tuple[str, str, str]] = [
    ("docs/pilot/QUICKSTART.md", "docs/quickstart.html", "Quickstart"),
    ("docs/pilot/ONBOARDING.md", "docs/onboarding.html", "Onboarding"),
    ("docs/v3/INTEGRATION_GUIDE.md", "docs/integration-guide.html", "SDK integration guide"),
    ("runner/README.md", "docs/runner.html", "Evaluation runner"),
    ("docs/pilot/API_PILOT.md", "docs/api.html", "API routes (pilot)"),
    ("docs/LIMITATIONS.md", "docs/limitations.html", "Limitations"),
    ("docs/pilot/PILOT_TERMS.md", "docs/terms.html", "Pilot terms and privacy"),
    ("docs/pilot/DATA_DELETION.md", "docs/data-deletion.html", "Data access and deletion"),
]
SCREENSHOTS = SITE / "landing/screenshots"
# Placeholders in the published docs. "pilot URL", "public host" and "operator contact email" come from the command
# line; the rest from --values (a JSON file kept outside the repository: personal details never go into the repo).
VALUE_KEYS = ("pilot URL", "public host", "operator contact email", "operator name", "end date", "notice",
              "retention days", "response days", "terms date", "backup retention", "identity provider",
              "tunnel provider", "off-machine backup location")
TEMPLATE_NOTE = re.compile(r"\[//\]: # \(template-start[^)]*\).*?\[//\]: # \(template-end\)\n*", re.DOTALL)
API_PATH = re.compile(r"(?<![\w/])/api/[A-Za-z0-9_./{}-]*[A-Za-z0-9_}]")


# ---- consistency with the code --------------------------------------------------------------------------------

def _app_paths() -> dict[str, set[str]]:
    """Every API path and its methods, from the application's OpenAPI schema."""
    sys.path.insert(0, str(ROOT / "backend"))
    os.environ.setdefault("AGENTTRACE_WORKER_ENABLED", "false")
    from app.main import create_app

    return {p: {m.upper() for m in ops} for p, ops in create_app(start_worker=False, warm=False).openapi()["paths"].items()}


def _route_regex(path: str) -> re.Pattern[str]:
    parts = re.split(r"({[^}]+})", path)
    return re.compile("^" + "".join("[^/]+" if p.startswith("{") else re.escape(p) for p in parts) + "(/.*)?$")


def check_routes(texts: dict[str, str], paths: Any) -> list[str]:
    """Routes named in docs must exist (exactly, as a parameterized match, or as a prefix of real routes)."""
    rx = [_route_regex(p) for p in paths]
    problems = []
    for name, text in texts.items():
        for m in sorted(set(API_PATH.findall(text))):
            concrete = re.sub(r"{[^}]+}", "x", m)
            if not any(r.match(concrete) for r in rx) and not any(p.startswith(m) for p in paths):
                problems.append(f"{name}: names {m}, which is not an API route")
    return problems


def api_markdown(paths: dict[str, set[str]]) -> str:
    from app.auth.scope import ALLOWED

    sample = {"span_id": "0" * 16, "version": "1", "agent_id": "my-agent"}

    def methods_for(path: str) -> list[str]:
        concrete = re.sub(r"{([^}:]+)[^}]*}", lambda m: sample.get(m.group(1), "0" * 32), path)
        return sorted(m for m in paths[path] & {"GET", "POST", "PUT", "PATCH", "DELETE"}
                      if any(m in ms and r.match(concrete) for ms, r in ALLOWED))

    rows = [(p, ms) for p in sorted(paths) if (ms := methods_for(p))]
    lines = ["# API routes available to pilot testers", "",
             ("_Generated by `scripts/build_site.py --write-api` from the server's allowlist for members limited to "
             "their own sources (`backend/app/auth/scope.py`). Do not edit by hand; CI fails when it is stale._"), "",
             ("- **Authentication:** an API key (`Authorization: Bearer atk_…`) or your browser session. Keys are bound "
             "to your sources; an `sdk` key also sends telemetry (`POST /api/v3/ingest`), and a `runner` key runs "
             "evaluations."),
             ("- **Other sources:** records of a source you are not assigned answer like records that do not exist "
             "(404, or absent from lists)."),
             ("- **Everything else:** any route not listed here is refused to your session with 403 "
             "`outside_member_scope`. Your role (viewer or operator) further limits which methods you may use."), "",
             "| Method | Route |", "|---|---|"]
    lines += [f"| {', '.join(ms)} | `{p}` |" for p, ms in rows]
    return "\n".join(lines) + "\n"


# ---- rendering ------------------------------------------------------------------------------------------------

def _md() -> Any:
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable("table")


def _rewrite_links(tokens: list[Any], here: Path, published: dict[Path, str], out_name: str) -> None:
    """Relative links to published pages point at their HTML; other relative links become plain text."""
    for tok in tokens:
        if tok.type != "inline" or not tok.children:
            continue
        kids, keep, drop_close = tok.children, [], 0
        for child in kids:
            if child.type == "link_open":
                href = child.attrGet("href") or ""
                if href.startswith(("http://", "https://", "mailto:")):
                    child.attrSet("rel", "noopener noreferrer")
                elif href.startswith("#"):
                    pass
                else:
                    target, _, frag = href.partition("#")
                    dest = published.get((here.parent / target).resolve()) if target else None
                    if dest is None:
                        drop_close += 1
                        continue
                    rel = os.path.relpath(dest, os.path.dirname(out_name) or ".")
                    child.attrSet("href", rel + (f"#{frag}" if frag else ""))
            elif child.type == "link_close" and drop_close:
                drop_close -= 1
                continue
            keep.append(child)
        tok.children = keep


def fill(text: str, values: dict[str, str], *, publish: bool) -> str:
    """Placeholders replaced by their values; in a publish build the operator's template notes are removed."""
    for k, v in values.items():
        text = text.replace(f"`<{k}>`", v).replace(f"<{k}>", v)
    return TEMPLATE_NOTE.sub("", text) if publish else text


def missing(text: str) -> list[str]:
    return [k for k in VALUE_KEYS if f"<{k}>" in text]


def render(md_text: str, md_path: Path, out_name: str, published: dict[Path, str]) -> str:
    md = _md()
    tokens = md.parse(md_text)
    _rewrite_links(tokens, md_path, published, out_name)
    return str(md.renderer.render(tokens, md.options, {}))


def page(title: str, body: str, *, depth: int, preview: bool, nav: str = "") -> str:
    up = "../" * depth
    banner = ('<div class="preview">Preview build: placeholders are not filled in. Not for publishing.</div>'
              if preview else "")
    robots = '<meta name="robots" content="noindex">' if preview else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self'; style-src 'self'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
{robots}
<title>{html.escape(title)} · AgentTrace</title>
<link rel="stylesheet" href="{up}styles.css">
</head>
<body>
{banner}
<header class="top"><a class="brand" href="{up}index.html">AgentTrace</a>
<nav><a href="{up}docs/quickstart.html">Docs</a><a href="{up}index.html#access">Pilot access</a></nav></header>
{nav}
<main class="{'doc' if nav else 'landing'}">
{body}
</main>
<footer><p>AgentTrace invite-only pilot. Not a production service; no availability commitment.
<a href="{up}docs/terms.html">Terms and privacy</a> · <a href="{up}docs/limitations.html">Limitations</a></p></footer>
</body>
</html>
"""


def build(preview: bool, contact: str | None, app_url: str | None, values: dict[str, str]) -> list[str]:
    problems: list[str] = []
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "docs").mkdir(parents=True)
    shutil.copy(SITE / "landing/styles.css", OUT / "styles.css")
    shots = sorted(SCREENSHOTS.glob("*.png")) if SCREENSHOTS.exists() else []
    if shots:
        (OUT / "screenshots").mkdir()
        for s in shots:
            shutil.copy(s, OUT / "screenshots" / s.name)
    elif not preview:
        problems.append("no screenshots in site/landing/screenshots (capture real ones: docs/pilot/SITE.md)")

    published = {(ROOT / src).resolve(): out for src, out, _ in PAGES}
    nav = '<aside class="docnav"><ul>' + "".join(
        f'<li><a href="../{out}">{html.escape(t)}</a></li>' for _, out, t in PAGES) + "</ul></aside>"
    vals = dict(values)
    if contact:
        vals["operator contact email"] = contact
    if app_url:
        vals["pilot URL"] = app_url.rstrip("/")
        vals["public host"] = re.sub(r"^https://", "", app_url).split("/")[0]
    for src, out, title in PAGES:
        text = fill((ROOT / src).read_text(encoding="utf-8"), vals, publish=not preview)
        if not preview:
            problems += [f"{src}: no value for <{k}> (--values file, docs/pilot/SITE.md)" for k in missing(text)]
        body = render(text, ROOT / src, out, published)
        (OUT / out).write_text(page(title, body, depth=1, preview=preview, nav=nav), encoding="utf-8")

    landing = (SITE / "landing/index.html").read_text(encoding="utf-8")
    captions = {"traces": "Traces: every recorded run of a connected agent",
                "trace": "A trace: spans, tool calls with declared effects, and findings",
                "evaluation": "An evaluation: provenance, evidence per run, and server-computed scores",
                "verdict": "A gate verdict: the candidate fails on a new safety failure, case by case",
                "release": "Release readiness: held-out validation and a reviewed release proposal"}
    figs = "".join(
        f'<figure><img src="screenshots/{s.name}" alt="{html.escape(captions.get(s.stem.split("-", 1)[-1], s.stem))}" '
        f'loading="lazy"><figcaption>{html.escape(captions.get(s.stem.split("-", 1)[-1], s.stem))}</figcaption></figure>'
        for s in shots) or '<p class="muted">Screenshots are added when the site is built for publishing.</p>'
    mail = (f"mailto:{contact}?subject=" + "AgentTrace%20pilot%20access%20request" if contact else "#access")
    landing = (landing.replace("{{SCREENSHOTS}}", figs)
                      .replace("{{REQUEST_ACCESS_HREF}}", html.escape(mail, quote=True))
                      .replace("{{CONTACT}}", html.escape(contact or "the operator's contact address (not set)"))
                      .replace("{{APP_SIGNIN}}", html.escape((app_url or "").rstrip("/") + "/signin" if app_url else "#access")))
    if not preview and (not contact or not app_url):
        problems.append("a publish build needs --contact-email and --app-url")
    if not preview and app_url and not app_url.startswith("https://"):
        problems.append("--app-url must be https://")
    (OUT / "index.html").write_text(page("Observe, evaluate and safely improve AI agents", landing, depth=0,
                                         preview=preview), encoding="utf-8")
    return problems


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--preview", action="store_true")
    g.add_argument("--check", action="store_true")
    g.add_argument("--write-api", action="store_true")
    p.add_argument("--contact-email")
    p.add_argument("--app-url")
    p.add_argument("--values", type=Path, help="JSON object: placeholder name -> value (keep it outside the repo)")
    a = p.parse_args(argv)
    values: dict[str, str] = {}
    if a.values:
        import json

        raw = json.loads(a.values.read_text(encoding="utf-8"))
        unknown = sorted(set(raw) - set(VALUE_KEYS))
        if not isinstance(raw, dict) or unknown or not all(isinstance(v, str) for v in raw.values()):
            p.error(f"--values must map placeholder names to strings; unknown: {unknown}")
        values = raw
    if a.contact_email and not re.fullmatch(r"[^@\s<>\"']{1,64}@[^@\s<>\"']{1,255}", a.contact_email):
        p.error("--contact-email is not an email address")

    paths = _app_paths()
    if a.write_api:
        API_DOC.write_text(api_markdown(paths), encoding="utf-8")
        print(f"wrote {API_DOC.relative_to(ROOT)}")
        return 0
    problems = check_routes({src: (ROOT / src).read_text(encoding="utf-8") for src, _, _ in PAGES}, paths)
    if not API_DOC.exists() or API_DOC.read_text(encoding="utf-8") != api_markdown(paths):
        problems.append("docs/pilot/API_PILOT.md is stale: run scripts/build_site.py --write-api")
    if not a.check:
        problems += build(a.preview, a.contact_email, a.app_url, values)
    for pr in problems:
        print(f"problem: {pr}", file=sys.stderr)
    if problems:
        return 1
    print("docs consistent with the code" if a.check else f"built {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
