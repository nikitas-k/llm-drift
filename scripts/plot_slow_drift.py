"""Plot how long the alert rules take to notice slow, steady drift. Needs matplotlib.

Reads data/ and writes local/plots/slow_drift.png. Uses no model and no network. A simulated
reply is a real calibration reply, scaled by the drift so far. Drift starts when the baseline ends.
"""

from functools import lru_cache
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from llm_drift import store
from llm_drift.detector import (
    ALPHA,
    OUTPUT_RATIO,
    REFERENCE_DAYS,
    THINKING_RATIO,
    WINDOW_DAYS,
    fisher_lower,
    thinking,
)
from llm_drift.models import load_config
from llm_drift.report import COLOURS, _latest_series

ROOT = Path(__file__).parent.parent
AFTER, SIMS, CANARIES, BORDERLINE, BASE = 90, 400, 15, 8, 0.75
DAYS = REFERENCE_DAYS + AFTER
RATES = (0, 0.05, 0.1, 0.2, 0.3)  # lost every 30 days, as a share of the starting level
fisher = lru_cache(maxsize=None)(fisher_lower)


def level(rate: float) -> np.ndarray:
    """What is left on each day."""
    return np.clip(1 - rate * np.maximum(0, np.arange(DAYS) - REFERENCE_DAYS) / 30, 0, 1)


def window(day: int) -> slice:
    return slice(max(REFERENCE_DAYS, day - WINDOW_DAYS + 1), day + 1)


def noticed(alerts: np.ndarray) -> np.ndarray:
    """Share of simulations with an alert by each day after the baseline."""
    return np.maximum.accumulate(alerts, axis=1).mean(axis=0)


def thinking_rule(values: list[int], per_day: int, rate: float, rng) -> np.ndarray:
    runs = rng.choice(values, (SIMS, DAYS, per_day)) * level(rate)[None, :, None]
    base = runs[:, :REFERENCE_DAYS].mean(axis=(1, 2))
    first = REFERENCE_DAYS + 4  # the rule needs four results
    ratios = [
        runs[:, window(d)].mean(axis=(1, 2)) / base if d >= first else np.ones(SIMS)
        for d in range(REFERENCE_DAYS, DAYS)
    ]
    ratio = np.stack(ratios, axis=1)
    return noticed((ratio < THINKING_RATIO) | (ratio > 1 / THINKING_RATIO))


def output_rule(values: list[int], per_day: int, rate: float, rng) -> np.ndarray:
    runs = rng.choice(values, (SIMS, CANARIES, DAYS, per_day)) * level(rate)[None, None, :, None]
    base = np.median(runs[:, :, :REFERENCE_DAYS], axis=(2, 3))
    first = REFERENCE_DAYS + 4
    ratios = [
        np.median(np.median(runs[:, :, window(d)], axis=(2, 3)) / base, axis=1)
        if d >= first
        else np.ones(SIMS)
        for d in range(REFERENCE_DAYS, DAYS)
    ]
    return noticed(np.stack(ratios, axis=1) < OUTPUT_RATIO)


def pass_rule(per_day: int, rate: float, rng) -> np.ndarray:
    passed = rng.binomial(BORDERLINE * per_day, BASE * level(rate), (SIMS, DAYS))
    base, base_n = passed[:, :REFERENCE_DAYS].sum(axis=1), BORDERLINE * per_day * REFERENCE_DAYS
    alerts = np.zeros((SIMS, AFTER), bool)
    for day in range(REFERENCE_DAYS, DAYS):
        now = passed[:, window(day)]
        total = BORDERLINE * per_day * now.shape[1]
        alerts[:, day - REFERENCE_DAYS] = [
            fisher(int(a), total, int(b), base_n) < ALPHA
            for a, b in zip(now.sum(axis=1), base, strict=True)
        ]
    return noticed(alerts)


def main() -> None:
    config = load_config(ROOT / "targets.yaml")
    hosted = {name: t for name, t in config.targets.items() if t.paid and t.cadence_hours}
    series = _latest_series(store.load([ROOT / "data"], config.renamed))
    panels = {
        "Thinking on one fixed question": {},
        "Length of answers": {},
        "Borderline passes": {},
    }
    for name, target in hosted.items():
        per_day = 24 // target.cadence_hours
        thoughts = [
            r.reasoning_tokens for r in thinking(series[name, "reason_sound_count", "calibration"])
        ]
        lengths = [
            r.output_tokens
            for r in series[name, "schema_symptom_extract", "calibration"]
            if r.output_tokens
        ]
        for rate in RATES:
            rng = np.random.default_rng(0)
            panels["Thinking on one fixed question"][name, rate] = thinking_rule(
                thoughts, per_day, rate, rng
            )
            panels["Length of answers"][name, rate] = output_rule(lengths, per_day, rate, rng)
            panels["Borderline passes"][name, rate] = pass_rule(per_day, rate, rng)
    figure, axes = plt.subplots(1, 3, figsize=(18, 5), sharey=True)
    for axis, (title, curves) in zip(axes, panels.items(), strict=True):
        print(title)
        for colour, rate in zip(COLOURS, RATES, strict=False):
            mine = np.stack([c for (_, r), c in curves.items() if r == rate])
            days = np.arange(AFTER)
            axis.fill_between(days, mine.min(axis=0), mine.max(axis=0), color=colour, alpha=0.15)
            label = f"loses {rate:.0%} a month" if rate else "no drift (false alarms)"
            axis.plot(days, np.median(mine, axis=0), color=colour, label=label)
            half = [int(np.argmax(c >= 0.5)) if c[-1] >= 0.5 else None for c in mine]
            shares = {
                d: f"{mine[:, d - 1].min():.0%} to {mine[:, d - 1].max():.0%}" for d in (30, 60, 90)
            }
            print(f"  {rate:.0%} a month: noticed within {shares}; day half are noticed: {half}")
        axis.set(title=title, xlabel="days of drift", ylim=(-0.03, 1.03))
        axis.legend(fontsize=8, loc="upper left")
    axes[0].set_ylabel("chance of an alert by then (band: the five hosted models)")
    figure.tight_layout()
    out = ROOT / "local" / "plots" / "slow_drift.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(out, dpi=110)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
