"""Parse the APIS IQ FMEA exports into one CSV row per cause.

Extraction rules: effects belong to the failure mode, there is one row per cause, and the severity of a row is the
highest severity of the effects of its failure mode. The column iso_6520_group is a coarse keyword classification
kept for comparison; downstream steps use the hand-made table mappings/failure_modes.csv.

Output:
  * case metadata (module, joint type, material, welding process) comes from mappings/cases.csv, each with a basis
    column that says where the annotation comes from;
  * every row carries its source sheet and Excel row (source_row = the cause cell,
    failure_mode_row = first row of its failure-mode block);
  * rows with the same duplicate key are flagged in duplicate_of, not dropped;
  * failure modes without a cause and causes or effects before any failure mode are reported
    instead of being skipped silently;
  * the effects of every failure mode are also written one per row to data/clean/fmea_effects.csv, with
    effect_id, source row and the severity of that effect; the 'effects' column of clean_fmea.csv holds the
    same texts joined with ' | '.

Usage: python scripts/parse_fmea.py [--src DIR] [--cases CSV] [--out CSV] [--effects-out CSV]
"""
import argparse
import re
import sys
import warnings
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC = ROOT / "data" / "raw" / "fmea-knowledge-reuse-dataset" / "Knowledge_base"
DEFAULT_CASES = ROOT / "mappings" / "cases.csv"
DEFAULT_OUT = ROOT / "data" / "clean" / "clean_fmea.csv"
DEFAULT_EFFECTS = ROOT / "data" / "clean" / "fmea_effects.csv"

SHEET = "FMEA Form"
HEADER_IDX = 5          # pandas header=5: the header is Excel row 6
EXCEL_ROW_OFFSET = 7    # DataFrame index 0 is Excel row 7, so Excel row = index + 7

# Extracted content of each row.
CORE_COLUMNS = [
    "fmea_id", "module_name", "joint_type", "material", "welding_process", "process_step",
    "function", "failure_mode", "iso_6520_group", "effects", "severity", "cause_element", "cause",
    "prevention_control", "detection_control", "occurrence", "detection", "rpn_source",
    "source_file", "rpn_check",
]
# Provenance and annotation columns, appended after the content columns.
NEW_COLUMNS = [
    "case_id", "source_sheet", "source_row", "failure_mode_row",
    "module_name_basis", "joint_type_basis", "material_basis", "process_basis", "duplicate_of",
]
ANNOTATION_FIELDS = ["module_name", "joint_type", "material", "welding_process"]
CASE_COLUMNS = [
    "parse_order", "case_id", "docx_name", "xlsx_filename", "module_name", "module_name_basis",
    "joint_type", "joint_type_basis", "material", "material_basis",
    "welding_process", "process_basis", "process_family", "output_product",
]  # optional extra columns: process_evidence, notes (not used by the parser)
DUPLICATE_KEY = ["source_file", "process_step", "failure_mode", "cause_element", "cause"]
INT_COLUMNS = ["severity", "occurrence", "detection", "rpn_source"]
# One row per effect cell. (case_id, failure_mode_row) links an effect to the entries of its failure mode.
EFFECT_COLUMNS = ["effect_id", "case_id", "source_file", "source_sheet", "failure_mode_row", "effect_row",
                  "effect_text", "effect_severity"]

warnings.filterwarnings("ignore", message="Workbook contains no default style")


# ---- text helpers -----------------------------------------------------------------------------
def map_iso_6520(text):  # coarse keyword classification, kept for comparison only
    t = str(text).lower()
    if any(k in t for k in ["crack", "tear", "fracture", "fissure", "improper cooling"]):
        return "Group_100_Cracks"
    elif any(k in t for k in ["pore", "porosity", "gas", "shielding", "cavity", "void"]):
        return "Group_200_Cavities"
    elif any(k in t for k in ["incomplete fusion", "lack of fusion", "penetration", "weak spot strength", "weak weld"]):
        return "Group_400_LackOfFusion"
    return "Group_500_ImperfectShape"


def clean_text(v):
    if pd.isna(v):
        return ""
    return re.sub(r"\s*\n\s*", " ", str(v).strip()).strip()


def split_bracket(s):
    """'[Operator] / Incorrect setup' -> ('Operator', 'Incorrect setup')"""
    m = re.match(r"^\[(.*?)\]\s*/?\s*(.*)$", s, flags=re.S)
    return (m.group(1).strip(), m.group(2).strip()) if m else ("", s)


def to_int(v):
    n = pd.to_numeric(v, errors="coerce")
    return int(n) if pd.notna(n) else None


# ---- parsing ----------------------------------------------------------------------------------
def load_cases(path):
    """Read mappings/cases.csv, sorted by parse_order (this fixes the order of the fmea_ids)."""
    cases = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in CASE_COLUMNS if c not in cases.columns]
    if missing:
        raise ValueError(f"{path}: missing columns {missing}")
    empty = [c for c in CASE_COLUMNS if (cases[c].str.strip() == "").any()]
    if empty:
        raise ValueError(f"{path}: empty cells in columns {empty} (write 'not stated' explicitly)")
    return cases.sort_values("parse_order", key=lambda s: s.astype(int)).reset_index(drop=True)


def parse_file(path, case):
    """Return (rows, skipped, effects) for one workbook. rows has one dict per cause, effects one per effect cell."""
    df = pd.read_excel(path, sheet_name=SHEET, header=HEADER_IDX)
    c = df.columns  # 0 Function,1 Failure,4 Effect,5 S,9 Cause,10 O,11 Prev,12 Det,13 D,14 RPN
    meta = {k: case[k] for k in ANNOTATION_FIELDS}
    extra = {
        "case_id": case["case_id"], "source_sheet": SHEET,
        "module_name_basis": case["module_name_basis"], "joint_type_basis": case["joint_type_basis"],
        "material_basis": case["material_basis"], "process_basis": case["process_basis"],
    }
    rows, skipped, effects = [], [], []
    step, func, block = "General Welding", "", None

    def flush():
        nonlocal block
        if block is not None:
            if block["causes"]:
                s_max = max([e["S"] for e in block["effects"] if e["S"] is not None], default=None)
                for cz in block["causes"]:
                    rows.append({**meta, **extra, "process_step": block["step"], "function": block["func"],
                                 "failure_mode": block["fm"], "iso_6520_group": map_iso_6520(block["fm"]),
                                 "effects": " | ".join(e["text"] for e in block["effects"]),
                                 "severity": s_max, **cz, "source_file": path.name,
                                 "failure_mode_row": block["fm_row"]})
                for e in block["effects"]:
                    effects.append({"case_id": case["case_id"], "source_file": path.name, "source_sheet": SHEET,
                                    "failure_mode_row": block["fm_row"], "effect_row": e["row"],
                                    "effect_text": e["text"], "effect_severity": e["S"]})
            else:
                skipped.append({"file": path.name, "excel_row": block["fm_row"],
                                "reason": "failure mode without any cause", "text": block["fm"]})
        block = None

    for idx, r in df.iterrows():
        excel_row = idx + EXCEL_ROW_OFFSET
        a = clean_text(r[c[0]])
        if a.startswith("System element:"):
            flush()
            step = a.replace("System element:", "").strip()
            func = ""
            continue
        if a:
            func = a
        fm, cau, eff = clean_text(r[c[1]]), clean_text(r[c[9]]), clean_text(r[c[4]])

        if fm:  # a new failure mode starts a new block
            flush()
            block = {"step": step, "func": func, "fm": fm, "fm_row": excel_row, "effects": [], "causes": []}
        if block is None:
            if cau or eff:
                skipped.append({"file": path.name, "excel_row": excel_row,
                                "reason": "cause or effect before any failure mode", "text": cau or eff})
            continue

        if eff:  # effects belong to the failure mode, not to one cause row
            item, txt = split_bracket(eff)
            block["effects"].append({"text": eff, "item": item, "effect_text": txt, "S": to_int(r[c[5]]), "row": excel_row})
        if cau:
            el, txt = split_bracket(cau)
            block["causes"].append({
                "cause_element": el, "cause": txt,
                "prevention_control": clean_text(r[c[11]]), "detection_control": clean_text(r[c[12]]),
                "occurrence": to_int(r[c[10]]), "detection": to_int(r[c[13]]),
                "rpn_source": to_int(r[c[14]]), "source_row": excel_row})
    flush()
    return rows, skipped, effects


def parse_all(src_dir, cases):
    """Parse every case in `cases` (in order). Returns (entries DataFrame, effects DataFrame, skipped)."""
    rows, skipped, effect_rows = [], [], []
    for case in cases.to_dict("records"):
        path = Path(src_dir) / case["xlsx_filename"]
        if not path.is_file():
            raise FileNotFoundError(f"case {case['case_id']}: {path} not found")
        file_rows, file_skipped, file_effects = parse_file(path, case)
        rows += file_rows
        skipped += file_skipped
        effect_rows += file_effects

    out = pd.DataFrame(rows)
    out.insert(0, "fmea_id", [f"ROW_{i + 1:03d}" for i in range(len(out))])
    for col in INT_COLUMNS:
        out[col] = out[col].astype("Int64")  # keeps whole numbers and blanks, never "7.0"
    out["rpn_check"] = out["severity"] * out["occurrence"] * out["detection"]

    # Rows with the same key are kept and flagged, not dropped.
    first_id = out.groupby(DUPLICATE_KEY, sort=False)["fmea_id"].transform("first")
    out["duplicate_of"] = first_id.where(out.duplicated(subset=DUPLICATE_KEY, keep="first"), "")

    effects = pd.DataFrame(effect_rows)
    effects.insert(0, "effect_id", [f"EFF_{i + 1:03d}" for i in range(len(effects))])
    effects["effect_severity"] = effects["effect_severity"].astype("Int64")
    return out[CORE_COLUMNS + NEW_COLUMNS], effects[EFFECT_COLUMNS], skipped


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC, help="folder with the FMEA .xlsx files")
    ap.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="hand-made case mapping CSV")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output CSV")
    ap.add_argument("--effects-out", type=Path, default=DEFAULT_EFFECTS, help="effects CSV (one row per effect)")
    args = ap.parse_args(argv)

    cases = load_cases(args.cases)
    out, effects, skipped = parse_all(args.src, cases)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(args.out, index=False, encoding="utf-8", lineterminator="\n")
    effects.to_csv(args.effects_out, index=False, encoding="utf-8", lineterminator="\n")

    bad = out[out["rpn_check"].isna() | (out["rpn_check"] != out["rpn_source"])]
    dups = out[out["duplicate_of"] != ""]
    print(f"Wrote {len(out)} rows to {args.out} and {len(effects)} effects to {args.effects_out}")
    print(out.groupby("source_file", sort=False).size().to_string())
    print(f"RPN mismatches vs. source: {len(bad)}")
    print(f"Rows flagged as duplicates (kept, not dropped): {len(dups)}")
    for _, d in dups.iterrows():
        print(f"  {d.fmea_id} duplicates {d.duplicate_of}: {d.source_file} row {d.source_row}")
    print(f"Skipped items (reported, not silent): {len(skipped)}")
    for s in skipped:
        print(f"  {s['file']} row {s['excel_row']}: {s['reason']}: {s['text'][:60]}")
    return 1 if len(bad) else 0


if __name__ == "__main__":
    sys.exit(main())
