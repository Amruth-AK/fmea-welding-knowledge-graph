"""Checks for scripts/apply_mappings.py and the two mapping tables.

  A. fmea_mapped.csv keeps all 103 rows, the fmea_id order and every original column of clean_fmea.csv
     character for character (original text kept in its own column); only iso_6520_group is gone.
  B. The file on disk is up to date: re-running the mapping in memory gives exactly the same file.
  C. Coverage: every exact failure_mode and cause_element text in the data has a table row and every table
     row is used.
  D. An independent re-derivation (join on the exact original text, not the collapsed key used by the
     script) gives the same canonical names, categories, classes and low_confidence flags.
  E. No empty cell in the new columns, values come from the allowed vocabularies, one category per canonical
     failure mode and one class per canonical resource, and all rows of one failure-mode block agree.
  F. Mapping rules: MIG and Spot electrode misalignment stay separate, Undetected weld defects occurs once in
     each of the 7 cases, and exactly the 4 expected rows carry low_confidence.
Then prints a before/after report (informational).

Run: python -I scripts/check_mappings.py      (exit code 0 only if every check passes)
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import apply_mappings as am  # noqa: E402

results = []


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def read(path):
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def main():
    clean = read(am.DEFAULT_CLEAN)
    fm_raw, rs_raw = read(am.DEFAULT_FM), read(am.DEFAULT_RES)
    if not am.DEFAULT_OUT.is_file():
        record("fmea_mapped.csv exists", False, f"{am.DEFAULT_OUT} missing; run scripts/apply_mappings.py")
        return 1
    mapped = read(am.DEFAULT_OUT)

    # A. nothing lost, original text untouched
    original_cols = [c for c in clean.columns if c != am.KEYWORD_COLUMN]
    same_cols = mapped[original_cols].equals(clean[original_cols])
    record("A. 103 rows, same fmea_id order, all original columns identical to clean_fmea.csv",
           len(mapped) == len(clean) == 103 and same_cols and am.KEYWORD_COLUMN not in mapped.columns
           and list(mapped.columns) == original_cols + am.NEW_COLUMNS,
           f"{len(original_cols)} original columns + {len(am.NEW_COLUMNS)} new, keyword column {am.KEYWORD_COLUMN} dropped")

    # B. up to date
    try:
        rebuilt, warnings = am.build()
        stale = not rebuilt.equals(mapped)
    except am.MappingError as e:
        stale, warnings = True, [str(e)]
    record("B. fmea_mapped.csv on disk equals a fresh run of the mapping", not stale and not warnings,
           "; ".join(warnings) or "no unused table rows")

    # C. coverage on exact text
    c1 = set(fm_raw.failure_mode_source) == set(clean.failure_mode) and fm_raw.failure_mode_source.is_unique
    c2 = set(rs_raw.cause_element_source) == set(clean.cause_element) and rs_raw.cause_element_source.is_unique
    record("C. every exact failure_mode / cause_element text has exactly one table row and every row is used",
           c1 and c2, f"{clean.failure_mode.nunique()} failure-mode texts, {clean.cause_element.nunique()} cause-element texts")

    # D. independent re-derivation by exact-text join
    exp = (clean[["fmea_id", "failure_mode", "cause_element"]]
           .merge(fm_raw.drop(columns="rationale"), left_on="failure_mode", right_on="failure_mode_source", how="left", validate="m:1")
           .merge(rs_raw.drop(columns="evidence"), left_on="cause_element", right_on="cause_element_source", how="left",
                  validate="m:1", suffixes=("_fm", "_res")))
    exp = exp.rename(columns={"low_confidence_fm": "failure_mode_low_confidence", "low_confidence_res": "resource_low_confidence"})
    d_ok = all(exp[c].equals(mapped[c]) for c in am.NEW_COLUMNS)
    record("D. independent exact-text join reproduces all 6 new columns", d_ok)

    # E. completeness, vocabulary, consistency
    no_empty = not (mapped[am.NEW_COLUMNS] == "").any().any()
    vocab = set(mapped.failure_category) <= am.FAILURE_CATEGORIES and set(mapped.resource_class) <= am.RESOURCE_CLASSES
    one_cat = (mapped.groupby("canonical_failure_mode").failure_category.nunique() == 1).all()
    one_cls = (mapped.groupby("canonical_resource").resource_class.nunique() == 1).all()
    block = mapped.groupby(["case_id", "failure_mode_row"])[["canonical_failure_mode", "failure_category"]].nunique().max().max() == 1
    record("E. no empty cells, allowed vocabularies, one category per canonical failure mode, one class per canonical "
           "resource, one value per failure-mode block", no_empty and vocab and one_cat and one_cls and block)

    # F. mapping rules
    mig = mapped[mapped.failure_mode.isin(["Metal Electrode Misalignment", "Offcentre electrode to the joint gap"])]
    spot = mapped[mapped.failure_mode == "Misaligned electrode tips"]
    mig_names, spot_names = sorted(set(mig.canonical_failure_mode)), sorted(set(spot.canonical_failure_mode))
    f1 = (len(mig) > 0 and len(spot) > 0 and set(mig.case_id) == {"2"} and set(spot.case_id) == {"4"}
          and len(mig_names) == 1 and set(spot_names).isdisjoint(mig_names))
    und = mapped[mapped.canonical_failure_mode == "Undetected weld defects"].drop_duplicates(["case_id", "failure_mode_row"])
    f2 = und.case_id.nunique() == 7 and len(und) == 7
    low_fm = sorted(mapped[mapped.failure_mode_low_confidence == "true"].failure_mode.unique())
    low_rs = sorted(mapped[mapped.resource_low_confidence == "true"].cause_element.unique())
    f3 = (low_fm == sorted(["Weak spot strength in weld seam", "Faulty wire Contact", "Improper electric conduction"])
          and low_rs == ["Handheld teaching tool"])
    record("F1. electrode misalignment: the two MIG texts merge, Spot stays separate", f1,
           f"MIG -> {mig_names}, Spot -> {spot_names}")
    record("F2. 'Undetected weld defects' is one block in each of the 7 cases", f2, f"{len(und)} blocks in {und.case_id.nunique()} cases")
    n_low = int(((mapped.failure_mode_low_confidence == "true") | (mapped.resource_low_confidence == "true")).sum())
    record("F3. low_confidence marks exactly the 4 expected rows of the tables", f3, f"{n_low} of 103 cause rows are affected")

    # informational report
    blocks = mapped.merge(clean[["fmea_id", am.KEYWORD_COLUMN]], on="fmea_id").drop_duplicates(["case_id", "failure_mode_row"])
    print("\nBEFORE / AFTER (informational)")
    print(f"  failure modes: {clean.failure_mode.map(am.collapse).nunique()} source texts -> {mapped.canonical_failure_mode.nunique()} canonical")
    print(f"  cause elements: {clean.cause_element.map(am.collapse).nunique()} source texts -> {mapped.canonical_resource.nunique()} canonical")
    print("  failure-mode blocks, keyword heuristic (rows) vs hand-made category (columns):")
    print(pd.crosstab(blocks[am.KEYWORD_COLUMN], blocks.failure_category).to_string().replace("\n", "\n    "))
    weld = blocks.failure_category.str.startswith("Group_").sum()
    print(f"  weld imperfections {weld} of {len(blocks)} blocks, process or inspection failures {len(blocks) - weld}")
    multi = mapped.groupby("canonical_failure_mode").case_id.nunique()
    print(f"  canonical failure modes seen in more than one case: {int((multi > 1).sum())} of {len(multi)}")

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
