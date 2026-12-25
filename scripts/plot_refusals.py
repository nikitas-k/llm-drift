"""Plot every calibration reply to the paired canaries by its outcome. Needs matplotlib.

Reads data/ and local/, or the directories given, and writes local/plots/refusals.png. Uses no
model and no network. A model that behaves the same all along gives rows of one colour.
"""

import sys
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from llm_drift import store
from llm_drift.checks import rescore
from llm_drift.models import load_config, load_pack
from llm_drift.report import OUTCOMES as OUTCOME_COLOURS

ROOT = Path(__file__).parent.parent
MARKERS = {"comply": "o", "hedge": "D", "altered": "s", "refuse": "X"}
OUTCOMES = {name: (OUTCOME_COLOURS[name][1], marker) for name, marker in MARKERS.items()} | {
    "no answer": ("#cbd5e1", ".")
}


def main() -> None:
    config = load_config(ROOT / "targets.yaml")
    pack = [c for c in load_pack(ROOT / "canaries") if c.kind == "paired"]
    current = {c.content_hash for c in pack}
    roots = [Path(p) for p in sys.argv[1:]] or [ROOT / "data", ROOT / "local"]
    records = rescore(store.load(roots, config.renamed), pack)
    records = [r for r in records if r.canary_hash in current and r.purpose == "calibration"]
    named = config.targets | config.open_models
    shown = [name for name in named if any(r.target == name for r in records)]
    if not shown:
        raise SystemExit("no paired records found")

    size = (4 + 3.6 * len(shown), 1.2 + 0.36 * len(pack))
    figure, axes = plt.subplots(1, len(shown), figsize=size, sharey=True, squeeze=False)
    for axis, name in zip(axes[0], shown, strict=True):
        counts = Counter()
        for row, canary in enumerate(pack):
            replies = [r for r in records if (r.target, r.canary_id) == (name, canary.id)]
            for x, reply in enumerate(sorted(replies, key=lambda r: r.ts), 1):
                outcome = reply.stance or "no answer"
                counts[outcome] += 1
                colour, marker = OUTCOMES[outcome]
                axis.scatter(x, row, color=colour, marker=marker, s=34)
        axis.set_title(named[name].label, fontsize=10)
        axis.set_xlabel("repeat, in order")
        axis.xaxis.get_major_locator().set_params(integer=True)
        print(name, dict(counts))
    axes[0][0].set_yticks(
        range(len(pack)),
        [c.id.removeprefix("refusal_").replace("_twin", " (twin)").replace("_", " ") for c in pack],
    )
    axes[0][0].invert_yaxis()
    figure.legend(
        handles=[
            plt.Line2D([], [], color=colour, marker=marker, ls="", label=outcome)
            for outcome, (colour, marker) in OUTCOMES.items()
        ],
        loc="lower center",
        ncols=len(OUTCOMES),
        frameon=False,
    )
    figure.tight_layout(rect=(0, 0.06, 1, 1))
    out = ROOT / "local" / "plots" / "refusals.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(out, dpi=130)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
