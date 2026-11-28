"""Apply the hand-made mapping tables to data/clean/clean_fmea.csv.

Writes data/clean/fmea_mapped.csv:
  * every column of clean_fmea.csv unchanged, so the original failure_mode and cause_element text stay in
    their own columns, except the keyword column iso_6520_group, which is dropped here because the
    mapping table replaces it (clean_fmea.csv itself is not touched);
  * plus canonical_failure_mode, failure_category, failure_mode_low_confidence,
    canonical_resource, resource_class, resource_low_confidence.

Rows are never dropped, added or reordered. A failure_mode or cause_element without a table row stops the run
with an error that lists the unmapped texts. Texts are matched with whitespace collapsed (the source has
double spaces); the tables keep the exact original text.

Usage: python scripts/apply_mappings.py [--clean CSV] [--failure-modes CSV] [--resources CSV] [--out CSV]
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CLEAN = ROOT / "data" / "clean" / "clean_fmea.csv"
DEFAULT_FM = ROOT / "mappings" / "failure_modes.csv"
DEFAULT_RES = ROOT / "mappings" / "resources.csv"
DEFAULT_OUT = ROOT / "data" / "clean" / "fmea_mapped.csv"

KEYWORD_COLUMN = "iso_6520_group"
# Allowed values. Extend FAILURE_CATEGORIES when a mapping row needs another ISO 6520-1 group
# (the group names still have to be verified against the standard).
FAILURE_CATEGORIES = {"Group_200_Cavities", "Group_400_LackOfFusion", "Group_500_ImperfectShape",
                      "InspectionOrMonitoringFailure", "ProcessSetupOrEquipmentFailure"}
RESOURCE_CLASSES = {"HumanActor", "Equipment", "Tooling", "InputProduct"}
FM_COLUMNS = ["failure_mode_source", "canonical_failure_mode", "failure_category", "low_confidence", "rationale"]
RES_COLUMNS = ["cause_element_source", "canonical_resource", "resource_class", "low_confidence", "evidence"]
NEW_COLUMNS = ["canonical_failure_mode", "failure_category", "failure_mode_low_confidence",
               "canonical_resource", "resource_class", "resource_low_confidence"]


class MappingError(Exception):
    pass


def collapse(text):
    return " ".join(str(text).split())


def load_table(path, columns, class_column, vocabulary):
    """Read and validate one mapping table; the result is indexed by the whitespace-collapsed source text."""
    t = pd.read_csv(path, dtype=str, keep_default_na=False)
    if list(t.columns) != columns:
        raise MappingError(f"{path.name}: columns must be {columns}, found {list(t.columns)}")
    if (t == "").any().any():
        raise MappingError(f"{path.name}: empty cells are not allowed")
    bad = sorted(set(t[class_column]) - vocabulary)
    if bad:
        raise MappingError(f"{path.name}: values {bad} in '{class_column}' are not in {sorted(vocabulary)}")
    if not set(t["low_confidence"]) <= {"true", "false"}:
        raise MappingError(f"{path.name}: low_confidence must be true or false")
    t["key"] = t[columns[0]].map(collapse)
    value_columns = columns[1:4]
    conflicts = t.groupby("key")[value_columns].nunique().max(axis=1)
    if (conflicts > 1).any():
        raise MappingError(f"{path.name}: texts that differ only by whitespace map to different values: "
                           f"{sorted(conflicts[conflicts > 1].index)}")
    return t.drop_duplicates("key").set_index("key")


def apply_mappings(clean, fm, rs):
    """Return (mapped DataFrame, list of warnings). Raises MappingError for unmapped texts."""
    fkeys = clean["failure_mode"].map(collapse)
    rkeys = clean["cause_element"].map(collapse)
    missing_f, missing_r = sorted(set(fkeys) - set(fm.index)), sorted(set(rkeys) - set(rs.index))
    if missing_f or missing_r:
        raise MappingError(f"unmapped failure modes: {missing_f}; unmapped cause elements: {missing_r}")
    out = clean.drop(columns=[KEYWORD_COLUMN]).copy()
    out["canonical_failure_mode"] = fkeys.map(fm["canonical_failure_mode"])
    out["failure_category"] = fkeys.map(fm["failure_category"])
    out["failure_mode_low_confidence"] = fkeys.map(fm["low_confidence"])
    out["canonical_resource"] = rkeys.map(rs["canonical_resource"])
    out["resource_class"] = rkeys.map(rs["resource_class"])
    out["resource_low_confidence"] = rkeys.map(rs["low_confidence"])
    warnings = []
    unused_f, unused_r = sorted(set(fm.index) - set(fkeys)), sorted(set(rs.index) - set(rkeys))
    if unused_f:
        warnings.append(f"failure_modes.csv rows not used by the data: {unused_f}")
    if unused_r:
        warnings.append(f"resources.csv rows not used by the data: {unused_r}")
    return out, warnings


def build(clean_path=None, fm_path=None, res_path=None):
    """Read the three inputs and return (mapped, warnings). Paths default to the module defaults at call time."""
    clean = pd.read_csv(clean_path or DEFAULT_CLEAN, dtype=str, keep_default_na=False)
    if KEYWORD_COLUMN not in clean.columns:
        raise MappingError(f"clean CSV has no {KEYWORD_COLUMN} column; was it produced by scripts/parse_fmea.py?")
    fm = load_table(fm_path or DEFAULT_FM, FM_COLUMNS, "failure_category", FAILURE_CATEGORIES)
    rs = load_table(res_path or DEFAULT_RES, RES_COLUMNS, "resource_class", RESOURCE_CLASSES)
    mapped, warnings = apply_mappings(clean, fm, rs)
    if len(mapped) != len(clean) or not mapped["fmea_id"].equals(clean["fmea_id"]):
        raise MappingError("row count or fmea_id order changed; this must never happen")
    return mapped, warnings


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--clean", type=Path, default=DEFAULT_CLEAN)
    ap.add_argument("--failure-modes", type=Path, default=DEFAULT_FM)
    ap.add_argument("--resources", type=Path, default=DEFAULT_RES)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)
    try:
        mapped, warnings = build(args.clean, args.failure_modes, args.resources)
    except MappingError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    mapped.to_csv(args.out, index=False, encoding="utf-8", lineterminator="\n")

    blocks = mapped.drop_duplicates(["case_id", "failure_mode_row"])
    print(f"Wrote {len(mapped)} rows to {args.out} (dropped keyword column {KEYWORD_COLUMN}; original text columns kept)")
    print(f"failure_mode: {mapped.failure_mode.map(collapse).nunique()} source texts -> "
          f"{mapped.canonical_failure_mode.nunique()} canonical names")
    print(f"cause_element: {mapped.cause_element.map(collapse).nunique()} source texts -> "
          f"{mapped.canonical_resource.nunique()} canonical names")
    print("failure-mode blocks per category:", blocks.failure_category.value_counts().to_dict())
    print("cause rows per resource class:", mapped.resource_class.value_counts().to_dict())
    for w in warnings:
        print("WARNING:", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
