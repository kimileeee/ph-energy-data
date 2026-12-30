"""The unattended monthly run: collect, then say what changed in words a reviewer can check.

Runs the full pipeline, compares the result with the committed data and writes a summary (Markdown). In GitHub Actions
(.github/workflows/refresh-data.yml) the summary becomes the pull request that carries the new data; nothing is
published until a person merges it.

It stops before anything is written if DOE's sheet comes back broken (doe.check_not_broken).

Run: uv run python -m pipeline.refresh [--summary FILE]
"""

import json
import os
import sys
from pathlib import Path

import pandas as pd

from pipeline import fetch, verify
from pipeline.__main__ import run
from pipeline.doe import CLASSES

DATA = fetch.RAW.parent
RATE_KEY = ["utility_id", "month", "customer_class"]


def load() -> dict[str, pd.DataFrame]:
    return {n: pd.read_csv(DATA / f"{n}.csv", dtype=str, keep_default_na=False)
            for n in ("rates", "filled", "qa/discrepancies", "qa/doe_revisions", "qa/doe_sheet_issues")}


def figures(rates: pd.DataFrame) -> dict[tuple, str]:
    """Every figure DOE prints: {(utility, month, tab): value}. The generation charge repeats per class; count it once."""
    out = {tuple(r[:3]): r[3] for r in rates[RATE_KEY + ["rate_php_per_kwh"]].values if r[3] != ""}
    gen = rates[(rates.customer_class == CLASSES[0]) & (rates.generation_charge != "")]
    return out | {(u, m, "generation"): v for u, m, v in gen[["utility_id", "month", "generation_charge"]].values}


def by_month(keys) -> str:
    n = pd.Series([k[1] for k in keys]).value_counts().sort_index(ascending=False)
    shown = ", ".join(f"{m} ({k})" for m, k in n.head(6).items())
    return shown + (f" and {len(n) - 6} earlier months" if len(n) > 6 else "")


def summarise(old: dict, new: dict, problems: list[tuple[str, str]], unread: dict[str, str]) -> tuple[bool, str]:
    """(did the data change, what to tell the reviewer)"""
    a, b = figures(old["rates"]), figures(new["rates"])
    added, revised = b.keys() - a.keys(), {k for k in a.keys() & b.keys() if a[k] != b[k]}
    lost = a.keys() - b.keys()
    key = ["utility_id", "month", "measure", "check_type"]
    seen = {tuple(r) for r in old["qa/discrepancies"][key].values}
    d = new["qa/discrepancies"]
    fresh = d[[tuple(r) not in seen for r in d[key].values]]
    fkey = ["utility_id", "month", "measure"]
    was = {tuple(r) for r in old["filled"][fkey].values}
    fills = new["filled"][[tuple(r) not in was for r in new["filled"][fkey].values]]
    ids = sorted(set(new["rates"].utility_id) - set(old["rates"].utility_id))
    issues = len(new["qa/doe_sheet_issues"].merge(old["qa/doe_sheet_issues"].drop_duplicates(), how="left", indicator=True).query("_merge == 'left_only'"))

    out = []
    if problems:
        out += ["## Sources that need a look", "", "These failed this time. Their earlier figures are kept.", ""]
        out += [f"- **{s}**: {w}" for s, w in problems] + [""]
    if unread:
        out += ["## Documents waiting for the image reader", "",
                f"{len(unread)} new image documents were found but not read ({sorted(set(unread.values()))[0]}).", ""]
        out += [f"- `{doc}`" for doc in sorted(unread)] + [""]
    out += ["## What changed", ""]
    lines = []
    if added:
        lines.append(f"- **{len(added):,} new figures from DOE**: {by_month(added)}")
    if revised:
        lines.append(f"- **{len(revised):,} figures DOE changed**: {by_month(revised)}. Old and new values are in `data/qa/doe_revisions.csv`.")
    if lost:
        lines.append(f"- **{len(lost):,} figures DOE removed**: {by_month(lost)}")
    if ids:
        lines.append(f"- **New utilities in DOE's sheet**: {', '.join(ids)}. Check that none is a rename of an existing one.")
    if len(fresh):
        bad = fresh[fresh.status == "mismatch"]
        lines.append(f"- **{len(fresh)} new figures read from the utilities' own documents**: {len(bad)} differ from DOE's")
        lines += [f"  - {r.utility_id} {r.month} {r.measure}: DOE {r.doe_value}, utility {r.source_value}. {r.explain}".rstrip() for r in bad.itertuples()]
    if len(fills):
        lines.append(f"- **{len(fills)} gaps in DOE's sheet filled**: " + ", ".join(f"{r.utility_id} {r.month} {r.measure}" for r in fills.itertuples()))
    if issues:
        lines.append(f"- **{issues} new problems in DOE's sheet**: see `data/qa/doe_sheet_issues.csv`")
    changed = any(not old[n].equals(new[n]) for n in new)
    out += lines or ["No figure changed." if not changed else "No figure was added or changed; only details of earlier checks moved."]
    return changed, "\n".join(out) + "\n"


def main() -> None:
    old = load()
    run()
    new = load()
    unread = {doc: m["unread"] for doc, m in verify.manifest.items() if m.get("unread")}
    changed, text = summarise(old, new, fetch.PROBLEMS, unread)
    print("\n" + text)
    if "--summary" in sys.argv:
        Path(sys.argv[sys.argv.index("--summary") + 1]).write_text(text)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"changed={json.dumps(changed)}\nproblems={len(fetch.PROBLEMS)}\n")


if __name__ == "__main__":
    main()
