"""Checks for scripts/parse_fmea.py: the output is compared directly with the raw workbooks.

  A. every output row traces back to its source cell: the xlsx cell at source_row holds the same cause,
     controls, O, D and RPN, and the cell at failure_mode_row the failure mode;
  B. completeness: causes and failure modes counted straight from the raw cells (without the parser's block
     logic) equal what the parser produced, and nothing was skipped;
  C. RPN = S x O x D matches the source RPN for every row;
  D. fmea_id and (source_file, source_row) are unique;
  E. annotation basis columns are filled from the allowed vocabulary;
  F. effects table: one row per effect cell, with text and severity equal to its cell;
  G. per failure-mode block, the effects agree with the joined 'effects' column and the entry severity;
  H. effect_id is unique, and clean_fmea.csv and fmea_effects.csv on disk equal a fresh parse.

Run: python -I scripts/check_parser.py      (exit code 0 only if every check passes)
"""
import io
import sys
from pathlib import Path

import openpyxl
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import parse_fmea as pf  # noqa: E402

BASIS_VOCABULARY = {"docx", "inferred", "unverified", "not stated"}
CAUSE_COL, FM_COL, O_COL, PREV_COL, DET_COL, D_COL, RPN_COL = 10, 2, 11, 12, 13, 14, 15
EFFECT_COL, SEV_COL = 5, 6

results = []


def record(name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def same_as_file(df, path):
    """True when the CSV on disk holds exactly what `df` would be written as."""
    if not path.is_file():
        return False
    buf = io.StringIO()
    df.to_csv(buf, index=False, lineterminator="\n")
    fresh = pd.read_csv(io.StringIO(buf.getvalue()), dtype=str, keep_default_na=False)
    return fresh.equals(pd.read_csv(path, dtype=str, keep_default_na=False))


def num(v):
    return None if pd.isna(v) else int(v)


def raw_counts(path):
    """(cause cells, failure-mode cells) counted directly from the sheet, ignoring banner rows."""
    ws = openpyxl.load_workbook(path, data_only=True)[pf.SHEET]
    causes = fms = 0
    for r in range(pf.EXCEL_ROW_OFFSET, ws.max_row + 1):
        if pf.clean_text(ws.cell(r, 1).value).startswith("System element:"):
            continue
        causes += bool(pf.clean_text(ws.cell(r, CAUSE_COL).value))
        fms += bool(pf.clean_text(ws.cell(r, FM_COL).value))
    return causes, fms


def main():
    cases = pf.load_cases(pf.DEFAULT_CASES)
    full, effects, skipped = pf.parse_all(pf.DEFAULT_SRC, cases)

    # A. every row traces back to its source cell
    workbooks, failures = {}, []
    for row in full.itertuples(index=False):
        ws = workbooks.setdefault(row.source_file, openpyxl.load_workbook(
            pf.DEFAULT_SRC / row.source_file, data_only=True)[row.source_sheet])
        cell = lambda col, r=row.source_row: ws.cell(r, col).value  # noqa: E731
        got = {
            "cause": pf.split_bracket(pf.clean_text(cell(CAUSE_COL))),
            "failure_mode": pf.clean_text(ws.cell(row.failure_mode_row, FM_COL).value),
            "prevention": pf.clean_text(cell(PREV_COL)), "detection_control": pf.clean_text(cell(DET_COL)),
            "O": pf.to_int(cell(O_COL)), "D": pf.to_int(cell(D_COL)), "RPN": pf.to_int(cell(RPN_COL)),
        }
        want = {
            "cause": (row.cause_element, row.cause), "failure_mode": row.failure_mode,
            "prevention": row.prevention_control, "detection_control": row.detection_control,
            "O": num(row.occurrence), "D": num(row.detection), "RPN": num(row.rpn_source),
        }
        for k in want:
            if got[k] != want[k]:
                failures.append(f"{row.fmea_id} {k}: sheet {got[k]!r} vs csv {want[k]!r}")
        if not row.source_row >= row.failure_mode_row:
            failures.append(f"{row.fmea_id}: source_row before failure_mode_row")
    record("A. every row matches its source cell (cause, controls, O, D, RPN, failure mode)",
           not failures, "; ".join(failures[:5]) or f"{len(full)} rows traced to file + sheet + Excel row")

    # B. completeness against counts taken straight from the raw cells
    problems, table = [], []
    for case in cases.to_dict("records"):
        sub = full[full["source_file"] == case["xlsx_filename"]]
        causes, fms = raw_counts(pf.DEFAULT_SRC / case["xlsx_filename"])
        parsed_causes, parsed_fms = len(sub), sub["failure_mode_row"].nunique()
        table.append(f"{case['xlsx_filename'][:44]:44} causes {parsed_causes:3}/{causes:3}  failure modes {parsed_fms:3}/{fms:3}")
        if (parsed_causes, parsed_fms) != (causes, fms):
            problems.append(f"{case['xlsx_filename']}: parsed {parsed_causes}/{parsed_fms} vs raw {causes}/{fms}")
    for line in table:
        print("      " + line)
    n_fm = full.groupby("source_file")["failure_mode_row"].nunique().sum()
    record("B. parsed causes and failure modes equal the raw cell counts; nothing skipped",
           not problems and not skipped,
           "; ".join(problems) or f"{len(full)} causes, {n_fm} failure modes, {len(skipped)} skipped")

    # C. RPN
    bad = full[full["rpn_check"].isna() | (full["rpn_check"] != full["rpn_source"])]
    record("C. RPN = S x O x D matches the source RPN for every row", bad.empty, f"{len(bad)} mismatches in {len(full)} rows")

    # D. uniqueness (rows with the same duplicate key are kept and only reported)
    unique = full["fmea_id"].is_unique and not full.duplicated(subset=["source_file", "source_row"]).any()
    record("D. fmea_id and (source_file, source_row) are unique", unique,
           f"{int((full['duplicate_of'] != '').sum())} rows flagged as duplicates (kept in the output)")

    # E. annotation basis columns
    basis_cols = ["joint_type_basis", "material_basis", "process_basis"]
    bad_basis = full[~full[basis_cols].isin(BASIS_VOCABULARY).all(axis=1)]
    bad_module = full[full["module_name_basis"] != "annotation"]
    record("E. annotation basis columns are filled from the allowed vocabulary",
           bad_basis.empty and bad_module.empty,
           f"allowed: {sorted(BASIS_VOCABULARY)}; module_name_basis is always 'annotation'")

    # F. effects table (one row per effect cell, with its own source row and severity)
    problems, total_raw = [], 0
    for case in cases.to_dict("records"):
        fname = case["xlsx_filename"]
        ws = workbooks.get(fname) or openpyxl.load_workbook(pf.DEFAULT_SRC / fname, data_only=True)[pf.SHEET]
        raw_n = sum(
            bool(pf.clean_text(ws.cell(r, EFFECT_COL).value))
            for r in range(pf.EXCEL_ROW_OFFSET, ws.max_row + 1)
            if not pf.clean_text(ws.cell(r, 1).value).startswith("System element:"))
        sub = effects[effects["source_file"] == fname]
        total_raw += raw_n
        if len(sub) != raw_n:
            problems.append(f"{fname}: {len(sub)} effects vs {raw_n} raw effect cells")
        for e in sub.itertuples(index=False):
            if pf.clean_text(ws.cell(e.effect_row, EFFECT_COL).value) != e.effect_text:
                problems.append(f"{e.effect_id}: text differs from cell row {e.effect_row}")
            if pf.to_int(ws.cell(e.effect_row, SEV_COL).value) != num(e.effect_severity):
                problems.append(f"{e.effect_id}: severity differs from cell row {e.effect_row}")
    record("F. effects table: counts equal the raw effect cells; text and severity of every effect equal its cell",
           not problems, "; ".join(problems[:4]) or f"{len(effects)} effects traced to file + sheet + Excel row (raw count {total_raw})")

    # G. effects agree with the entries of their failure-mode block
    joined = effects.groupby(["case_id", "failure_mode_row"], sort=False).effect_text.agg(" | ".join)
    top = effects.groupby(["case_id", "failure_mode_row"], sort=False).effect_severity.max()
    block_problems = []
    entry_blocks = set(zip(full.case_id, full.failure_mode_row))
    if entry_blocks != set(joined.index):
        block_problems.append("failure-mode blocks of entries and effects differ")
    for row in full.itertuples(index=False):
        key = (row.case_id, row.failure_mode_row)
        if row.effects != joined.get(key) or num(row.severity) != num(top.get(key)):
            block_problems.append(f"{row.fmea_id}: effects or severity differ from its failure-mode block")
    record("G. per failure-mode block, the effects joined with ' | ' equal the 'effects' column and the highest effect severity equals 'severity'",
           not block_problems, "; ".join(block_problems[:3]) or f"{len(entry_blocks)} blocks, {len(full)} entries")

    # H. the files on disk are up to date
    stale = [p.name for df, p in ((full, pf.DEFAULT_OUT), (effects, pf.DEFAULT_EFFECTS)) if not same_as_file(df, p)]
    record("H. effect_id is unique, and clean_fmea.csv and fmea_effects.csv on disk equal a fresh parse",
           effects.effect_id.is_unique and not stale,
           f"stale: {stale}; run scripts/parse_fmea.py" if stale else "")

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
