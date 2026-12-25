"""Command line interface."""

import json
import math
from dataclasses import asdict
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from . import ledger, pages, runner, store
from . import report as report_module
from .checks import rescore
from .detector import detect, since, verdict
from .models import Canary, load_config, load_pack


class Format(StrEnum):
    html = "html"
    table = "table"


app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_show_locals=False)

Root = Annotated[Path, typer.Option(help="Repository root")]
PackDir = Annotated[Path | None, typer.Option(help="Private canary pack; records stay in local/")]
LocalStore = Annotated[bool, typer.Option("--local", help="Read local/ instead of data/")]


def _pack(root: Path, pack_dir: Path | None):
    public = (root / "canaries").resolve()
    directory = (pack_dir or public).resolve()
    return load_pack(directory), directory != public


def _chosen(canaries: list[Canary], ids: list[str]) -> list[Canary]:
    if unknown := set(ids) - {c.id for c in canaries}:
        raise typer.BadParameter(f"unknown canary {sorted(unknown)}")
    return [c for c in canaries if c.id in ids]


def _records(
    root: Path, local: bool, pack_dir: Path | None, now: datetime
) -> tuple[list, list, str, datetime | None]:
    """Monitored records with the control's, the open-model records, the control's name, and the
    shared start, which records in local/ do not have."""
    config = load_config(root / "targets.yaml")
    control, renamed = config.control, config.renamed
    canaries, _ = _pack(root, pack_dir)
    if local:
        return rescore(store.load([root / "local"], renamed), canaries), [], control, None
    start = config.started(now)
    open_records = rescore(store.load([root / "data" / "open"], renamed), canaries)
    monitored = rescore(store.load([root / "data"], renamed), canaries)
    monitored += [r for r in open_records if r.target == control]
    others = [r for r in open_records if r.target != control]
    return since(monitored, start), since(others, start), control, start


@app.command()
def validate(root: Root = Path("."), pack_dir: PackDir = None):
    """Load the configuration and canaries. Makes no network calls."""
    config = load_config(root / "targets.yaml")
    canaries, private = _pack(root, pack_dir)
    if not private:
        _chosen(canaries, config.calibration)
    floor = sum(c.kind == "floor" for c in canaries)
    typer.echo(
        f"{len(canaries)} canaries ({floor} floor), {len(config.targets)} targets, "
        f"{len(config.open_models)} open models: OK"
    )


@app.command()
def estimate(
    root: Root = Path("."),
    pack_dir: PackDir = None,
    input_tokens: int = 600,
    output_tokens: int = 250,
):
    """Projected spend per 30 days on each cadence, excluding reruns."""
    config = load_config(root / "targets.yaml")
    canaries, _ = _pack(root, pack_dir)
    total = 0.0
    for t in config.targets.values():
        if not (t.paid and t.cadence_hours):
            continue
        calls = len(runner.allowed(t, canaries)) * 720 // t.cadence_hours
        usd = calls * runner.cost(t, input_tokens, output_tokens)
        total += usd
        typer.echo(f"{t.name:8} every {t.cadence_hours:>2} h  {calls:5} calls  ${usd:6.2f}")
    typer.echo(f"total ${total:.2f} of the ${config.ci_cap_usd:.2f} scheduled share")


@app.command()
def reserve(
    repeats: Annotated[
        int | None, typer.Option(min=1, help="Calibrate the paid targets this many times")
    ] = None,
    target: Annotated[str, typer.Option("--target", "-t", help="Calibrate only this one")] = "",
    canary: Annotated[str, typer.Option("--canary", "-c", help="Calibrate only this one")] = "",
    max_usd: Annotated[
        float | None,
        typer.Option(min=0, max=3, help="The most a calibration may cost, if not the usual limit"),
    ] = None,
    root: Root = Path("."),
):
    """Reserve spend for the paid targets that are due and print the reservation ID."""
    config = load_config(root / "targets.yaml")
    canaries, _ = _pack(root, None)
    now = datetime.now(UTC)
    # Leaving out runs from before the shared start makes every target due together after it.
    history = since(store.load([root / "data"], config.renamed), config.started(now))
    paid = [t for t in config.targets.values() if t.paid and not t.direct]
    if (target or canary or max_usd is not None) and not repeats:
        raise typer.BadParameter("--target, --canary and --max-usd need --repeats")
    if max_usd is not None and not math.isfinite(max_usd):
        raise typer.BadParameter("--max-usd must be a number")  # nan passes min and max
    if target and target not in [t.name for t in paid]:
        raise typer.BadParameter(f"unknown paid target {target}")
    if target:
        paid = [t for t in paid if t.name == target]
    due = paid if repeats else [t for t in paid if runner.is_due(t, history, now)]
    if not due:
        typer.echo("nothing is due", err=True)
        return
    chosen = _chosen(canaries, [canary] if canary else config.calibration) if repeats else canaries
    worst = runner.run_worst_case(due, chosen, config.max_output_tokens, repeats, now)
    # Neither a mistyped number nor one lost run may use up the month.
    usual = config.local_cap_usd if repeats else config.run_cap_usd
    worst = min(worst, usual if max_usd is None else max_usd)
    names = [t.name for t in due]
    ids = [c.id for c in chosen] if repeats else []
    entry = ledger.reserve(root / "data", config.ci_cap_usd, worst, names, now, ids, repeats)
    if entry is None:
        typer.echo("the scheduled share of the monthly cap is used up", err=True)
        return
    typer.echo(f"reserved ${entry.usd:.4f} for {', '.join(names)}", err=True)
    typer.echo(entry.id)


@app.command()
def run(
    target: Annotated[list[str] | None, typer.Option("--target", "-t")] = None,
    reservation: Annotated[str | None, typer.Option(help="ID from `drift reserve`")] = None,
    canary: Annotated[list[str] | None, typer.Option("--canary", "-c")] = None,
    allow_paid: Annotated[bool, typer.Option("--allow-paid", help="Permit paid API calls")] = False,
    out: Annotated[Path | None, typer.Option(help="Write records here, not in local/")] = None,
    repeats: Annotated[
        int | None, typer.Option(min=1, help="Calibrate: run each canary this many times")
    ] = None,
    root: Root = Path("."),
    pack_dir: PackDir = None,
):
    """Run canaries against targets."""
    config = load_config(root / "targets.yaml")
    canaries, private = _pack(root, pack_dir)
    if reservation and (repeats or canary):
        raise typer.BadParameter("a reservation already sets --repeats and --canary")
    if bool(reservation) == bool(target):
        raise typer.BadParameter("give either --reservation or at least one --target")
    if repeats and not canary and not private:
        canary = config.calibration
    available = config.targets | config.open_models
    try:
        entry = ledger.read(root / "data", reservation) if reservation else None
        if entry and entry.settled:
            raise ValueError(f"reservation {entry.id} has already been used")
        if entry:
            canary, repeats = entry.canaries, entry.repeats
        if canary:
            canaries = _chosen(canaries, canary)
        names = entry.targets if entry else target
        if unknown := set(names) - set(available):
            raise ValueError(f"unknown target {sorted(unknown)}")
        records = runner.run(
            config,
            [available[name] for name in names],
            canaries,
            root=root,
            out=out,
            reservation=entry,
            private_pack=private,
            allow_paid=allow_paid,
            repeats=repeats,
            log=typer.echo,
        )
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    spent = sum(r.cost_usd for r in records)
    typer.echo(f"{len(records)} attempts, estimated ${spent:.4f}")


@app.command()
def open_models(
    only: Annotated[str, typer.Option(help="One model; empty for all")] = "",
    control: Annotated[bool, typer.Option("--control", help="Only the pinned control")] = False,
    root: Root = Path("."),
):
    """Print the open-model job matrix as JSON."""
    config = load_config(root / "targets.yaml")
    models = config.open_models
    if control:
        only = config.control
    if only and only not in models:
        raise typer.BadParameter(f"unknown model, choose from {', '.join(models)}")
    chosen = [t for t in models.values() if only in ("", t.name)]
    typer.echo(json.dumps([{"name": t.name, "model": t.model} for t in chosen]))


@app.command()
def collect(
    incoming: Path,
    open_models: Annotated[bool, typer.Option("--open", help="Open-model results")] = False,
    root: Root = Path("."),
):
    """Check results from other jobs and copy them into data/."""
    config = load_config(root / "targets.yaml")
    targets = config.open_models if open_models else config.targets
    destination = root / "data" / "open" if open_models else root / "data"
    canaries, _ = _pack(root, None)
    public = {c.content_hash: c.id for c in canaries}
    count = store.collect(incoming, destination, targets, public, by_folder=open_models)
    typer.echo(f"collected {count} records")


@app.command()
def check(
    root: Root = Path("."),
    local: LocalStore = False,
    pack_dir: PackDir = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON, for scripts")] = False,
):
    """Apply the alert rules. Exit code 1 if anything alerts."""
    now = datetime.now(UTC)
    records, _, control, start = _records(root, local, pack_dir, now)
    alerts = detect(records, now, control, start)
    if as_json:
        # A question that got no answer must not make its model look recently tested.
        times: dict[str, list[datetime]] = {}
        for r in records:
            if r.purpose == "scheduled":
                answered = times.setdefault(r.target, [])
                if r.status in ("pass", "fail"):
                    answered.append(r.ts.astimezone(UTC))
        targets = {
            name: {
                "answers": len(ts),
                "first": f"{min(ts):%FT%TZ}" if ts else None,
                "last": f"{max(ts):%FT%TZ}" if ts else None,
            }
            for name, ts in sorted(times.items())
        }
        summary = verdict(alerts, control) if any(times.values()) else "Nothing has been tested."
        found = [asdict(a) for a in alerts]
        typer.echo(json.dumps({"summary": summary, "alerts": found, "targets": targets}))
    else:
        for alert in alerts:
            typer.echo(str(alert))
        typer.echo(f"{len(records)} records, {len(alerts)} alerts. {verdict(alerts, control)}")
    raise typer.Exit(1 if alerts else 0)


@app.command()
def report(
    root: Root = Path("."),
    local: LocalStore = False,
    out: Path | None = None,
    format_: Annotated[Format, typer.Option("--format")] = Format.html,
    pack_dir: PackDir = None,
):
    """Build the static site, or print a table of each canary's results."""
    now = datetime.now(UTC)
    records, comparison, control, start = _records(root, local, pack_dir, now)
    if format_ is Format.table:
        typer.echo(report_module.table(records + comparison))
        return
    destination = out or root / ("local/site" if local else "site")
    config = load_config(root / "targets.yaml")
    readme = root / "README.md"
    folder = root / pages.FOLDER
    hosted, own = {}, {}
    for t in (config.targets | config.open_models).values():
        (hosted if t.paid else own)[t.name] = t.label or t.name
    labels = hosted | own
    path = report_module.build(
        records,
        destination,
        comparison,
        control,
        now,
        labels=labels,
        start=start,
        readme=readme.read_text() if readme.exists() else "",
        pages=pages.available(folder),
    )
    canaries, _ = _pack(root, None)
    everything = records + comparison
    figure = report_module.baseline_figure(
        everything, config.calibration, {"Hosted": hosted, "Open models": own}
    )
    if figure:
        (destination / "baseline.svg").write_text(figure)

    def calibration(_: str) -> str:
        if not figure:
            return "<p>No calibration results yet.</p>"
        image = '<img src="baseline.svg" alt="Calibration pass rates by model">'
        return image + report_module.calibration_tables(everything, config.calibration, labels)

    published = store.load([root / "data", root / "data" / "open"], config.renamed)
    blocks = pages.example_blocks(canaries, published, labels) | {
        "calibration": calibration,
        "canaries": lambda _: pages.canary_table(canaries),
    }
    pages.build_pages(folder, destination, blocks)
    typer.echo(f"wrote {path}")


if __name__ == "__main__":
    app()
