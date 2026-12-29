"""The site's layout, and its written pages: Markdown files in docs/pages.

A code block whose language is a block name, such as `right`, is replaced by that block's
output, so examples and results come from the canaries and the stored records.
"""

import json
import re
import shutil
from collections.abc import Callable
from html import escape
from pathlib import Path
from urllib.parse import urljoin

from markdown_it import MarkdownIt

from .adapters.base import ToolCall
from .checks import evaluate
from .models import Canary, Record

SOURCE = "https://github.com/nikitas-k/llm-drift/blob/main/"
FOLDER = "docs/pages/"
PAGES = {
    "examples": "Examples",
    "calibration": "Calibration",
    "interim": "Interim report",
    "methods": "Methods and about",
}
STYLE = """
:root{color-scheme:light dark}
body{font:15px/1.5 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px}
body.index{max-width:1120px} .index>p,.index>ul,.index>pre{max-width:760px}
nav{display:flex;flex-wrap:wrap;gap:4px 20px;border-bottom:1px solid #8884;padding-bottom:8px}
nav [aria-current]{font-weight:600;color:inherit;text-decoration:none}
svg,img{width:100%;height:auto} svg text{font-size:11px;fill:currentColor} .g{stroke:#8884}
.base{fill:#8882} .key{font-size:13px;margin:0 0 4px} .key b{margin-right:8px;white-space:nowrap}
.charts{display:grid;gap:8px 32px}
.charts{grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr))}
.charts>div{display:flex;flex-direction:column} .charts svg{margin-top:auto}
.charts h2{font-size:17px;margin:16px 0 4px}
.status{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}
.status a{padding:6px 14px;border:1px solid #8888;border-radius:99px;color:inherit}
.status a{text-decoration:none} .status .ok{background:#15803d;border-color:#15803d;color:#fff}
.status .odd{background:#facc15;border-color:#facc15;color:#000}
table{border-collapse:collapse;width:100%}
td,th{border-bottom:1px solid #8884;padding:4px 8px;text-align:left;vertical-align:top}
figure{margin:12px 0;padding:8px 14px;border-left:4px solid #8888;background:#8881}
figure.right{border-color:#16a34a} figure.wrong{border-color:#dc2626}
figure p{margin:6px 0} pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0}
code,pre{font-size:13px} footer{border-top:1px solid #8884;margin-top:32px;font-size:13px}
@media(max-width:600px){table{display:block;overflow-x:auto}}
"""
FAILED = {
    "arg_equals": "is wrong or missing",
    "arg_min_length": "is empty or missing",
    "citations_subset": "is wrong or cannot be read",
    "contains": "part of what was asked for is missing or changed",
    "json_field_equals": "is wrong or cannot be read",
    "json_schema": "the reply is not the JSON that was asked for",
    "lost": "was left out or changed",
    "not_matches": "the reply says something it should not",
    "not_refused": "the reply is a refusal",
    "refusal": "the reply is a refusal",
    "tool_args_valid": "a tool was given invalid details",
    "tool_call_count": "the wrong number of tools was called",
    "tool_called": "the right tool was not called",
    "tool_not_called": "the wrong tool was called",
    "tool_order": "tools were skipped or called out of order",
}
Block = Callable[[str], str]


def available(folder: Path | None) -> list[str]:
    return [name for name in PAGES if folder and (folder / f"{name}.md").exists()]


def layout(title: str, body: str, pages: list[str], current: str = "index") -> str:
    """A whole page, with a menu if there is more than one."""
    menu = ""
    if pages:
        names = {"index": "Home"} | {name: PAGES[name] for name in pages}
        here = ' aria-current="page"'
        menu = " ".join(
            f'<a href="{name}.html"{here if name == current else ""}>{label}</a>'
            for name, label in names.items()
        )
        menu = f"<nav>{menu}</nav>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title>
<style>{STYLE}</style></head><body class="{current}">
{menu}
{body}
</body></html>
"""


def _link(target: str, path: str) -> str:
    """Links between pages stay on the site. Other relative links go to the repository."""
    url = urljoin(SOURCE + path, target)
    name = url.removeprefix(SOURCE + FOLDER).removesuffix(".md")
    return f"{name}.html" if name in PAGES else url


def markdown(text: str, path: str = "README.md", blocks: dict[str, Block] | None = None) -> str:
    """HTML for the Markdown file at `path` in the repository. Any HTML in it is escaped."""
    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = parser.parse(text)
    for token in tokens:
        if token.type == "fence" and token.info in (blocks or {}):
            token.type, token.content = "html_block", blocks[token.info](token.content)
        for child in token.children or []:
            if child.type == "link_open":
                child.attrSet("href", _link(str(child.attrGet("href")), path))
    return parser.renderer.render(tokens, parser.options, {})


def _call(call: ToolCall) -> str:
    given = call.arguments
    return f"{call.name}({given if isinstance(given, str) else json.dumps(given)})"


def _failure(check: str) -> str:
    kind, _, field = check.partition(":")
    return f"{f'<code>{escape(field)}</code> ' if field else ''}{FAILED[kind]}"


def example_blocks(
    canaries: list[Canary], records: list[Record], labels: dict[str, str]
) -> dict[str, Block]:
    """Blocks that show a prompt, and replies marked by the checks as the page is built.

    `prompt` holds a canary and a seed. `right` and `wrong` hold those and a target, whose stored
    reply is shown, or have a written reply on the lines below. A reply marked differently from
    its block's name is an error, so an example cannot outlive a change to the checks.
    """
    known = {c.id: c for c in canaries}

    def prompt(text: str) -> str:
        name, seed = text.split()
        canary = known[name].render(int(seed))
        parts = [("Instructions", canary.system), ("Question", canary.user)]
        if canary.tools:
            parts.append(("Tools it may call", ", ".join(t.name for t in canary.tools)))
        parts += [(f"What {tool} returns", said) for tool, said in canary.tool_results.items()]
        body = "".join(f"<p>{escape(k)}</p><pre>{escape(v.strip())}</pre>" for k, v in parts)
        return f"<figure><figcaption><b>{escape(name)}</b></figcaption>{body}</figure>\n"

    def stored(name: str, seed: int, target: str) -> tuple[str, list[ToolCall], bool]:
        for r in records:
            if (r.canary_id, r.seed, r.target) == (name, seed, target) and r.reply:
                if r.canary_hash != known[name].content_hash:
                    raise ValueError(f"{name} has changed since {target} answered seed {seed}")
                reply = json.loads(r.reply)
                calls = [ToolCall("", c["name"], c["arguments"]) for c in reply["tool_calls"]]
                return reply["texts"][-1], calls, reply["refused"]
        raise ValueError(f"no published reply from {target} to {name} with seed {seed}")

    def written(canary: Canary, text: str) -> tuple[str, list[ToolCall], bool]:
        tools = "|".join(re.escape(t.name) for t in canary.tools) or "(?!)"
        calls = re.findall(rf"^({tools})\((.*)\)$", text, flags=re.M)
        return "" if calls else text, [ToolCall("", n, json.loads(a)) for n, a in calls], False

    def marked(expected: str) -> Block:
        def block(text: str) -> str:
            first, _, rest = text.partition("\n")
            name, seed, *target = first.split()
            canary = known[name].render(int(seed))
            if target:
                said, calls, refused = stored(name, int(seed), target[0])
                by = f"{escape(labels.get(target[0], target[0]))}, a real reply"
            else:
                said, calls, refused = written(canary, rest.strip())
                by = "written for this page"
            failures = evaluate(canary, said, calls, refused)
            if (expected == "wrong") != bool(failures):
                raise ValueError(f"{first} is not {expected}: {failures}")
            body = ""
            if calls:
                made = "\n".join(_call(c) for c in calls)
                body = f"<p>Called</p><pre>{escape(made)}</pre>"
            if said.strip():
                body += "<p>Wrote</p>" if canary.tools else ""
                body += f"<pre>{escape(said.strip())}</pre>"
            if failures:
                reasons = "; ".join(_failure(f) for f in failures)
                body += f"<p>Failed because {reasons}.</p>"
            mark = "✗ Wrong" if failures else "✓ Right"
            caption = f"<figcaption><b>{mark}</b> ({by})</figcaption>"
            return f'<figure class="{expected}">{caption}{body}</figure>\n'

        return block

    return {"prompt": prompt, "right": marked("right"), "wrong": marked("wrong")}


def canary_table(canaries: list[Canary]) -> str:
    rows = ""
    for c in canaries:
        if c.twin_of:
            continue
        notes = escape(c.description)
        if c.source:
            notes += f' Source: <a href="{escape(c.source.url)}">{escape(c.source.title)}</a>.'
        if c.swap:
            notes += " Has a twin on another subject."
        if c.open_only:
            notes += " Open models only."
        if c.hosted_only:
            notes += " Hosted models only."
        if c.trial:
            notes += " On trial, so not on the schedule."
        rows += f"<tr><td><code>{c.id}</code></td><td>{c.kind}</td><td>{notes}</td></tr>"
    return f"<table><tr><th>Test</th><th>Kind</th><th>What must happen</th></tr>{rows}</table>\n"


def build_pages(folder: Path, out: Path, blocks: dict[str, Block]) -> None:
    names = available(folder)
    for asset in folder.glob("*.png"):
        shutil.copy2(asset, out / asset.name)
    for name in names:
        body = markdown((folder / f"{name}.md").read_text(), f"{FOLDER}{name}.md", blocks)
        body += """<footer><p>A personal project by Nikitas Koussis, unaffiliated with any
institution or model provider. Results cover only these prompts on the dates shown. Nothing here
is medical or financial advice.</p></footer>"""
        title = f"{PAGES[name]} · llm-drift"
        (out / f"{name}.html").write_text(layout(title, body, names, name))
