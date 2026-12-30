"""Parse DOE's hand-compiled rate sheet into a tidy long table and a master-list base.

Inputs:  data/raw/doe_<gid>.csv (values as DOE displays them), data/raw/doe_rates.xlsx (hyperlinks)
Outputs: data/rates.csv, data/utilities.csv (id registry + DOE attributes), data/qa/doe_sheet_issues.csv,
         data/qa/doe_revisions.csv (append-only: cells DOE changed since the last build)
"""

import csv
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

import openpyxl
import pandas as pd

from pipeline.fetch import RAW, SHEET_URL, TABS

DATA = RAW.parent
HEADER_FIRST = "DU Name"
ATTRS = ["doe_name", "grid", "region", "island", "du_type"]
CLASSES = ["residential", "commercial", "industrial"]
NUM = re.compile(r"-?\d+(?:\.\d+)?")
# ponytail: plausibility band for a retail/generation rate in PHP/kWh; values outside are flagged, not dropped.
PLAUSIBLE = (1.0, 40.0)
MAX_LOST_SHARE = 0.02  # DOE does withdraw figures, a few at a time; more than this at once isn't that


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def month_key(label: str) -> str:
    return datetime.strptime(label.strip(), "%b-%y").strftime("%Y-%m")


def parse_value(raw: str) -> tuple[float | None, str]:
    """Return (value, note). note is '' for a clean number, else NDA / blank / unparsed:<raw>."""
    v = raw.strip()
    if NUM.fullmatch(v):
        return float(v), ""
    if v.upper() == "NDA":
        return None, "NDA"
    if not v:
        return None, "blank"
    return None, f"unparsed:{v}"


def read_tab(gid: str) -> tuple[list[str], list[dict]]:
    """Return (month keys, utility rows). A utility row is any row whose DU Type is PIOU or EC."""
    rows = list(csv.reader((RAW / f"doe_{gid}.csv").open(encoding="utf-8")))
    header = next(r for r in rows if r and r[0].strip() == HEADER_FIRST)
    first_month, trend = 5, header.index("Trend")
    months = [month_key(h) for h in header[first_month:trend]]
    src_col = header.index("SOURCES")
    out = []
    for i, r in enumerate(rows):
        if len(r) > 4 and r[4].strip() in ("PIOU", "EC"):
            out.append({
                "row": i + 1,  # 1-based, matches the xlsx row
                **dict(zip(ATTRS, (c.strip() for c in r[:5]))),
                "values": r[first_month:trend],
                "source_text": r[src_col].strip(),
            })
    return months, out


def hyperlinks(sheet_index: int) -> dict[int, str]:
    ws = openpyxl.load_workbook(RAW / "doe_rates.xlsx").worksheets[sheet_index]
    header_row = next(r for r in range(1, 40) if (ws.cell(r, 1).value or "").strip() == HEADER_FIRST)
    col = [c.value for c in ws[header_row]].index("SOURCES") + 1
    return {r: ws.cell(r, col).hyperlink.target for r in range(header_row + 1, ws.max_row + 1) if ws.cell(r, col).hyperlink}


def load_registry() -> dict[str, str]:
    """doe_name -> utility_id from the committed utilities.csv, so ids never change once issued."""
    path = DATA / "utilities.csv"
    if not path.exists():
        return {}
    return dict(pd.read_csv(path, dtype=str, keep_default_na=False)[["doe_name", "utility_id"]].values)


REV_COLS = ["detected", "utility_id", "doe_name", "tab", "month", "old_value", "new_value", "sheet_row"]


def printed(value, note: str) -> str:
    """A cell as DOE printed it: the number, NDA, blank, or the raw unparsed text."""
    if pd.notna(value):
        return f"{float(value):g}"
    return note.split(":", 1)[1] if note.startswith("unparsed:") else note


def revisions(old: pd.DataFrame, new: pd.DataFrame, names: dict, rows: dict, detected: str) -> pd.DataFrame:
    """Cells whose printed value changed between two builds of rates.csv.

    A cell that was blank (month not compiled yet) and is now filled is new data, not a revision, so it is skipped.
    Generation repeats on every class row, so it is compared once per utility-month.
    """
    key = ["utility_id", "month"]
    out = []
    for tab, val, note, k in [(c, "rate_php_per_kwh", "rate_note", key + ["customer_class"]) for c in CLASSES] + \
                             [("generation", "generation_charge", "generation_note", key)]:
        o, n = (d[d.customer_class == (tab if tab != "generation" else "residential")] for d in (old, new))
        m = o.merge(n, on=k, suffixes=("_old", "_new"))
        for r in m.itertuples(index=False):
            r = r._asdict()
            a, b = printed(r[f"{val}_old"], r[f"{note}_old"]), printed(r[f"{val}_new"], r[f"{note}_new"])
            if a != b and a != "blank":
                out.append({"detected": detected, "utility_id": r["utility_id"], "doe_name": names[r["utility_id"]],
                            "tab": tab, "month": r["month"], "old_value": a, "new_value": b,
                            "sheet_row": rows[r["utility_id"]]})
    return pd.DataFrame(out, columns=REV_COLS)


def check_not_broken(old: pd.DataFrame, new: pd.DataFrame) -> None:
    """Refuse a sheet that lost utilities, or figures in bulk: that is a rename, a merger or a broken export, for a person."""
    gone = sorted(set(old.utility_id) - set(new.utility_id))
    if gone:
        raise ValueError(f"DOE's sheet no longer lists {', '.join(gone)}; if renamed or merged, map it in data/utilities.csv")
    for col in ("rate_php_per_kwh", "generation_charge"):
        key = ["utility_id", "month", "customer_class"]
        had = old[old[col].notna()][key].merge(new[key + [col]], on=key, how="left")
        lost = int(had[col].isna().sum())
        if lost > MAX_LOST_SHARE * len(had):
            raise ValueError(f"{lost:,} of {len(had):,} {col} figures are gone from DOE's sheet; that looks like a broken export")


def log_revisions(rates: pd.DataFrame, utilities: list[dict]) -> int:
    """Append changed cells to qa/doe_revisions.csv before rates.csv is overwritten, so DOE's earlier figures survive."""
    old_path, log = DATA / "rates.csv", DATA / "qa" / "doe_revisions.csv"
    if not old_path.exists():
        return 0
    old = pd.read_csv(old_path, keep_default_na=False, na_values=[""], dtype={"month": str})
    old[["rate_note", "generation_note"]] = old[["rate_note", "generation_note"]].fillna("")
    check_not_broken(old, rates)
    manifest = RAW / "manifest.json"
    detected = json.loads(manifest.read_text())["_fetched_at"][:10] if manifest.exists() else ""
    new = revisions(old, rates, {u["utility_id"]: u["doe_name"] for u in utilities},
                    {u["utility_id"]: u["doe_sheet_row"] for u in utilities}, detected)
    prev = pd.read_csv(log, dtype=str, keep_default_na=False) if log.exists() else pd.DataFrame(columns=REV_COLS)
    both = pd.concat([prev, new.astype(str)], ignore_index=True).drop_duplicates()
    both.to_csv(log, index=False)
    return len(both) - len(prev)


def main() -> None:
    tabs = {}
    for idx, (gid, kind) in enumerate(TABS.items()):
        months, rows = read_tab(gid)
        links = hyperlinks(idx)
        for r in rows:
            r["source_url"] = links.get(r["row"], "")
        tabs[kind] = (months, rows)

    base_months, base = tabs["residential"]
    issues = []
    for kind, (months, rows) in tabs.items():
        assert months == base_months, f"{kind}: month columns differ from residential"
        assert len(rows) == len(base), f"{kind}: {len(rows)} utilities vs {len(base)}"
        for b, r in zip(base, rows):
            for a in ATTRS:
                if r[a] != b[a]:
                    issues.append({"check": "attribute differs across tabs", "doe_name": b["doe_name"], "tab": kind,
                                   "field": a, "value": r[a], "residential_value": b[a], "sheet_row": r["row"]})

    registry = load_registry()
    seen = set()
    utilities = []
    for b in base:
        uid = registry.get(b["doe_name"]) or slug(b["doe_name"])
        assert uid not in seen, f"duplicate utility_id {uid}"
        seen.add(uid)
        b["utility_id"] = uid
        utilities.append({"utility_id": uid, **{a: b[a] for a in ATTRS},
                          "doe_source_text": b["source_text"], "doe_source_url": b["source_url"],
                          "doe_sheet_row": b["row"]})

    records = []
    for i, b in enumerate(base):
        gen_vals = tabs["generation"][1][i]["values"]
        for kind in CLASSES:
            r = tabs[kind][1][i]
            for m, raw, graw in zip(base_months, r["values"], gen_vals):
                rate, note = parse_value(raw)
                gen, gnote = parse_value(graw)
                records.append({"utility_id": b["utility_id"], "month": m, "customer_class": kind,
                                "rate_php_per_kwh": rate, "generation_charge": gen,
                                "rate_note": note, "generation_note": gnote,
                                "doe_source": r["source_url"] or r["source_text"]})
                for val, n, what in ((rate, note, kind), (gen, gnote, "generation")):
                    if n.startswith("unparsed"):
                        issues.append({"check": "unparseable cell", "doe_name": b["doe_name"], "tab": what,
                                       "field": m, "value": n.split(":", 1)[1], "residential_value": "", "sheet_row": r["row"]})
                    elif val is not None and not PLAUSIBLE[0] <= val <= PLAUSIBLE[1]:
                        issues.append({"check": f"outside {PLAUSIBLE[0]}-{PLAUSIBLE[1]} PHP/kWh", "doe_name": b["doe_name"],
                                       "tab": what, "field": m, "value": val, "residential_value": "", "sheet_row": r["row"]})

    rates = pd.DataFrame(records)
    # generation repeats on each class row; dedupe its issues
    qa = pd.DataFrame(issues).drop_duplicates()
    (DATA / "qa").mkdir(exist_ok=True)
    revised = log_revisions(rates, utilities)
    rates.to_csv(DATA / "rates.csv", index=False)
    pd.DataFrame(utilities).to_csv(DATA / "utilities_doe.csv", index=False)
    qa.to_csv(DATA / "qa" / "doe_sheet_issues.csv", index=False)
    print(f"rates: {len(rates):,} rows, {rates.utility_id.nunique()} utilities, {len(base_months)} months; issues: {len(qa)}; "
          f"revised cells logged: {revised}")


if __name__ == "__main__":
    main()
