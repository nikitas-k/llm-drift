"""Plot calibration records and what they imply for the alert limits. Needs matplotlib.

Reads local/, or the directories given (such as data data/open), and writes
local/plots/calibration.png. Uses no model and no network.
"""

import random
import sys
from collections import defaultdict
from math import comb
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from llm_drift import store
from llm_drift.detector import (
    CONFIRM_FAILURES,
    MIN_SAMPLES,
    OUTPUT_RATIO,
    REFERENCE_DAYS,
    WINDOW_DAYS,
    wilson,
)
from llm_drift.models import load_config
from llm_drift.runner import CONFIRM_RUNS

ROOT = Path(__file__).parent.parent
CANARIES, DAYS, MONTHS = 15, 30, 1000  # a hosted target
SCHEDULES = (6, 12, 24)  # hours between runs
CHANGES = (1.0, 0.8, 0.7, 0.6)
DRAWS = 5000


def floor_alarm(fail_rate: float) -> float:
    """Chance per run that a floor canary fails and then fails enough of its reruns."""
    reruns = sum(
        comb(CONFIRM_RUNS, k) * fail_rate**k * (1 - fail_rate) ** (CONFIRM_RUNS - k)
        for k in range(CONFIRM_FAILURES, CONFIRM_RUNS + 1)
    )
    return fail_rate * reruns


def null_ratios(values: list[float], canaries: int, every_h: int) -> list[float]:
    """The detector's ratio with no real change, if every canary varied as much as this one."""
    rng = random.Random(0)
    old, new = (days * 24 // every_h for days in (REFERENCE_DAYS, WINDOW_DAYS))
    return [
        median(
            median(rng.choices(values, k=new)) / median(rng.choices(values, k=old))
            for _ in range(canaries)
        )
        for _ in range(DRAWS)
    ]


def length_alarm(values: list[float], change: float, every_h: int) -> float:
    """Chance of a length alert within 30 days of daily tests, once lengths change."""
    rng = random.Random(0)
    days_run = [i * every_h / 24 for i in range(DAYS * 24 // every_h + 1)]
    reference_n = REFERENCE_DAYS * 24 // every_h
    hits = 0
    for _ in range(MONTHS):
        reference = [median(rng.choices(values, k=reference_n)) for _ in range(CANARIES)]
        runs = [[v * change for v in rng.choices(values, k=len(days_run))] for _ in reference]
        for day in range(1, DAYS + 1):
            window = [i for i, t in enumerate(days_run) if day - WINDOW_DAYS <= t <= day]
            ratios = [
                median(run[i] for i in window) / old
                for run, old in zip(runs, reference, strict=True)
            ]
            if len(window) >= MIN_SAMPLES and median(ratios) < OUTPUT_RATIO:
                hits += 1
                break
    return hits / MONTHS


def main() -> None:
    series = defaultdict(list)
    roots = [Path(p) for p in sys.argv[1:]] or [ROOT / "local"]
    config = load_config(ROOT / "targets.yaml")
    for r in store.load(roots, config.renamed):
        if r.purpose == "calibration" and r.canary_id in config.calibration:
            series[r.baseline_key].append(r)
    if not series:
        raise SystemExit("no calibration records found")
    figure, axes = plt.subplots(len(series), 3, figsize=(15, 4 * len(series)), squeeze=False)
    for row, rows in zip(axes, series.values(), strict=True):
        scored = [r.status == "pass" for r in rows if r.status in ("pass", "fail")]
        passed, n = sum(scored), len(scored)
        low, high = wilson(passed, n)
        xs = range(1, n + 1)
        bands = [wilson(sum(scored[:i]), i) for i in xs]
        row[0].fill_between(xs, *zip(*bands, strict=True), color="#2563eb", alpha=0.2)
        row[0].plot(xs, [sum(scored[:i]) / i for i in xs], color="#2563eb")
        row[0].set(
            title=f"{rows[0].canary_id} ({rows[0].target})\n"
            f"{passed}/{n} passed, 95% interval {low:.1%} to {high:.1%}",
            xlabel="scored runs so far",
            ylabel="pass rate",
            ylim=(-0.02, 1.05),
        )

        tokens = [r.output_tokens for r in rows if r.output_tokens is not None]
        row[1].hist(tokens, bins=30, color="#059669")
        row[1].axvline(rows[0].max_output_tokens, color="#dc2626", ls="--", label="output cap")
        row[1].set(
            title=f"Output tokens: median {median(tokens):.0f}\n"
            f"{sum(r.status == 'truncated' for r in rows)} of {len(rows)} hit the cap",
            xlabel="tokens per reply",
            ylabel="replies",
        )
        row[1].legend(fontsize=8)

        slowest = max(SCHEDULES)
        one, all_of_them = (null_ratios(tokens, n, slowest) for n in (1, CANARIES))
        alarms = {h: [length_alarm(tokens, c, h) for c in CHANGES] for h in SCHEDULES}
        bins = [i / 20 for i in range(41)]
        row[2].hist(one, bins=bins, color="#d1d5db", label="one canary alone")
        row[2].hist(
            all_of_them, bins=bins, color="#d97706", alpha=0.7, label=f"middle of {CANARIES} (used)"
        )
        row[2].axvline(OUTPUT_RATIO, color="#dc2626", ls="--", label=f"limit {OUTPUT_RATIO:.0%}")
        row[2].set(
            title=f"Length ratio with no change\nfalse alarm in {alarms[slowest][0]:.1%} of months",
            xlabel=f"7-day median / 14-day median, every {slowest} h",
            ylabel="simulated weeks",
        )
        row[2].legend(fontsize=8)
        summary = (
            f"{rows[0].target} {rows[0].canary_id}: {passed}/{n} passed ({low:.1%} to {high:.1%}); "
            f"tokens median {median(tokens):.0f}, range {min(tokens)} to {max(tokens)}; "
            f"length alert in 30 days"
        )
        for hours, chances in alarms.items():
            changes = ", ".join(
                f"{chance:.1%} at {change:.0%}"
                for change, chance in zip(CHANGES, chances, strict=True)
            )
            summary += f"; every {hours} h: {changes}"
        if rows[0].kind == "floor":
            summary += (
                f"; floor rule {floor_alarm(1 - passed / n):.2%} per run "
                f"(up to {floor_alarm(1 - low):.2%})"
            )
        print(summary)
    figure.tight_layout()
    out = ROOT / "local" / "plots" / "calibration.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(out, dpi=110)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
