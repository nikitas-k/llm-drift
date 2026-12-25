"""Plot how the pass-rate rule behaves on simulated data. Needs matplotlib.

Writes local/plots/detector.png. Uses no model and no network.
"""

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from llm_drift.detector import ALPHA, REFERENCE_DAYS, WINDOW_DAYS, detect, fisher_lower
from llm_drift.models import Record

START = datetime(2027, 1, 1, tzinfo=UTC)
# Hosted models get seven of the eight borderline canaries.
CANARIES, DAYS, DROP_DAY, BASE = 7, 56, 35, 0.75
SCHEDULES = {"daily target": 24, "12-hourly target": 12, "6-hourly target": 6}


def simulate(every_h: int, after: float, seed: int, days: int = DAYS) -> list[list[bool]]:
    """Results for each day."""
    rng = random.Random(seed)
    results: list[list[bool]] = [[] for _ in range(days)]
    for hour in range(0, days * 24, every_h):
        rate = BASE if hour // 24 < DROP_DAY else after
        results[hour // 24] += [rng.random() < rate for _ in range(CANARIES)]
    return results


def records(results: list[list[bool]]) -> list[Record]:
    return [
        Record(
            run_id=f"20270101T000000Z-{day:06x}",
            ts=START + timedelta(days=day, minutes=i),
            purpose="scheduled",
            runner="simulated",
            canary_id=f"b{i % CANARIES}",
            canary_hash="h",
            category="schema",
            kind="borderline",
            seed=0,
            check_version=1,
            adapter_version=1,
            max_output_tokens=2048,
            target="t",
            model_requested="m",
            status="pass" if passed else "fail",
        )
        for day, row in enumerate(results)
        for i, passed in enumerate(row)
    ]


def alert_chance(every_h: int, after: float, first: int, last: int, sims: int = 1000) -> float:
    """Chance of at least one alert between two days, testing once a day."""
    hits = 0
    for seed in range(sims):
        results = simulate(every_h, after, seed, days=last + 1)
        reference = sum(sum(row) for row in results[:REFERENCE_DAYS])
        reference_n = sum(len(row) for row in results[:REFERENCE_DAYS])
        for day in range(first, last + 1):
            window = results[max(REFERENCE_DAYS, day - WINDOW_DAYS + 1) : day + 1]
            n = sum(len(row) for row in window)
            if fisher_lower(sum(map(sum, window)), n, reference, reference_n) < ALPHA:
                hits += 1
                break
    return hits / sims


def main() -> None:
    figure, axes = plt.subplots(len(SCHEDULES) + 1, 1, figsize=(10, 14))
    for axis, (name, every_h) in zip(axes, SCHEDULES.items(), strict=False):
        results = simulate(every_h, 0.45, seed=3)
        data = records(results)
        rates = {d: sum(row) / len(row) for d, row in enumerate(results) if row}
        alerted = [d for d in range(DAYS) if detect(data, START + timedelta(days=d, hours=23))]
        axis.plot(
            list(rates),
            list(rates.values()),
            marker="o",
            ms=3,
            color="#2563eb",
            label="daily pass rate",
        )
        axis.axvspan(0, REFERENCE_DAYS - 0.5, color="#94a3b8", alpha=0.2, label="reference")
        axis.axvline(DROP_DAY - 0.5, color="black", ls="--", label="true drop 75% to 45%")
        axis.scatter(alerted, [1.08] * len(alerted), color="#dc2626", marker="v", label="alert")
        axis.set(title=f"One simulated {name}", ylim=(0, 1.15), ylabel="pass rate")
        axis.legend(fontsize=8, loc="lower left")

    drops = [0.75, 0.65, 0.55, 0.45]
    width = 0.8 / len(SCHEDULES)
    for offset, (name, every_h) in enumerate(SCHEDULES.items()):
        chances = [
            alert_chance(every_h, after, *((21, 50) if after == BASE else (35, 48)))
            for after in drops
        ]
        print(name, dict(zip(drops, chances, strict=True)))
        bars = axes[-1].bar(
            [i + offset * width for i in range(len(drops))], chances, width, label=name
        )
        axes[-1].bar_label(bars, labels=[f"{c:.0%}" for c in chances], fontsize=8)
    axes[-1].set_xticks(
        [i + width * (len(SCHEDULES) - 1) / 2 for i in range(len(drops))],
        [
            "no change\n(false alarm in 30 days)",
            *[f"to {d:.0%}\n(within 14 days)" for d in drops[1:]],
        ],
    )
    axes[-1].set(title="Chance of an alert, testing daily (1,000 simulations)", ylim=(0, 1.12))
    axes[-1].legend(fontsize=8)
    figure.tight_layout()
    out = Path(__file__).parent.parent / "local" / "plots" / "detector.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(out, dpi=120)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
