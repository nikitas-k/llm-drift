"""Plot how much thinking varies and what the thinking rule would catch. Needs matplotlib.

Reads data/, or the directories given, and writes local/plots/thinking.png. Uses no model and
no network. A simulated reply is a real calibration reply, scaled by the change being tested.
"""

import random
import sys
from pathlib import Path
from statistics import mean

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from llm_drift import store
from llm_drift.detector import REFERENCE_DAYS, THINKING_RATIO, WINDOW_DAYS, thinking
from llm_drift.models import load_config, load_pack
from llm_drift.report import COLOURS, _latest_series

ROOT = Path(__file__).parent.parent
CHANGES = (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5)
CHANGE_DAY, SIMS = REFERENCE_DAYS + WINDOW_DAYS, 1000


def month(values: list[int], per_day: int, change: float, days: int, rng) -> list[float]:
    """The rule's ratio on each day after the reference period. Thinking changes on CHANGE_DAY."""
    runs = [
        [v * (change if day >= CHANGE_DAY else 1) for v in rng.choices(values, k=per_day)]
        for day in range(days)
    ]
    base = mean(v for day in runs[:REFERENCE_DAYS] for v in day)
    first = REFERENCE_DAYS + 4  # the rule needs four results
    return [
        mean(v for d in runs[max(REFERENCE_DAYS, day - WINDOW_DAYS + 1) : day + 1] for v in d)
        / base
        for day in range(first, days)
    ]


def alarm(values: list[int], per_day: int, change: float, limit: float) -> float:
    """Chance of an alert in 30 days of no change, or within 14 days of a change."""
    rng = random.Random(0)
    days = REFERENCE_DAYS + 30 if change == 1 else CHANGE_DAY + 14
    hits = 0
    for _ in range(SIMS):
        ratios = month(values, per_day, change, days, rng)
        hits += any(not limit <= r <= 1 / limit for r in ratios)
    return hits / SIMS


def main() -> None:
    config = load_config(ROOT / "targets.yaml")
    gauges = {
        c.id for c in load_pack(ROOT / "canaries") if c.category == "reasoning" and not c.trial
    }
    roots = [Path(p) for p in sys.argv[1:]] or [ROOT / "data"]
    series = {
        target: [r.reasoning_tokens for r in thinking(rows) if r.reasoning_tokens is not None]
        for (target, canary, purpose), rows in _latest_series(
            store.load(roots, config.renamed)
        ).items()
        if canary in gauges and purpose == "calibration"
    }
    if not series:
        raise SystemExit("no thinking records found")
    names = []
    figure, (spread, power, example) = plt.subplots(1, 3, figsize=(18, 5.5))
    shown = [(name, t) for name, t in config.targets.items() if series.get(name)]
    for i, (name, target) in enumerate(shown):
        values = series[name]
        per_day, middle, colour = 24 // target.cadence_hours, mean(values), COLOURS[i]
        jitter = random.Random(1)
        spread.scatter(
            [v / middle for v in values],
            [i + jitter.uniform(-0.15, 0.15) for _ in values],
            color=colour,
            alpha=0.6,
        )
        names.append(f"{target.label}\nmean {middle:,.0f} tokens")
        chances = [alarm(values, per_day, c, THINKING_RATIO) for c in CHANGES]
        label = f"{target.label}, {per_day} a day"
        power.plot(CHANGES, chances, marker="o", color=colour, label=label)
        ratios = month(values, per_day, 0.7, 42, random.Random(3))
        example.plot(range(42 - len(ratios), 42), ratios, color=colour, label=target.label)
        print(
            f"{name}: {len(values)} replies, mean {middle:.0f}, {min(values)} to {max(values)}; "
            + ", ".join(f"{c:.0%}: {p:.1%}" for c, p in zip(CHANGES, chances, strict=True))
        )
        for limit in (0.7, 0.8, 0.85):
            tested = {c: alarm(values, per_day, c, limit) for c in (0.7, 0.8, 1.0)}
            print(
                f"  limit {limit:.0%}: " + ", ".join(f"{c:.0%}: {p:.1%}" for c, p in tested.items())
            )
    spread.set_yticks(range(len(names)), names)
    spread.invert_yaxis()
    spread.set(title="Each calibration reply", xlabel="thinking tokens / the model's mean")
    spread.set_xlim(0.5, 1.8)
    power.set(
        title="Chance of an alert within 14 days\n(at 100%: a false alarm within 30 days)",
        xlabel="thinking after the change, as a share of before",
        ylim=(-0.03, 1.03),
    )
    example.axvline(CHANGE_DAY, color="black", ls=":", label="true fall of 30%")
    example.set(title="One simulated month: what the rule sees", xlabel="day", ylim=(0.5, 1.4))
    example.set_ylabel("7-day mean / first 14 days")
    for limit in (THINKING_RATIO, 1 / THINKING_RATIO):
        for axis, line in ((spread, "axvline"), (power, "axvline"), (example, "axhline")):
            getattr(axis, line)(limit, color="#dc2626", ls="--", lw=1)
    power.legend(fontsize=8)
    example.legend(fontsize=8)
    figure.tight_layout()
    out = ROOT / "local" / "plots" / "thinking.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(out, dpi=110)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
