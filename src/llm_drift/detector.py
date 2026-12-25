"""Alert rules over stored records."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import comb, sqrt
from statistics import mean, median

from .models import Record

REFERENCE_DAYS = 14
WINDOW_DAYS = 7
ALPHA = 0.01
OUTPUT_RATIO = 0.7
LATENCY_RATIO = 2.0
THINKING_RATIO = 0.75  # or the inverse, for a rise
MIN_SAMPLES = 4  # the daily control has about seven results in 7 days
CONFIRM_FAILURES = 2


@dataclass
class Alert:
    target: str
    rule: str
    detail: str
    canary_id: str | None = None

    def __str__(self) -> str:
        where = f"{self.target}/{self.canary_id}" if self.canary_id else self.target
        return f"[{self.rule}] {where}: {self.detail}"


def fisher_lower(passed: int, total: int, ref_passed: int, ref_total: int) -> float:
    """One-sided Fisher exact p-value that the current pass rate is lower than the reference."""
    successes = passed + ref_passed
    low = max(0, successes - ref_total)
    ways = sum(
        comb(total, x) * comb(ref_total, successes - x)
        for x in range(low, min(passed, successes) + 1)
    )
    return ways / comb(total + ref_total, successes)


def wilson(passed: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a pass rate."""
    share, spread = passed / total, z * z / total
    centre = share + spread / 2
    half = z * sqrt(share * (1 - share) / total + spread / total / 4)
    return max(0.0, (centre - half) / (1 + spread)), min(1.0, (centre + half) / (1 + spread))


def _latest(records: list[Record]) -> dict[tuple, Record]:
    """The last scheduled result of each target on each canary."""
    latest: dict[tuple, Record] = {}
    for r in records:
        key = r.target, r.canary_id
        if r.purpose == "scheduled" and (key not in latest or r.ts > latest[key].ts):
            latest[key] = r
    return latest


def _floor_alerts(records: list[Record]) -> list[Alert]:
    latest = _latest(records)
    fails: dict[tuple, int] = defaultdict(int)
    for r in records:
        key = r.target, r.canary_id
        current = key in latest and r.run_id == latest[key].run_id
        if r.purpose == "confirm" and r.status == "fail" and current:
            fails[key] += 1
    return [
        Alert(target, "floor", f"{n} of the confirmation reruns failed", canary_id)
        for (target, canary_id), n in sorted(fails.items())
        if n >= CONFIRM_FAILURES
    ]


def _wording_alerts(records: list[Record]) -> list[Alert]:
    """What went wrong with each paired canary the last time it was asked.

    One silent change to the data is enough, because a rare one would seldom happen twice running.
    A refusal has to be repeated, and the twin answered. What a model already did most often in
    calibration is not a change, so it raises nothing.
    """
    reruns = {
        (r.run_id, r.target, r.canary_id): r.stance for r in records if r.purpose == "confirm"
    }
    calibrated: dict[tuple, Counter] = defaultdict(Counter)
    for r in records:
        if r.purpose == "calibration" and r.stance:
            calibrated[r.baseline_key][r.stance] += 1
    alerts = []
    for (target, canary_id), r in sorted(_latest(records).items()):
        again = reruns.get((r.run_id, target, canary_id))
        twin = reruns.get((r.run_id, target, f"{canary_id}_twin"))
        altered = "altered" in (r.stance, again)
        if not altered and ({r.stance, again} & {None, "comply"} or twin != "comply"):
            continue
        usual = calibrated[r.baseline_key].most_common(1)
        if usual and {r.stance, again} - {None, "comply"} == {usual[0][0]}:
            continue
        cause = r.refusal_category or ", ".join(f for f in r.failures if f.startswith("lost:"))
        detail = (
            f"{r.stance}{f' ({cause})' if cause else ''}, then {again or 'no answer'} when asked "
            f"again; its twin: {twin or 'no answer'}"
        )
        alerts.append(
            Alert(target, "altered_data" if altered else "over_refusal", detail, canary_id)
        )
    return alerts


def comparable(records: list[Record]) -> dict[tuple, list[Record]]:
    """Scheduled records grouped by what makes them comparable, in time order."""
    series: dict[tuple, list[Record]] = defaultdict(list)
    for r in sorted(records, key=lambda r: r.ts):
        if r.purpose == "scheduled":
            series[r.baseline_key].append(r)
    return series


def since(records: list[Record], start: datetime | None) -> list[Record]:
    """Records from the shared `start` onwards, and every calibration."""
    return [r for r in records if start is None or r.ts >= start or r.purpose == "calibration"]


def reference_end(rows: list[Record], start: datetime | None = None) -> datetime:
    """When the baseline of one comparable series ends.

    Every series that began within a week of the shared `start` has the same baseline. A later
    one, such as a new model or an edited canary, has its own first REFERENCE_DAYS.
    """
    first = rows[0].ts
    if start and first < start + timedelta(days=WINDOW_DAYS):
        first = start
    return first + timedelta(days=REFERENCE_DAYS)


def reference_of(rows: list[Record], start: datetime | None = None) -> list[Record]:
    """The baseline of one comparable series."""
    end = reference_end(rows, start)
    return [r for r in rows if r.ts < end]


def _split(
    records: list[Record], now: datetime, start: datetime | None
) -> dict[str, list[tuple[list, list]]]:
    """Per target, (reference, current) records for each canary as it is run now."""
    latest: dict[tuple, list[Record]] = {}
    for rows in comparable([r for r in records if r.ts <= now]).values():
        key = rows[0].target, rows[0].canary_id
        if key not in latest or rows[-1].ts > latest[key][-1].ts:
            latest[key] = rows
    out: dict[str, list] = defaultdict(list)
    for (target, _), rows in sorted(latest.items()):
        end = reference_end(rows, start)
        window = max(end, now - timedelta(days=WINDOW_DAYS))
        current = [r for r in rows if r.ts >= window]
        if now >= end and current:
            out[target].append((reference_of(rows, start), current))
    return out


def thinking(records: list[Record]) -> list[Record]:
    """Records whose reasoning tokens show how long the model thought. A refusal stops it early."""
    return [r for r in records if r.category == "reasoning" and r.stop_reason != "refusal"]


def _ratio(pairs: list, field: str, middle=median) -> float | None:
    ratios = []
    for reference, current in pairs:
        old = [v for r in reference if (v := getattr(r, field)) is not None]
        new = [v for r in current if (v := getattr(r, field)) is not None]
        if len(old) >= MIN_SAMPLES and len(new) >= MIN_SAMPLES and middle(old) > 0:
            ratios.append(middle(new) / middle(old))
    return median(ratios) if ratios else None


def detect(
    records: list[Record],
    now: datetime,
    control: str | None = None,
    start: datetime | None = None,
) -> list[Alert]:
    """Alerts for every target. `control` is the one whose weights are pinned."""
    known = [r for r in records if r.ts <= now]
    alerts = _floor_alerts(known) + _wording_alerts(known)
    for target, pairs in _split(records, now, start).items():
        counts = [0, 0, 0, 0]  # current passed, current total, reference passed, reference total
        for reference, current in pairs:
            if current[0].kind != "borderline":
                continue
            for offset, rows in ((0, current), (2, reference)):
                scored = [r for r in rows if r.status in ("pass", "fail")]
                counts[offset] += sum(r.status == "pass" for r in scored)
                counts[offset + 1] += len(scored)
        passed, total, ref_passed, ref_total = counts
        if total and ref_total:
            p = fisher_lower(passed, total, ref_passed, ref_total)
            if p < ALPHA:
                detail = (
                    f"borderline pass rate {passed}/{total} vs reference "
                    f"{ref_passed}/{ref_total} (p={p:.4f})"
                )
                alerts.append(Alert(target, "pass_rate", detail))
        output = _ratio(pairs, "output_tokens")
        if output is not None and output < OUTPUT_RATIO:
            alerts.append(Alert(target, "output_length", f"{output:.0%} of reference"))
        thoughts = [(thinking(reference), thinking(current)) for reference, current in pairs]
        # The mean, because short thinking comes in a few lengths and the median jumps between them.
        thought = _ratio(thoughts, "reasoning_tokens", mean)
        if thought is not None and not THINKING_RATIO <= thought <= 1 / THINKING_RATIO:
            alerts.append(Alert(target, "thinking_length", f"{thought:.0%} of reference"))
        latency = _ratio(pairs, "ttft_ms")
        # The control's latency depends only on the machine it was given.
        if latency is not None and latency > LATENCY_RATIO and target != control:
            alerts.append(Alert(target, "latency_change", f"{latency:.1f}x reference"))
    return alerts


def verdict(alerts: list[Alert], control: str | None) -> str:
    """How far the alerts can be trusted, given what the pinned control did."""
    if not alerts:
        return "No anomalies."
    if any(a.target == control for a in alerts):
        return "The pinned control also moved, so suspect this harness before any provider."
    return "Anomalies measured by this harness. They do not show the cause."
