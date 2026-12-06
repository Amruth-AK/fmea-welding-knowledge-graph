"""Checks for the competency questions in queries/*.rq and scripts/run_queries.py.

  A. The question set: 12 to 15 queries numbered CQ1.., each with question, type, needs and expected text; some need
     reasoning and some need the Wikidata/DBpedia snapshot.
  B. Every query only uses classes, properties and individuals that exist in the ontology or the instance data.
  C. Each header says what the query needs and the results agree: a query that needs reasoning returns no rows on the
     asserted graph and rows on the inferred graph; every other query returns the same rows on both.
  D. Every query returns at least one row on the inferred graph.
  E. Each result equals the answer computed independently from data/clean/fmea_mapped.csv, mappings/cases.csv,
     mappings/external_links.csv and data/external/external_info.json with pandas (no SPARQL, no RDF).
  F. The saved results (data/rdf/competency_results.json and, if present, docs/competency_results.md) equal a fresh run.

Run: python -I scripts/check_queries.py      (exit code 0 only if every check passes)
"""
import json
import math
import re
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import pandas as pd  # noqa: E402
from rdflib import Graph  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import reason  # noqa: E402
import run_queries  # noqa: E402

ROOT = reason.ROOT
results = []


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def half_up(x):
    return int(math.floor(x + 0.5))


# --- independent expectations (pandas only) -------------------------------------------------------------------------

def expectations():
    d = pd.read_csv(ROOT / "data" / "clean" / "fmea_mapped.csv")
    cases = pd.read_csv(ROOT / "mappings" / "cases.csv")
    links = pd.read_csv(ROOT / "mappings" / "external_links.csv").fillna("")
    ext = json.loads((ROOT / "data" / "external" / "external_info.json").read_text(encoding="utf-8"))
    label = dict(zip(cases["case_id"], cases["docx_name"]))
    d = d.merge(cases[["case_id", "process_family"]], on="case_id")
    d["case"] = d["case_id"].map(label)
    d["rpn"] = d["rpn_source"].astype(int)
    d["has_p"], d["has_d"] = d["prevention_control"].notna(), d["detection_control"].notna()
    x = {}

    t = d[(d["material"] == "Aluminium") & (d["welding_process"] == "TIG Welding")].sort_values(["rpn", "fmea_id"], ascending=[False, True])
    x["CQ1"] = ("ordered", [(r.fmea_id, r.case, r.process_step, r.canonical_failure_mode, r.cause.strip(), int(r.severity), int(r.occurrence), int(r.detection), r.rpn)
                            for r in t.itertuples()])

    a = cases[cases["material"] == "Aluminium"]
    x["CQ2"] = ("set", [(r.docx_name, r.welding_process, r.process_family, r.output_product) for r in a.itertuples()])

    r = d[d["fmea_id"] == "ROW_086"].iloc[0]
    x["CQ3"] = ("set", [(r.fmea_id, r.case, r.canonical_failure_mode, r.cause.strip(), r.rpn, r.source_file, r.source_sheet, int(r.source_row), int(r.failure_mode_row))])

    for cq, wanted in (("CQ4", lambda c: c.startswith("Group_")), ("CQ5", lambda c: c in ("InspectionOrMonitoringFailure", "ProcessSetupOrEquipmentFailure"))):
        s = d[d["failure_category"].map(wanted)].groupby("failure_category").size()
        x[cq] = ("set", [(k, int(v)) for k, v in s.items()])
    s = d[d["resource_class"].isin(["Equipment", "HumanActor", "Tooling"])].groupby("resource_class").size()
    x["CQ6"] = ("set", [(k, int(v)) for k, v in s.items()])

    kind = d.apply(lambda r: "prevention and detection" if r.has_p and r.has_d else "prevention only" if r.has_p else "detection only" if r.has_d else None, axis=1)
    x["CQ7"] = ("set", [(k, int(v)) for k, v in kind.dropna().value_counts().items()])
    x["CQ8"] = ("set", [(k, int(v)) for k, v in d.groupby("case").size().items()])

    arc = d[d["process_family"] == "ArcWelding"]  # family of the selected process, MIG Welding
    x["CQ9"] = ("set", [(fm, "same process" if (g["welding_process"] == "MIG Welding").any() else "same family",
                         "yes" if (g["material"] == "Aluminium").any() else "no", int(g["case_id"].nunique()), len(g), int(g["rpn"].max()))
                        for fm, g in arc.groupby("canonical_failure_mode")])

    rec = [(fm, int(g["case_id"].nunique()), len(g), ", ".join(sorted(f"case_{c}" for c in g["case_id"].unique())))
           for fm, g in d.groupby("canonical_failure_mode") if g["case_id"].nunique() > 1]
    x["CQ10"] = ("set", rec)

    top = d.sort_values(["rpn", "fmea_id"], ascending=[False, True])
    x["CQ11"] = ("ordered", [(r.fmea_id, r.rpn, r.case, r.welding_process, r.process_step, r.canonical_failure_mode, r.cause.strip(), r.source_file, int(r.source_row))
                             for r in top.head(5).itertuples()])
    x["CQ11_tie_at_cut"] = int(top.iloc[4]["rpn"]) == int(top.iloc[5]["rpn"])

    x["CQ12"] = ("set", [(k, len(g), int(g["rpn"].max()), half_up(g["rpn"].mean())) for k, g in d.groupby("resource_class")])

    rows = []
    for cat, g in d.groupby("failure_category"):
        for kind_name, col in (("prevention", "prevention_control"), ("detection", "detection_control")):
            for text, n in g.groupby(col)["fmea_id"].nunique().items():
                if n >= 2:
                    rows.append((cat, kind_name, text, int(n)))
    x["CQ13"] = ("set", rows)

    by_label = {}
    for item in ext["items"]:
        by_label[item["local_label"]] = item
    rows = []
    for r in links.itertuples():
        item = by_label[r.local_label]
        db = item.get("dbpedia")
        rows.append(("material" if r.kind == "material" else "welding process", r.local_label, r.match, r.wikidata_qid, r.wikidata_label,
                     r.wikidata_description or None, len(db["categories"]) if db else 0))
    x["CQ14"] = ("set", rows)
    return x


def as_tuples(result):
    return [tuple(row) for row in result["rows"]]


def plain(row):
    """A row with numpy numbers turned into Python numbers, so that equal values print equally."""
    return repr(tuple(v.item() if hasattr(v, "item") else v for v in row))


def compare(kind, got, want):
    if kind == "set":
        return sorted(map(plain, got)) == sorted(map(plain, want))
    return list(map(plain, got)) == list(map(plain, want))


# --- checks ---------------------------------------------------------------------------------------------------------

def main():
    queries = [run_queries.parse_query(p) for p in sorted(run_queries.QUERIES.glob("cq*.rq"))]
    ids = [q.get("id") for q in queries]
    needs = {q["id"]: q.get("needs", "").lower() for q in queries}
    reasoning_q = [i for i in ids if needs[i].startswith("reasoning")]
    snapshot_q = [i for i in ids if "snapshot" in needs[i]]
    complete = all(q.get(k) for q in queries for k in ("id", "question", "type", "needs", "expected"))
    record("A. question set", 12 <= len(queries) <= 15 and ids == [f"CQ{i}" for i in range(1, len(queries) + 1)] and complete
           and len(reasoning_q) >= 3 and len(snapshot_q) >= 1,
           f"{len(queries)} questions, {len(reasoning_q)} need reasoning, {len(snapshot_q)} need the snapshot")

    ontology = Graph().parse(reason.ONTOLOGY, format="turtle")
    data = Graph().parse(reason.DATA, format="turtle")
    known = {str(s) for s in set(ontology.subjects()) | set(data.subjects())}
    unknown = []
    for q in queries:
        for prefix, base in (("fmea", reason.NS), ("fd", "http://example.org/fmea/data/")):
            for name in set(re.findall(rf"(?<![\w]){prefix}:([A-Za-z_][\w]*)", q["sparql"])):
                if base + name not in known:
                    unknown.append(f"{q['id']} {prefix}:{name}")
    record("B. every fmea: and fd: name in the queries exists", not unknown, ", ".join(unknown[:6]))

    fresh, snapshot_date = run_queries.compute()
    by_id = {r["id"]: r for r in fresh}

    bad = []
    for i in ids:
        a, b = by_id[i]["without_reasoning"], by_id[i]["with_reasoning"]
        if i in reasoning_q:
            if a["rows"] or not b["rows"]:
                bad.append(f"{i} (needs reasoning: {len(a['rows'])} rows without, {len(b['rows'])} with)")
        elif a != b:
            bad.append(f"{i} (says it needs no reasoning but the results differ)")
    record("C. header 'needs' agrees with the results without and with reasoning", not bad, "; ".join(bad))

    empty = [i for i in ids if not by_id[i]["with_reasoning"]["rows"]]
    record("D. every query has an answer on the inferred graph", not empty, ", ".join(empty))

    want = expectations()
    wrong = []
    for i in ids:
        kind, expected = want[i]
        if not compare(kind, as_tuples(by_id[i]["with_reasoning"]), expected):
            wrong.append(i)
    record("E. results equal the independent computation from the CSV tables", not wrong and not want["CQ11_tie_at_cut"],
           "differ: " + ", ".join(wrong) if wrong else ("tie at the cut of CQ11" if want["CQ11_tie_at_cut"] else f"{len(ids)}/{len(ids)} equal"))

    saved_json = run_queries.JSON_OUT
    saved_doc = run_queries.DOC
    expected_json = json.dumps({"snapshot_date": snapshot_date, "questions": fresh}, indent=1, ensure_ascii=False) + "\n"
    ok_json = saved_json.exists() and saved_json.read_text(encoding="utf-8") == expected_json
    ok_doc = not saved_doc.exists() or saved_doc.read_text(encoding="utf-8") == run_queries.doc_markdown(fresh, snapshot_date)  # docs/ is optional
    record("F. saved results equal a fresh run", ok_json and ok_doc, "" if ok_json and ok_doc else
           f"json {'ok' if ok_json else 'differs'}, doc {'ok' if ok_doc else 'differs'}; run scripts/run_queries.py")

    passed = sum(results)
    print(f"\n{passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
