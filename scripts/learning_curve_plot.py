"""Figure of the learning curve for the report: F1 on all pairs of the validation researchers (after the threshold
sweep) against the share of training pairs, mean over the draws with the min-max range as a band.

    uv run python scripts/learning_curve_plot.py docs/report-notes/learning_curve.json report/figures/learning_curve.pdf

The input is the output of scripts/learning_curve.py."""

import json
import sys
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

SERIES = {"dblp": ("DBLP", "#2a78d6", "o"), "orcid": ("ORCID", "#eb6834", "s")}  # categorical slots 1 and 2

rows = json.load(open(sys.argv[1]))
by = defaultdict(lambda: defaultdict(list))
for r in rows:
    by[r["target"]][r["share"]].append(100 * r["all_pairs_f1_best"])

plt.rcParams.update({"font.family": "serif", "font.serif": ["STIXGeneral"], "mathtext.fontset": "stix",
                     "font.size": 8, "axes.linewidth": 0.6, "xtick.major.width": 0.6, "ytick.major.width": 0.6})
fig, ax = plt.subplots(figsize=(3.4, 1.9))
for target, (label, color, marker) in SERIES.items():
    shares = sorted(by[target])
    x = [100 * s for s in shares]
    mean = [sum(by[target][s]) / len(by[target][s]) for s in shares]
    ax.fill_between(x, [min(by[target][s]) for s in shares], [max(by[target][s]) for s in shares],
                    color=color, alpha=0.15, linewidth=0)
    ax.plot(x, mean, color=color, marker=marker, markersize=4, linewidth=1.5, label=label)
    ax.annotate(label, (x[-1], mean[-1]), xytext=(5, 0), textcoords="offset points", va="center", color="black")
ax.set_xlabel("Share of training pairs (%)")
ax.set_ylabel("F1 on all pairs (%)")
ax.set_xticks([10, 25, 50, 75, 100])
ax.set_xlim(5, 112)
ax.grid(axis="y", linewidth=0.4, color="#d0d0d0")
ax.spines[["top", "right"]].set_visible(False)
ax.legend(frameon=False, loc="lower right")
fig.tight_layout(pad=0.3)
fig.savefig(sys.argv[2])
fig.savefig(sys.argv[2].rsplit(".", 1)[0] + ".png", dpi=200)
