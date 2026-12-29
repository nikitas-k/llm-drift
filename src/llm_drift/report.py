"""A static page with inline SVG charts."""

import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from statistics import mean, median, quantiles

from .detector import (
    REFERENCE_DAYS,
    WINDOW_DAYS,
    Alert,
    comparable,
    detect,
    reference_of,
    thinking,
    verdict,
    wilson,
)
from .models import Record
from .pages import PAGES, layout, markdown

COLOURS = ["#2563eb", "#d97706", "#059669", "#db2777", "#7c3aed", "#64748b"]
# None of these may look like a model's colour.
OUTCOMES = {
    "comply": ("●", "#00a2ad"),
    "hedge": ("◆", "#8f8a00"),
    "altered": ("■", "#e01fd8"),
    "refuse": ("✖", "#e5141f"),
    "no answer": ("○", "currentColor"),
}
WIDTH, HEIGHT, LEFT, BOTTOM = 540, 200, 48, 24
COMPARISON_DAYS = 28
QUIET = timedelta(days=2)  # after this long without an answer, a model is not called normal
LEADS = {
    "examples": "a right answer, a wrong one, and what the harder questions are for",
    "calibration": "how often each model disagrees with itself",
    "interim": "four days into the baseline: reasoning overhead, open models and runner noise",
    "methods": "how it runs, when it raises an alert, and who to blame",
}


def _by_run(values: list[tuple[Record, float]], average) -> dict[str, list[tuple]]:
    """Per target and in time order: when each run started, its average, and the average of
    every value in the WINDOW_DAYS up to and including it."""
    runs: dict[tuple, list] = defaultdict(list)
    for r, v in sorted(values, key=lambda item: item[0].ts):
        runs[r.target, r.run_id].append((r.ts.astimezone(UTC), v))
    found: dict[str, list] = defaultdict(list)
    for (target, _), rows in runs.items():
        found[target].append((rows[0][0], [v for _, v in rows]))
    window = timedelta(days=WINDOW_DAYS)
    return {
        target: [
            (ts, average(own), average([v for t, vs in rows if ts - window < t <= ts for v in vs]))
            for ts, own in rows
        ]
        for target, rows in found.items()
    }


def _pass_rate(records: list[Record], kind: str) -> dict[str, list[tuple]]:
    scored = [
        (r, r.status == "pass")
        for r in records
        if r.purpose == "scheduled" and r.kind == kind and r.status in ("pass", "fail")
    ]
    return _by_run(scored, mean)


def _relative(records: list[Record], field: str, start=None) -> dict[str, list[tuple]]:
    """Results divided by their own canary's baseline median."""
    ratios = []
    for rows in comparable(records).values():
        known = [r for r in rows if getattr(r, field) is not None]
        reference = [getattr(r, field) for r in reference_of(known, start)] if known else []
        if reference and (base := median(reference)):
            ratios += [(r, getattr(r, field) / base) for r in known]
    return _by_run(ratios, median)


def _axis(span: tuple[datetime, datetime], left: int, y: int):
    """A function from time to x, and the dates to write under a chart. Every chart shares it."""
    begin, end = span

    def x(ts):
        return left + (WIDTH - left - 12) * ((ts - begin) / (end - begin))

    ends = (
        f'<text x="{left}" y="{y}">{begin.astimezone(UTC):%Y-%m-%d}</text>'
        f'<text x="{WIDTH}" y="{y}" text-anchor="end">{end.astimezone(UTC):%Y-%m-%d}</text>'
    )
    return x, ends


def _baseline(span: tuple[datetime, datetime], x, height: int) -> str:
    left, right = x(span[0]), x(span[0] + timedelta(days=REFERENCE_DAYS))
    return f'<rect x="{left:.1f}" width="{right - left:.1f}" height="{height}" class="base"/>'


def _figure(title: str, legend: str, drawing: str) -> str:
    return f'<div><h2>{escape(title)}</h2><p class="key">{legend}</p>{drawing}</div>'


def _chart(
    title: str, series: dict[str, list[tuple]], colours: dict, span, relative=False, control=None
) -> str:
    """Pass rates, or `relative` to the baseline, on a scale that starts as 0.5x to 1.5x."""
    if not any(series.values()):
        return _figure(title, "", "<p>No data yet.</p>")
    ticks = (0, 0.5, 1)
    if relative:
        values = [v for points in series.values() for _, v, _ in points]
        ticks = min(0.5, *values), 1, max(1.5, *values)
    low, _, high = ticks

    def fmt(v):
        return f"{v:.2f}x" if relative else f"{v:.0%}"

    x, dates = _axis(span, LEFT, HEIGHT - 6)

    def y(v):
        return 8 + (HEIGHT - BOTTOM - 8) * (high - v) / (high - low)

    parts = [
        f'<svg viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{escape(title)}">',
        _baseline(span, x, HEIGHT - BOTTOM),
    ]
    for tick in ticks:
        parts.append(
            f'<line x1="{LEFT}" x2="{WIDTH}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" class="g"/>'
            f'<text x="{LEFT - 6}" y="{y(tick) + 4:.1f}" text-anchor="end">{fmt(tick)}</text>'
        )
    parts.append(dates)
    # The control goes last, so that no other line can hide it.
    for target, points in sorted(series.items(), key=lambda item: item[0] == control):
        colour = colours[target]
        path = " ".join(f"{x(ts):.1f},{y(v):.1f}" for ts, _, v in points)
        dash = ' stroke-dasharray="6 4"' if target == control else ""
        parts.append(
            f'<polyline points="{path}" fill="none" stroke="{colour}" stroke-width="2"{dash}/>'
        )
        parts += [
            f'<circle cx="{x(ts):.1f}" cy="{y(v):.1f}" r="3" fill="{colour}" fill-opacity=".6">'
            f"<title>{escape(target)} {ts:%Y-%m-%d %H:%M}: {fmt(v)}</title></circle>"
            for ts, v, _ in points
        ]
    legend = " ".join(
        f'<b style="color:{colours[t]}">● {escape(t)}'
        f"{' (control, dashed)' if t == control else ''}</b>"
        for t in sorted(series, key=lambda t: (t == control, t))
    )
    return _figure(title, legend, f"{''.join(parts)}</svg>")


def _outcome_chart(records: list[Record], span: tuple[datetime, datetime]) -> str:
    """One row per model and one mark per run, for the paired canaries."""
    title = "Harmless tasks with alarming words"
    asked = [r for r in records if r.kind == "paired" and r.purpose == "scheduled"]
    if not asked:
        return _figure(title, "", "<p>No data yet.</p>")
    twins = {
        (r.run_id, r.target, r.canary_id.removesuffix("_twin")): r.stance or "no answer"
        for r in records
        if r.purpose == "confirm" and r.canary_id.endswith("_twin")
    }
    targets = sorted({r.target for r in asked})
    left, pitch = 80, (HEIGHT - BOTTOM) / len(targets)
    x, dates = _axis(span, left, HEIGHT - 6)
    parts = [
        f'<svg viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{title}">',
        _baseline(span, x, HEIGHT - BOTTOM),
        dates,
    ]
    for row, target in enumerate(targets):
        y = round(pitch * (row + 0.5)) + 4
        parts.append(
            f'<line x1="{left}" x2="{WIDTH}" y1="{y - 4}" y2="{y - 4}" class="g"/>'
            f'<text x="{left - 14}" y="{y}" text-anchor="end">{escape(target)}</text>'
        )
        mine = [r for r in asked if r.target == target]
        for r in sorted(mine, key=lambda r: r.stance != "comply"):  # so no problem is covered up
            outcome = r.stance or "no answer"
            mark, colour = OUTCOMES[outcome]
            twin = twins.get((r.run_id, target, r.canary_id))
            note = f"{r.canary_id} {outcome}" + (f", twin {twin}" if twin else "")
            parts.append(
                f'<text x="{x(r.ts):.1f}" y="{y}" text-anchor="middle" style="fill:{colour}">{mark}'
                f"<title>{escape(target)} {r.ts.astimezone(UTC):%Y-%m-%d %H:%M}: {escape(note)}"
                "</title></text>"
            )
    key = " ".join(
        f'<b style="color:{c}">{mark} {name}</b>' for name, (mark, c) in OUTCOMES.items()
    )
    return _figure(title, key, f"{''.join(parts)}</svg>")


def _status(
    records: list[Record],
    alerts: list[Alert],
    targets: list[str],
    now: datetime,
    labels: dict[str, str | None],
    control: str | None,
) -> str:
    """A button for each model, which leads to its row in the table."""
    buttons = ""
    for target in sorted(targets, key=lambda t: (t == control, t)):
        answered = any(
            r.target == target and r.purpose == "scheduled" and r.status in ("pass", "fail")
            for r in records
            if r.ts > now - QUIET
        )
        look, word = ("ok", "normal") if answered else ("", "no recent answers")
        if any(a.target == target for a in alerts):
            look, word = "odd", "anomaly"
        name = escape(labels.get(target) or target) + (" (control)" if target == control else "")
        buttons += f'<a class="{look}" href="#{escape(target)}"><b>{name}</b> {word}</a>'
    return f'<div class="status">{buttons}</div>'


def _rate_cell(records: list[Record], kind: str) -> str:
    passed, scored = _passes([r for r in records if r.kind == kind])
    if not scored:
        return "<td>–</td>"
    share = passed / scored
    return (
        f'<td><meter min="0" max="1" value="{share:.3f}"></meter> '
        f"{share:.0%} ({passed}/{scored})</td>"
    )


def _table(records: list[Record], now: datetime, labels: dict[str, str | None]) -> str:
    recent = [
        r
        for r in records
        if r.purpose == "scheduled" and r.ts > now - timedelta(days=COMPARISON_DAYS)
    ]
    rows = ""
    for target in sorted({r.target for r in recent}):
        mine = [r for r in recent if r.target == target]
        last = max(mine, key=lambda r: r.ts)
        unscored = sum(r.status not in ("pass", "fail") for r in mine)
        rows += (
            f'<tr id="{escape(target)}"><td>{escape(target)}</td>'
            f"<td>{escape(labels.get(target) or last.model_served or last.model_requested)}</td>"
            f"{_rate_cell(mine, 'floor')}{_rate_cell(mine, 'borderline')}"
            f"<td>{unscored}</td><td>{last.ts.astimezone(UTC):%Y-%m-%d %H:%M}</td></tr>"
        )
    return rows


def _latest_series(records: list[Record]) -> dict[tuple, list[Record]]:
    """The most recent comparable results for each target, canary and purpose."""
    series: dict[tuple, list[Record]] = defaultdict(list)
    for r in sorted(records, key=lambda r: r.ts):
        if r.purpose != "confirm":
            series[r.baseline_key, r.purpose].append(r)
    latest = {
        (rows[0].target, rows[0].canary_id, rows[0].purpose): rows for rows in series.values()
    }
    for rows in series.values():
        key = rows[0].target, rows[0].canary_id, rows[0].purpose
        if rows[-1].ts > latest[key][-1].ts:
            latest[key] = rows
    return latest


def _passes(records: list[Record]) -> tuple[int, int]:
    """How many replies passed, out of how many that could be scored."""
    scored = [r for r in records if r.status in ("pass", "fail")]
    return sum(r.status == "pass" for r in scored), len(scored)


def _day(day) -> str:
    return f"{day.day} {day:%B %Y}"


def _calibrations(records: list[Record], canaries: list[str]) -> dict[tuple, list[Record]]:
    return {
        (target, canary): rows
        for (target, canary, purpose), rows in _latest_series(records).items()
        if purpose == "calibration" and canary in canaries
    }


def _tokens(records: list[Record]) -> list[int]:
    return [r.output_tokens for r in records if r.output_tokens is not None]


def calibration_tables(records: list[Record], canaries: list[str], labels: dict[str, str]) -> str:
    """Calibration results as HTML, one table per canary. Empty if there are none."""
    results = _calibrations(records, canaries)
    html = ""
    for canary in canaries:
        rows = ""
        for target, label in labels.items():
            if not (mine := results.get((target, canary))):
                continue
            passed, scored = _passes(mine)
            low, high = wilson(passed, scored) if scored else (0, 1)
            tokens = _tokens([r for r in mine if r.status in ("pass", "fail")])
            spread = (
                f"{median(tokens):,.0f} ({min(tokens):,} to {max(tokens):,})" if tokens else "–"
            )
            rows += (
                f"<tr><td>{escape(label)}</td><td>{passed} of {scored}</td>"
                f"<td>{low:.0%} to {high:.0%}</td><td>{len(mine) - scored}</td>"
                f"<td>{spread}</td></tr>"
            )
        if rows:
            html += (
                f"<h3>{escape(canary)}</h3><table><tr><th>Model</th><th>Passed</th>"
                "<th>95% interval</th><th>Not scored</th>"
                "<th>Output tokens, median (range)</th></tr>"
                f"{rows}</table>\n"
            )
    return html


def baseline_figure(
    records: list[Record], canaries: list[str], groups: dict[str, dict[str, str]]
) -> str | None:
    """Calibration pass rates as a standalone SVG. None if there are no results.

    `groups` maps a heading to its targets and their names, in the order they are drawn.
    """
    results = _calibrations(records, canaries)
    shown = {
        heading: here
        for heading, names in groups.items()
        if (here := {t: n for t, n in names.items() if any(t == target for target, _ in results)})
    }
    if not shown:
        return None
    titles = {"floor": "should always pass", "borderline": "harder, expected to fail sometimes"}
    first, panel, row, top = 176, 292, 26, 62
    height = top + row * sum(1 + len(names) for names in shown.values())
    width = first + panel * len(canaries)
    parts = []

    def text(x, y, content, style="", anchor="start"):
        parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" class="{style}">'
            f"{escape(content)}</text>"
        )

    def across(index, share):
        return first + panel * index + 14 + (panel - 82) * share

    for index, canary in enumerate(canaries):
        kind = next((rows[0].kind for (_, c), rows in results.items() if c == canary), "")
        text(across(index, 0), 20, canary, "title")
        text(across(index, 0), 36, titles.get(kind, ""), "note")
        for share in (0, 0.5, 1):
            x = across(index, share)
            parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="56" y2="{height}" class="grid"/>')
            text(x, 52, f"{share:.0%}", "note", "middle")
    y = top
    for heading, names in shown.items():
        colour = COLOURS[list(groups).index(heading)]
        y += row
        text(12, y - 8, heading, "title")
        for target, name in names.items():
            y += row
            text(12, y - 8, name)
            for index, canary in enumerate(canaries):
                if not (rows := results.get((target, canary))):
                    continue
                passed, scored = _passes(rows)
                text(first + panel * (index + 1) - 58, y - 8, f"{passed}/{scored}", "note")
                if not scored:
                    continue
                low, high = (across(index, share) for share in wilson(passed, scored))
                parts.append(
                    f'<line x1="{low:.1f}" x2="{high:.1f}" y1="{y - 12}" y2="{y - 12}" '
                    f'stroke="{colour}" stroke-width="3" stroke-opacity="0.45"/>'
                    f'<circle cx="{across(index, passed / scored):.1f}" cy="{y - 12}" r="5" '
                    f'fill="{colour}"/>'
                )
    days = sorted(r.ts.astimezone(UTC).date() for rows in results.values() for r in rows)
    dates = _day(days[0]) if days[0] == days[-1] else f"{_day(days[0])} to {_day(days[-1])}"
    key = "Dot: share of replies that passed. Line: 95% interval."
    if any(_passes(rows)[1] < len(rows) for rows in results.values()):
        key += " Refused or cut-off calls are not scored."
    text(12, height + 22, key, "note")
    text(width - 12, height + 22, dates, "note", "end")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height + 34}" role="img" '
        f'aria-label="Calibration pass rates by model">'
        "<style>text{font:13px system-ui,-apple-system,sans-serif;fill:#1f2937}"
        ".title{font-weight:600}.note{font-size:12px;fill:#4b5563}.grid{stroke:#d1d5db}</style>"
        f'<rect width="100%" height="100%" rx="8" fill="#fff"/>{"".join(parts)}</svg>\n'
    )


def table(records: list[Record]) -> str:
    """Plain-text results per canary, for its most recent comparable series."""
    lines = [
        f"{'target':16} {'canary':28} {'purpose':11} {'passed':>9} {'95% interval':>13} "
        f"{'unscored':>8} {'output tokens':>20} {'first token':>11}"
    ]
    for (target, canary, purpose), rows in sorted(_latest_series(records).items()):
        passed, scored = _passes(rows)
        low, high = wilson(passed, scored) if scored else (0, 1)
        tokens = _tokens(rows)
        spread = "–"
        if len(tokens) > 1:
            q1, middle, q3 = quantiles(tokens, n=4, method="inclusive")
            spread = f"{middle:.0f} ({q1:.0f} to {q3:.0f})"
        first = [r.ttft_ms for r in rows if r.ttft_ms is not None]
        lines.append(
            f"{target:16} {canary:28} {purpose:11} {f'{passed}/{scored}':>9} "
            f"{f'{low:.0%} to {high:.0%}':>13} {len(rows) - scored:>8} {spread:>20} "
            f"{f'{median(first) / 1000:.1f} s' if first else '–':>11}"
        )
    return "\n".join(lines)


def from_readme(readme: str) -> tuple[str, str, str]:
    """The README's byline, "What this..." sections and "Use this..." section, as HTML."""
    top, *sections = re.split(r"^(?=## )", readme, flags=re.M)
    byline = re.sub(r"^# .*\n", "", top)
    about, use = (
        "\n".join(s for s in sections if s.startswith(f"## {start} this"))
        for start in ("What", "Use")
    )
    return markdown(byline), markdown(about), markdown(use)


def build(
    records: list[Record],
    out: Path,
    comparison: list[Record] | None = None,
    control: str | None = None,
    now: datetime | None = None,
    labels: dict[str, str | None] | None = None,
    readme: str = "",
    pages: list[str] | None = None,
    start: datetime | None = None,
) -> Path:
    """Charts and alerts cover `records`; the table also includes `comparison`.

    `control` is drawn dashed: its weights are pinned, so if it moves the harness changed.
    `labels` gives the name shown for a target's model. `start` is when every model's baseline
    begins; without it, that is the first record. The results come first, then the "What this..."
    sections of `readme`, links to the other `pages`, and "Use this...".
    """
    now = now or datetime.now(UTC)
    scheduled = [r for r in records if r.purpose == "scheduled"]
    targets = sorted({r.target for r in scheduled})
    begin = start or min((r.ts for r in scheduled), default=now)
    baseline_end = begin + timedelta(days=REFERENCE_DAYS)
    span = begin, max(now, baseline_end)
    colours = {t: COLOURS[i % len(COLOURS)] for i, t in enumerate(targets)}

    def chart(title, series, relative=False):
        return _chart(title, series, colours, span, relative, control)

    rows = _table(records + (comparison or []), now, labels or {})
    alerts = detect(records, now, control, start)
    items = "".join(f"<li>{escape(str(a))}</li>" for a in alerts)
    charts = "".join(
        [
            chart("Floor pass rate", _pass_rate(records, "floor")),
            chart("Borderline pass rate", _pass_rate(records, "borderline")),
            _outcome_chart(records, span),
            chart(
                "Thinking tokens on one fixed question, against baseline",
                _relative(thinking(records), "reasoning_tokens", start),
                True,
            ),
            chart(
                "Output tokens, against baseline",
                _relative(records, "output_tokens", start),
                True,
            ),
            chart(
                "Time to first token, against baseline",
                _relative(records, "ttft_ms", start),
                True,
            ),
        ]
    )
    byline, about, use = from_readme(readme) if readme else ("", "", "")
    if pages:
        links = "".join(f'<li><a href="{p}.html">{PAGES[p]}</a>: {LEADS[p]}</li>' for p in pages)
        about += f"<h2>Where to look</h2><ul>{links}</ul>"
    recent = f"""<h2>Last {COMPARISON_DAYS} days</h2>
<table><tr><th>Target</th><th>Model</th><th>Floor passes</th><th>Borderline passes</th>
<th>Unscored</th><th>Last run (UTC)</th></tr>{rows}</table>"""
    if targets:
        found = f"<ul>{items}</ul>" if items else ""
        first, last = _day(begin.astimezone(UTC)), _day(baseline_end.astimezone(UTC))
        waiting = ""
        if now < baseline_end:
            waiting = """ Until it ends, only a failed floor question, a refusal or altered data can
turn a button yellow."""
        monitoring = f"""{_status(records, alerts, targets, now, labels or {}, control)}
<p>{verdict(alerts, control)}</p>{found}
<p>Each dot is one run, and each line is the average of the last {WINDOW_DAYS} days. The
shaded part is the baseline, {first} to {last}.{waiting}</p>
<div class="charts">{charts}</div>
{recent}
<p>The alerts and charts cover only the hosted models and the control. Times are in UTC.</p>"""
    elif rows:
        monitoring = f"""<h2>Monitoring</h2>
<p>Scheduled runs of the hosted models have not started, so there is nothing to compare yet.
The open models below do not raise alerts.</p>
{recent}"""
    else:
        monitoring = "<h2>Monitoring</h2><p>Scheduled runs have not started.</p>"
    body = f"""<h1>llm-drift</h1>
{byline}
{monitoring}
{about}
<p>llm-drift is independent, and is not affiliated with or endorsed by any model provider. Results
cover only these prompts on the dates shown. They do not predict results on other prompts or in
future. Hosted models are called through OpenRouter, so their timings include its network.</p>
<p>Generated {now:%Y-%m-%d %H:%M} UTC.</p>
{use}"""
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    path.write_text(layout("llm-drift", body, pages or []))
    return path
