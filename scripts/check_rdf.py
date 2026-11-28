"""Checks for scripts/convert_to_rdf.py and data/rdf/fmea_data.ttl.

  A. Column map: every column of every input CSV is in COLUMN_MAP (and the other way round), and every
     'not carried' column has a reason. The converter itself refuses to run otherwise.
  B. Fresh: the Turtle file on disk holds exactly the triples of a fresh conversion.
  C. Round trip: the graph is read back with plain rdflib navigation (not the converter's code) and every
     'carried' column of every row of every CSV is compared with it; the set of columns compared must equal
     the set of 'carried' columns of COLUMN_MAP, so a carried column that is never compared fails.
  D. Shape: counts of entries, causes, effects; each entry has exactly one failure mode, cause, case, rating
     set and source row, at least one effect and at least one control; every class and property used in the
     data is declared in ontology/fmea.ttl.
  E. Links: skos:exactMatch triples are exactly those listed in mappings/external_links.csv.
  F. Reasoning: ontology + data are closed with owlrl (OWL-RL), which reports no inconsistency; counts that
     need inference (entries per failure category, per cause origin class, per process family, entries with
     any control) match the CSVs, and are 0 without the closure.

Run: python -I scripts/check_rdf.py      (exit code 0 only if every check passes)
"""
import sys
import warnings
from collections import Counter
from pathlib import Path

warnings.filterwarnings("ignore")
import owlrl  # noqa: E402
import pandas as pd  # noqa: E402
from rdflib import Graph, Literal, URIRef  # noqa: E402
from rdflib.namespace import OWL, PROV, RDF, RDFS, SKOS  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import convert_to_rdf as cv  # noqa: E402

FMEA, FD, NS = cv.FMEA, cv.FD, str(cv.FMEA)
DEFAULT_DATA = cv.DEFAULT_OUT
DEFAULT_ONTOLOGY = cv.ROOT / "ontology" / "fmea.ttl"
DAML_ERROR = URIRef("http://www.daml.org/2002/03/agents/agent-ont#error")
FAMILIES = ("ArcWelding", "ResistanceWelding", "FrictionWelding", "BeamWelding")

results = []


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def local(uri):
    return str(uri)[len(NS):]


def main():
    # ---- A. column map ----
    try:
        tables = cv.read_tables()
        reasons = [(n, c) for n, cols in cv.COLUMN_MAP.items() for c, tr, why in cols if tr == cv.N and not why.strip()]
        record("A. every CSV column is in COLUMN_MAP and vice versa; every 'not carried' column has a reason",
               not reasons, "; ".join(f"{n}.{c}" for n, c in reasons) or
               ", ".join(f"{n}: {len(t.columns)} columns" for n, t in tables.items()))
    except cv.ConversionError as e:
        record("A. every CSV column is in COLUMN_MAP and vice versa", False, str(e)[:300])
        return 1

    g = Graph()
    g.parse(DEFAULT_DATA, format="turtle")
    onto = Graph()
    onto.parse(DEFAULT_ONTOLOGY, format="turtle")

    # ---- B. fresh ----
    try:
        fresh, stats = cv.build()
        record("B. fmea_data.ttl on disk equals a fresh conversion of the CSVs", set(g) == set(fresh),
               f"{len(g)} triples" if set(g) == set(fresh) else f"{len(set(g) ^ set(fresh))} triples differ; run scripts/convert_to_rdf.py")
    except cv.ConversionError as e:
        record("B. fmea_data.ttl on disk equals a fresh conversion of the CSVs", False, str(e)[:300])

    # ---- C. round trip ----
    verified = {name: set() for name in cv.COLUMN_MAP}
    problems = []

    def eq(name, col, got, want, ctx):
        verified[name].add(col)
        if got != want:
            problems.append(f"{name}.{col} {ctx}: graph {got!r} vs csv {want!r}")

    def val(s, p, ctx):
        vals = list(g.objects(s, p))
        if len(vals) != 1:
            problems.append(f"{ctx}: expected one value of {local(p) if str(p).startswith(NS) else p}, found {len(vals)}")
            return None
        return vals[0]

    def text(s, p, ctx):
        v = val(s, p, ctx)
        return None if v is None else str(v)

    def number(s, p, ctx):
        v = val(s, p, ctx)
        return None if v is None else v.toPython()

    def leaf(s):
        return sorted(local(t) for t in g.objects(s, RDF.type) if str(t).startswith(NS))

    def basis(s, p, ctx):
        v = val(s, p, ctx)
        return None if v is None else local(v)[len("basis_"):].replace("_", " ")

    cases = {}
    for r in tables["cases.csv"].to_dict("records"):
        n, c, cs = "cases.csv", r["case_id"], FD[f"case_{r['case_id']}"]
        cases[c] = cs
        ctx = f"case {c}"
        eq(n, "case_id", FMEA.Case in set(g.objects(cs, RDF.type)), True, ctx)
        eq(n, "docx_name", text(cs, RDFS.label, ctx), r["docx_name"], ctx)
        eq(n, "xlsx_filename", text(cs, cv.DCTERMS.source, ctx), r["xlsx_filename"], ctx)
        eq(n, "module_name", text(cs, FMEA.moduleName, ctx), r["module_name"], ctx)
        eq(n, "module_name_basis", basis(cs, FMEA.moduleNameBasis, ctx), r["module_name_basis"], ctx)
        eq(n, "joint_type", text(cs, FMEA.jointType, ctx), r["joint_type"], ctx)
        eq(n, "joint_type_basis", basis(cs, FMEA.jointTypeBasis, ctx), r["joint_type_basis"], ctx)
        m, p, pr = val(cs, FMEA.usesMaterial, ctx), val(cs, FMEA.usesProcess, ctx), val(cs, FMEA.producesProduct, ctx)
        eq(n, "material", text(m, RDFS.label, ctx), r["material"], ctx)
        eq(n, "material_basis", basis(cs, FMEA.materialBasis, ctx), r["material_basis"], ctx)
        eq(n, "welding_process", text(p, RDFS.label, ctx), r["welding_process"], ctx)
        eq(n, "process_basis", basis(cs, FMEA.processBasis, ctx), r["process_basis"], ctx)
        eq(n, "process_family", leaf(p), [r["process_family"]], ctx)
        eq(n, "output_product", text(pr, RDFS.label, ctx), r["output_product"], ctx)
        evidence = [str(o) for o in g.objects(cs, FMEA.processEvidence)]
        eq(n, "process_evidence", evidence, [r["process_evidence"]] if r["process_evidence"] else [], ctx)
        notes = [str(o) for o in g.objects(cs, SKOS.note)]
        eq(n, "notes", notes, [r["notes"]] if r["notes"] else [], ctx)

    def canonical_checks(name, rows, source_col, name_col, class_col, prefix):
        for r in rows:
            iri = FD[f"{prefix}_{cv.slug(r[name_col])}"]
            ctx = r[name_col]
            eq(name, name_col, text(iri, SKOS.prefLabel, ctx), r[name_col], ctx)
            eq(name, class_col, leaf(iri), [r[class_col]], ctx)
            labels = {str(o) for o in g.objects(iri, SKOS.altLabel)} | {str(o) for o in g.objects(iri, SKOS.prefLabel)}
            eq(name, source_col, r[source_col] in labels, True, ctx)
            flagged = (iri, FMEA.lowConfidenceMapping, Literal(True)) in g
            eq(name, "low_confidence", "true" if flagged else "false", r["low_confidence"], ctx)

    canonical_checks("failure_modes.csv", tables["failure_modes.csv"].to_dict("records"),
                     "failure_mode_source", "canonical_failure_mode", "failure_category", "failuremode")
    canonical_checks("resources.csv", tables["resources.csv"].to_dict("records"),
                     "cause_element_source", "canonical_resource", "resource_class", "origin")

    n = "fmea_effects.csv"
    linked = {}
    for e in g.subjects(RDF.type, FMEA.FMEAEntry):
        for eff in g.objects(e, FMEA.hasEffect):
            linked.setdefault(eff, set()).add(e)
    for r in tables[n].to_dict("records"):
        iri, ctx = FD[f"effect_{r['effect_id']}"], r["effect_id"]
        sr = val(iri, PROV.wasDerivedFrom, ctx)
        eq(n, "effect_id", FMEA.Effect in set(g.objects(iri, RDF.type)), True, ctx)
        eq(n, "effect_text", text(iri, FMEA.effectText, ctx), r["effect_text"], ctx)
        eq(n, "effect_severity", number(iri, FMEA.effectSeverity, ctx), int(r["effect_severity"]), ctx)
        eq(n, "source_file", text(sr, FMEA.sourceFile, ctx), r["source_file"], ctx)
        eq(n, "source_sheet", text(sr, FMEA.sourceSheet, ctx), r["source_sheet"], ctx)
        eq(n, "effect_row", number(sr, FMEA.sourceRowNumber, ctx), int(r["effect_row"]), ctx)
        eq(n, "failure_mode_row", number(sr, FMEA.failureModeRowNumber, ctx), int(r["failure_mode_row"]), ctx)
        eq(n, "case_id", {str(g.value(x, FMEA.forCase)) for x in linked.get(iri, set())}, {str(cases[r["case_id"]])}, ctx)

    n = "fmea_mapped.csv"
    for r in tables[n].to_dict("records"):
        fid = r["fmea_id"]
        e, ctx = FD[f"entry_{fid}"], fid
        cs = val(e, FMEA.forCase, ctx)
        eq(n, "fmea_id", text(e, cv.DCTERMS.identifier, ctx), fid, ctx)
        eq(n, "case_id", None if cs is None else str(cs), str(cases[r["case_id"]]), ctx)
        for col, prop in (("module_name", FMEA.moduleName), ("joint_type", FMEA.jointType)):
            eq(n, col, text(cs, prop, ctx), r[col], ctx)
        eq(n, "material", text(val(cs, FMEA.usesMaterial, ctx), RDFS.label, ctx), r["material"], ctx)
        eq(n, "welding_process", text(val(cs, FMEA.usesProcess, ctx), RDFS.label, ctx), r["welding_process"], ctx)
        for col, prop in (("module_name_basis", FMEA.moduleNameBasis), ("joint_type_basis", FMEA.jointTypeBasis),
                          ("material_basis", FMEA.materialBasis), ("process_basis", FMEA.processBasis)):
            eq(n, col, basis(cs, prop, ctx), r[col], ctx)
        eq(n, "process_step", text(val(e, FMEA.inProcessStep, ctx), RDFS.label, ctx), r["process_step"], ctx)
        eq(n, "function", text(e, FMEA.processFunction, ctx), r["function"], ctx)
        eq(n, "failure_mode", text(e, FMEA.failureModeText, ctx), r["failure_mode"], ctx)
        for col, prop in (("severity", FMEA.severity), ("occurrence", FMEA.occurrence),
                          ("detection", FMEA.detection), ("rpn_source", FMEA.rpn)):
            eq(n, col, number(e, prop, ctx), int(r[col]), ctx)
        by_row = sorted(((number(val(x, PROV.wasDerivedFrom, ctx), FMEA.sourceRowNumber, ctx) or 0), str(x), x)
                        for x in g.objects(e, FMEA.hasEffect))
        eq(n, "effects", " | ".join(text(x, FMEA.effectText, ctx) or "" for _, _, x in by_row), r["effects"], ctx)
        cause = val(e, FMEA.hasCause, ctx)
        eq(n, "cause", text(cause, FMEA.causeText, ctx), r["cause"], ctx)
        eq(n, "cause_element", text(cause, FMEA.causeElementText, ctx), r["cause_element"], ctx)
        for col, prop in (("prevention_control", FMEA.hasPreventionControl), ("detection_control", FMEA.hasDetectionControl)):
            controls = list(g.objects(e, prop))
            eq(n, col, text(controls[0], FMEA.controlText, ctx) if len(controls) == 1 else ("" if not controls else None), r[col], ctx)
        fm, origin = val(e, FMEA.hasFailureMode, ctx), val(cause, FMEA.attributedTo, ctx)
        eq(n, "canonical_failure_mode", text(fm, SKOS.prefLabel, ctx), r["canonical_failure_mode"], ctx)
        eq(n, "failure_category", leaf(fm), [r["failure_category"]], ctx)
        eq(n, "failure_mode_low_confidence", "true" if (fm, FMEA.lowConfidenceMapping, Literal(True)) in g else "false",
           r["failure_mode_low_confidence"], ctx)
        eq(n, "canonical_resource", text(origin, SKOS.prefLabel, ctx), r["canonical_resource"], ctx)
        eq(n, "resource_class", leaf(origin), [r["resource_class"]], ctx)
        eq(n, "resource_low_confidence", "true" if (origin, FMEA.lowConfidenceMapping, Literal(True)) in g else "false",
           r["resource_low_confidence"], ctx)
        sr = val(e, PROV.wasDerivedFrom, ctx)
        eq(n, "source_file", text(sr, FMEA.sourceFile, ctx), r["source_file"], ctx)
        eq(n, "source_sheet", text(sr, FMEA.sourceSheet, ctx), r["source_sheet"], ctx)
        eq(n, "source_row", number(sr, FMEA.sourceRowNumber, ctx), int(r["source_row"]), ctx)
        eq(n, "failure_mode_row", number(sr, FMEA.failureModeRowNumber, ctx), int(r["failure_mode_row"]), ctx)

    n = "external_links.csv"
    links = tables[n].to_dict("records")
    label_index = {(k, str(lbl)): s for k, cls in (("material", FMEA.Material),)
                   for s in g.subjects(RDF.type, cls) for lbl in g.objects(s, RDFS.label)}
    for fam in FAMILIES:
        for s in g.subjects(RDF.type, FMEA[fam]):
            for lbl in g.objects(s, RDFS.label):
                label_index[("process", str(lbl))] = s
    for r in links:
        s = label_index.get((r["kind"], r["local_label"]))
        ctx = f"{r['kind']} {r['local_label']}"
        eq(n, "kind", s is not None, True, ctx)
        eq(n, "local_label", s is not None, True, ctx)
        prop = cv.LINK_PROPERTIES.get(r["match"])
        eq(n, "match", prop is not None and s is not None and (s, prop, URIRef(cv.WD + r["wikidata_qid"])) in g, True, ctx)
        eq(n, "wikidata_qid", None if s is None or prop is None else [str(o) for o in g.objects(s, prop)], [cv.WD + r["wikidata_qid"]], ctx)
    if not links:  # nothing to compare: the carried columns hold vacuously, and the graph must have no link
        verified[n] |= {c for c, tr, _ in cv.COLUMN_MAP[n] if tr == cv.C}

    carried = {name: {c for c, tr, _ in cols if tr == cv.C} for name, cols in cv.COLUMN_MAP.items()}
    gaps = {name: sorted(carried[name] - verified[name]) for name in carried if carried[name] - verified[name]}
    extra = {name: sorted(verified[name] - carried[name]) for name in carried if verified[name] - carried[name]}
    n_compared = sum(len(v) for v in verified.values())
    record("C1. round trip: every carried column of every row of every CSV equals what the graph holds",
           not problems, "; ".join(problems[:4]) + (f" (+{len(problems) - 4} more)" if len(problems) > 4 else "")
           if problems else f"{n_compared} column comparisons over {sum(len(t) for t in tables.values())} CSV rows")
    record("C2. the columns compared by this check are exactly the columns COLUMN_MAP calls carried",
           not gaps and not extra, f"carried but never compared: {gaps}; compared but not carried: {extra}" if gaps or extra else
           f"{sum(len(v) for v in carried.values())} carried columns, {sum(len(c) for c in cv.COLUMN_MAP.values()) - sum(len(v) for v in carried.values())} not carried")

    # ---- D. shape ----
    entries = list(g.subjects(RDF.type, FMEA.FMEAEntry))
    exactly_one = [FMEA.forCase, FMEA.hasFailureMode, FMEA.hasCause, FMEA.severity, FMEA.occurrence, FMEA.detection,
                   FMEA.rpn, FMEA.inProcessStep, FMEA.processFunction, PROV.wasDerivedFrom, FMEA.failureModeText]
    bad_shape = [local(e) if str(e).startswith(NS) else str(e).rsplit("/", 1)[-1]
                 for e in entries if any(len(list(g.objects(e, p))) != 1 for p in exactly_one)
                 or not any(g.objects(e, FMEA.hasEffect))
                 or not (any(g.objects(e, FMEA.hasPreventionControl)) or any(g.objects(e, FMEA.hasDetectionControl)))]
    n_cause = len(list(g.subjects(RDF.type, FMEA.Cause)))
    n_effect = len(list(g.subjects(RDF.type, FMEA.Effect)))
    counts_ok = (len(entries) == len(tables["fmea_mapped.csv"]) == n_cause and n_effect == len(tables["fmea_effects.csv"]))
    record("D1. counts match the CSVs and every entry has one failure mode, cause, case, ratings and source row, "
           "at least one effect and at least one control", counts_ok and not bad_shape,
           f"{len(entries)} entries, {n_cause} causes, {n_effect} effects" if not bad_shape else f"entries failing: {bad_shape[:5]}")

    declared = ({s for s in onto.subjects(RDF.type, OWL.Class)} | {s for s in onto.subjects(RDF.type, OWL.ObjectProperty)}
                | {s for s in onto.subjects(RDF.type, OWL.DatatypeProperty)})
    used_preds = {p for _, p, _ in g if str(p).startswith(NS)}
    used_types = {o for _, p, o in g if p == RDF.type and str(o).startswith(NS)}
    undeclared = sorted(local(x) for x in (used_preds | used_types) - declared)
    record("D2. every fmea: class and property used in the data is declared in ontology/fmea.ttl", not undeclared,
           f"undeclared: {undeclared}" if undeclared else f"{len(used_preds)} properties and {len(used_types)} classes used")

    # ---- E. links ----
    found = {(name, str(s), str(o)) for name, prop in cv.LINK_PROPERTIES.items() for s, _, o in g.triples((None, prop, None))}
    wanted = {(r["match"], str(label_index.get((r["kind"], r["local_label"]))), cv.WD + r["wikidata_qid"]) for r in links}
    n_exact = sum(1 for r in links if r["match"] == "exactMatch")
    record("E. skos:exactMatch and skos:broadMatch triples are exactly the rows of mappings/external_links.csv",
           found == wanted and len(found) == len(links), f"{n_exact} exactMatch, {len(links) - n_exact} broadMatch")

    # ---- F. reasoning ----
    both = Graph()
    both += onto
    both += g
    closed = Graph()
    closed += both
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(closed)
    errors = [str(o) for o in closed.objects(None, DAML_ERROR)]

    def count(graph, where):
        q = f"PREFIX fmea: <{NS}> SELECT (COUNT(DISTINCT ?e) AS ?n) WHERE {{ ?e a fmea:FMEAEntry . {where} }}"
        return int(next(iter(graph.query(q)))[0])

    mapped = tables["fmea_mapped.csv"]
    cases_df = tables["cases.csv"].set_index("case_id")
    weld = int(mapped.failure_category.str.startswith("Group_").sum())
    expected = {
        "entries with a WeldImperfection failure mode": ("?e fmea:hasFailureMode ?x . ?x a fmea:WeldImperfection", weld),
        "entries with a ProcessOrInspectionFailure": ("?e fmea:hasFailureMode ?x . ?x a fmea:ProcessOrInspectionFailure", len(mapped) - weld),
        "entries with an InspectionOrMonitoringFailure": ("?e fmea:hasFailureMode ?x . ?x a fmea:InspectionOrMonitoringFailure",
                                                           int((mapped.failure_category == "InspectionOrMonitoringFailure").sum())),
        "entries whose cause is attributed to a Resource": ("?e fmea:hasCause ?c . ?c fmea:attributedTo ?x . ?x a fmea:Resource",
                                                              int((mapped.resource_class != "InputProduct").sum())),
        "entries whose cause is attributed to a CauseOrigin": ("?e fmea:hasCause ?c . ?c fmea:attributedTo ?x . ?x a fmea:CauseOrigin", len(mapped)),
        "entries with any control (hasControl)": ("?e fmea:hasControl ?x", len(mapped)),
        "entries of arc welding cases": ("?e fmea:forCase ?k . ?k fmea:usesProcess ?x . ?x a fmea:ArcWelding",
                                          int((mapped.case_id.map(cases_df.process_family) == "ArcWelding").sum())),
        "entries of beam welding cases": ("?e fmea:forCase ?k . ?k fmea:usesProcess ?x . ?x a fmea:BeamWelding",
                                           int((mapped.case_id.map(cases_df.process_family) == "BeamWelding").sum())),
        "entries reached from their case (hasEntry, inverse of forCase)": ("?k fmea:hasEntry ?e", len(mapped)),
    }
    wrong, rows = [], []
    for label, (where, want) in expected.items():
        before, after = count(both, where), count(closed, where)
        rows.append(f"{label}: {before} -> {after}")
        if after != want:
            wrong.append(f"{label}: closure {after} vs csv {want}")
    record("F1. owlrl closure of ontology + data reports no inconsistency", not errors, f"{len(errors)} error nodes; {len(closed) - len(both)} triples inferred")
    record("F2. inference-dependent counts equal the CSVs after the closure", not wrong, "; ".join(wrong) or "all nine match")
    zero_before = all(count(both, w) == 0 for lbl, (w, _) in expected.items()
                      if lbl in ("entries with a WeldImperfection failure mode", "entries with any control (hasControl)",
                                 "entries whose cause is attributed to a CauseOrigin"))
    record("F3. those three counts are 0 on the asserted ontology + data, so these questions need the reasoning", zero_before)
    for line in rows:
        print("      " + line + "   (asserted -> closed)")

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
