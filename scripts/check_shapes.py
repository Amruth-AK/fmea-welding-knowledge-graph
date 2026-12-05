"""Checks for shapes/fmea_shapes.ttl and scripts/validate.py.

  A. The shapes file parses and defines exactly the expected 13 node shapes, each with a target class and a label.
  B. The saved inferred graph has no violation; the only warnings are the three entries with one kind of control.
  C. Asserted versus inferred: without reasoning every entry fails the control shape and every case the entry
     shape (110 violations); with reasoning none.
  D. data/rdf/shacl_summary.json (and docs/shacl_results.md, if present) equal a fresh validation.
  E. Mutation tests: for every shape, a deliberately broken copy of the inferred graph must produce the expected
     result (shape, constraint, focus node). Each mutation is applied to a copy; no project file changes.
  F. Every shape fired in at least one mutation, so no shape is vacuous.

Run: python -I scripts/check_shapes.py      (exit code 0 only if every check passes)
"""
import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
from rdflib import Graph, Literal, Namespace, URIRef  # noqa: E402
from rdflib.namespace import DCTERMS, PROV, RDF, RDFS, SKOS, XSD  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import validate as val  # noqa: E402

FMEA, FD, SH = val.FMEA, Namespace("http://example.org/fmea/data/"), val.SH
EXPECTED_SHAPES = {
    "FMEAEntryShape", "EntryBothControlsShape", "CauseShape", "EffectShape", "ControlShape", "SourceRowShape",
    "FailureModeShape", "CauseOriginShape", "CaseShape", "WeldingProcessShape", "MaterialShape", "ProductShape", "ProcessStepShape"}
EXPECTED_WARNINGS = {("ROW_037", "hasDetectionControl"), ("ROW_089", "hasDetectionControl"), ("ROW_046", "hasPreventionControl")}
results = []


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def one(g, s, p):
    return next(iter(g.objects(s, p)))


def replace(g, s, p, value):
    for o in list(g.objects(s, p)):
        g.remove((s, p, o))
    g.add((s, p, value))


def strip(g, s, p):
    for o in list(g.objects(s, p)):
        g.remove((s, p, o))


def int_lit(n):
    return Literal(n, datatype=XSD.integer)


E1, C1, EFF1 = FD["entry_ROW_001"], FD["cause_ROW_001"], FD["effect_EFF_001"]
SRC, CASE5 = FD["source_5_8"], FD["case_5"]
FM_FUSION, ORIGIN_OP = FD["failuremode_Incomplete_fusion"], FD["origin_Operator"]
PROC, MAT, STEP = FD["process_TIG_Welding"], FD["material_Steel"], FD["step_5_Steel_strip_Preperation"]


def drop_all_controls(g):
    for p in (FMEA.hasPreventionControl, FMEA.hasDetectionControl, FMEA.hasControl):
        strip(g, E1, p)


def drop_detection_control(g):
    d = one(g, E1, FMEA.hasDetectionControl)
    g.remove((E1, FMEA.hasDetectionControl, d))
    g.remove((E1, FMEA.hasControl, d))


def retype_bare(g, s, keep):
    for t in list(g.objects(s, RDF.type)):
        if t not in keep:
            g.remove((s, RDF.type, t))


# (name, shape evaluated, mutate(g), expected results as (severity, shape, path or component, focus id, message part))
MUTATIONS = [
    ("severity 11", "FMEAEntryShape", lambda g: replace(g, E1, FMEA.severity, int_lit(11)),
     [("Violation", "FMEAEntryShape", "severity", "entry_ROW_001", "from 1 to 10")]),
    ("occurrence as a string", "FMEAEntryShape", lambda g: replace(g, E1, FMEA.occurrence, Literal("5")),
     [("Violation", "FMEAEntryShape", "occurrence", "entry_ROW_001", "from 1 to 10")]),
    ("no case", "FMEAEntryShape", lambda g: strip(g, E1, FMEA.forCase),
     [("Violation", "FMEAEntryShape", "forCase", "entry_ROW_001", "exactly one case")]),
    ("two failure modes", "FMEAEntryShape", lambda g: g.add((E1, FMEA.hasFailureMode, FM_FUSION)),
     [("Violation", "FMEAEntryShape", "hasFailureMode", "entry_ROW_001", "exactly one canonical failure mode")]),
    ("RPN differs from S x O x D", "FMEAEntryShape", lambda g: replace(g, E1, FMEA.rpn, int_lit(999)),
     [("Violation", "FMEAEntryShape", "SPARQL", "entry_ROW_001", "differs from severity x occurrence x detection")]),
    ("severity differs from the highest effect severity (RPN kept consistent)", "FMEAEntryShape",
     lambda g: (replace(g, E1, FMEA.severity, int_lit(5)), replace(g, E1, FMEA.rpn, int_lit(5 * 5 * 3))),
     [("Violation", "FMEAEntryShape", "SPARQL", "entry_ROW_001", "highest severity")]),
    ("source file differs from the workbook of the case", "FMEAEntryShape", lambda g: replace(g, SRC, FMEA.sourceFile, Literal("other.xlsx")),
     [("Violation", "FMEAEntryShape", "SPARQL", "entry_ROW_001", "not the workbook")]),
    ("no control at all", "FMEAEntryShape", drop_all_controls,
     [("Violation", "FMEAEntryShape", "hasControl", "entry_ROW_001", "at least one control")]),
    ("no effect", "FMEAEntryShape", lambda g: strip(g, E1, FMEA.hasEffect),
     [("Violation", "FMEAEntryShape", "hasEffect", "entry_ROW_001", "at least one effect")]),
    ("no source row", "FMEAEntryShape", lambda g: strip(g, E1, PROV.wasDerivedFrom),
     [("Violation", "FMEAEntryShape", "wasDerivedFrom", "entry_ROW_001", "exactly one source row")]),
    ("two identifiers", "FMEAEntryShape", lambda g: g.add((E1, DCTERMS.identifier, Literal("ROW_999"))),
     [("Violation", "FMEAEntryShape", "identifier", "entry_ROW_001", "exactly one identifier")]),
    ("warning: no detection control, a prevention control remains", "EntryBothControlsShape", drop_detection_control,
     [("Warning", "EntryBothControlsShape", "hasDetectionControl", "entry_ROW_001", "no detection control")]),
    ("cause without a cause origin", "CauseShape", lambda g: strip(g, C1, FMEA.attributedTo),
     [("Violation", "CauseShape", "attributedTo", "cause_ROW_001", "exactly one cause origin")]),
    ("cause attributed to something that is no cause origin", "CauseShape", lambda g: replace(g, C1, FMEA.attributedTo, FM_FUSION),
     [("Violation", "CauseShape", "attributedTo", "cause_ROW_001", "exactly one cause origin")]),
    ("effect severity 0", "EffectShape", lambda g: replace(g, EFF1, FMEA.effectSeverity, int_lit(0)),
     [("Violation", "EffectShape", "effectSeverity", "effect_EFF_001", "from 1 to 10")]),
    ("control without text", "ControlShape", lambda g: strip(g, one(g, E1, FMEA.hasDetectionControl), FMEA.controlText),
     [("Violation", "ControlShape", "controlText", "control_detection_838126b58e", "non-empty text")]),
    ("source row number 3", "SourceRowShape", lambda g: replace(g, SRC, FMEA.sourceRowNumber, int_lit(3)),
     [("Violation", "SourceRowShape", "sourceRowNumber", "source_5_8", "start at Excel row 7")]),
    ("failure mode block after the source row", "SourceRowShape", lambda g: replace(g, SRC, FMEA.failureModeRowNumber, int_lit(20)),
     [("Violation", "SourceRowShape", "SPARQL", "source_5_8", "starts at row 20")]),
    ("failure mode of no kind", "FailureModeShape", lambda g: retype_bare(g, FM_FUSION, {FMEA.FailureMode, FMEA.CanonicalTerm}),
     [("Violation", "FailureModeShape", "Xone", "failuremode_Incomplete_fusion", "exactly one of")]),
    ("cause origin of no kind", "CauseOriginShape", lambda g: retype_bare(g, ORIGIN_OP, {FMEA.CauseOrigin, FMEA.CanonicalTerm}),
     [("Violation", "CauseOriginShape", "Xone", "origin_Operator", "exactly one of")]),
    ("case without material", "CaseShape", lambda g: strip(g, CASE5, FMEA.usesMaterial),
     [("Violation", "CaseShape", "usesMaterial", "case_5", "exactly one material")]),
    ("case without entries", "CaseShape", lambda g: strip(g, CASE5, FMEA.hasEntry),
     [("Violation", "CaseShape", "hasEntry", "case_5", "at least one entry")]),
    ("welding process without a family", "WeldingProcessShape", lambda g: g.remove((PROC, RDF.type, FMEA.ArcWelding)),
     [("Violation", "WeldingProcessShape", "Or", "process_TIG_Welding", "process family")]),
    ("material without label", "MaterialShape", lambda g: strip(g, MAT, RDFS.label),
     [("Violation", "MaterialShape", "label", "material_Steel", "exactly one label")]),
    ("product without label", "ProductShape", lambda g: strip(g, one(g, CASE5, FMEA.producesProduct), RDFS.label),
     [("Violation", "ProductShape", "label", "product_Welded_Steel_Pipes", "exactly one label")]),
    ("process step without label", "ProcessStepShape", lambda g: strip(g, STEP, RDFS.label),
     [("Violation", "ProcessStepShape", "label", "step_5_Steel_strip_Preperation", "exactly one label")]),
]


def matches(found, expected):
    sev, shape, key, focus, part = expected
    return any(r["severity"] == sev and r["shape"] == shape and (r["path"] or r["component"]) == key
               and r["focus_id"] == focus and part in r["message"] for r in found)


def main():
    shapes = Graph().parse(val.SHAPES, format="turtle")
    node_shapes = {val.local(s) for s in shapes.subjects(RDF.type, SH.NodeShape)}
    incomplete = [val.local(s) for s in shapes.subjects(RDF.type, SH.NodeShape)
                  if shapes.value(s, SH.targetClass) is None or shapes.value(s, RDFS.label) is None]
    record("A. the shapes file defines exactly the expected 13 node shapes, each with a target class and a label",
           node_shapes == EXPECTED_SHAPES and not incomplete,
           f"{len(node_shapes)} shapes" if node_shapes == EXPECTED_SHAPES else f"extra {sorted(node_shapes - EXPECTED_SHAPES)}, missing {sorted(EXPECTED_SHAPES - node_shapes)}")

    summary, _report, _shapes, inferred = val.compute()
    viol = [r for r in summary["results"] if r["severity"] == "Violation"]
    warn = {(r["focus_id"], r["path"]) for r in summary["results"] if r["severity"] == "Warning"}
    record("B. the saved inferred graph has no violation; the only warnings are the three single-control entries",
           not viol and warn == EXPECTED_WARNINGS, f"{summary['inferred']['entries']} entries, {len(viol)} violations, warnings {sorted(warn)}")

    ass, inf = summary["asserted"], summary["inferred"]
    by = ass["violations_by_shape_and_path"]
    n_cases = len(list(inferred.subjects(RDF.type, FMEA.Case)))
    record("C. without reasoning every entry fails the control shape and every case the entry shape; with reasoning none does",
           by == {"FMEAEntryShape / hasControl": inf["entries"], "CaseShape / hasEntry": n_cases} and inf["violations"] == 0,
           f"asserted {ass['violations']} violations {by}; inferred {inf['violations']}")

    summary_ok = val.SUMMARY.is_file() and json.loads(val.SUMMARY.read_text(encoding="utf-8")) == json.loads(json.dumps(summary))
    doc_ok = not val.DOC.is_file() or val.DOC.read_text(encoding="utf-8") == val.doc_markdown(summary, shapes, inferred)
    record("D. shacl_summary.json (and the generated note) equal a fresh validation", summary_ok and doc_ok,
           "" if summary_ok and doc_ok else "run scripts/validate.py to refresh them")

    failed, fired = [], set()
    for name, shape, mutate, expected in MUTATIONS:
        g = Graph()
        g += inferred
        mutate(g)
        try:
            found, _ = val.validate_graph(g, shapes, use_shapes=[shape])
        except Exception as e:  # for example a shape that no longer exists: report it, do not crash
            failed.append(f"{name}: validation could not run ({type(e).__name__})")
            continue
        for r in found:
            r["focus_id"] = val.local(r["focus"])
        missing = [e for e in expected if not matches(found, e)]
        if missing:
            failed.append(f"{name}: expected {missing[0][1:4]}, found {[(r['severity'], r['path'] or r['component'], r['focus_id']) for r in found][:3]}")
        else:
            fired.add(shape)
    record(f"E. each of the {len(MUTATIONS)} mutations produces the expected shape, constraint and focus node",
           not failed, "; ".join(failed[:3]) or f"{len(MUTATIONS)} mutations")
    record("F. every shape fired in at least one mutation", fired == EXPECTED_SHAPES,
           f"never fired: {sorted(EXPECTED_SHAPES - fired)}" if fired != EXPECTED_SHAPES else f"{len(fired)} of {len(EXPECTED_SHAPES)} shapes")

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
