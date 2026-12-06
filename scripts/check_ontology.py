"""Checks for ontology/fmea.ttl.

  A. The file parses as Turtle and declares exactly one owl:Ontology, with the CC BY 4.0 license and two
     dcterms:creator values.
  B. Terms: the declared classes, object properties and datatype properties are exactly the expected set,
     every term has an English label and comment, every property has a domain and range, naming conventions
     hold, and no fmea: IRI is used without being declared.
  C. Axioms: the subclass edges, the two disjointWith pairs, the two subPropertyOf edges, the inverseOf pair
     and the five annotation-basis individuals are exactly as designed; the six ISO group classes carry the
     group names and numbers of ISO 6520-1, clause 3; the two reused classes prov:Entity and skos:Concept
     (the only external superclasses) are declared as classes with a label and a comment.
  D. Agreement with the data: every failure_category, resource_class, process_family and annotation basis
     used in mappings/*.csv is defined in the ontology at the right place of the hierarchy.
  E. Reasoning on the real vocabulary: one individual per canonical failure mode, canonical resource and
     welding process (typed with the class the tables give) is closed with owlrl (OWL-RL) and the expected
     parent classes appear, and unwanted ones do not.
  F. Reasoning on the property axioms (domain, range, subPropertyOf, inverseOf) with a small example entry.
  G. owlrl reports disjointWith violations (as error nodes in the graph, it does not raise): a violating
     graph yields errors, the real vocabulary yields none.

Run: python -I scripts/check_ontology.py      (exit code 0 only if every check passes)
"""
import re
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import owlrl  # noqa: E402
import pandas as pd  # noqa: E402
from rdflib import Graph, Literal, Namespace, URIRef  # noqa: E402
from rdflib.namespace import DCTERMS, OWL, PROV, RDF, RDFS, SKOS, XSD  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ONTOLOGY = ROOT / "ontology" / "fmea.ttl"
DEFAULT_CASES = ROOT / "mappings" / "cases.csv"
DEFAULT_FM = ROOT / "mappings" / "failure_modes.csv"
DEFAULT_RES = ROOT / "mappings" / "resources.csv"

NS = "http://example.org/fmea#"
FMEA = Namespace(NS)
FD = Namespace("http://example.org/fmea/data/")
DAML_ERROR = URIRef("http://www.daml.org/2002/03/agents/agent-ont#error")

# The six groups of ISO 6520-1, clause 3, with the names as printed there (checked against the published text of the 1998 edition).
ISO_GROUP_NAMES = {
    "Group_100_Cracks": "cracks",
    "Group_200_Cavities": "cavities",
    "Group_300_SolidInclusions": "solid inclusions",
    "Group_400_LackOfFusion": "lack of fusion and penetration",
    "Group_500_ImperfectShape": "imperfect shape and dimension",
    "Group_600_Miscellaneous": "miscellaneous imperfections",
}
ISO_GROUPS = list(ISO_GROUP_NAMES)
# child -> parent, direct rdfs:subClassOf edges between fmea classes (the expected hierarchy)
EXPECTED_EDGES = {
    ("FailureMode", "CanonicalTerm"), ("CauseOrigin", "CanonicalTerm"),
    ("WeldImperfection", "FailureMode"), ("ProcessOrInspectionFailure", "FailureMode"),
    *[(g, "WeldImperfection") for g in ISO_GROUPS],
    ("InspectionOrMonitoringFailure", "ProcessOrInspectionFailure"),
    ("ProcessSetupOrEquipmentFailure", "ProcessOrInspectionFailure"),
    ("PreventionControl", "Control"), ("DetectionControl", "Control"),
    ("Resource", "CauseOrigin"), ("InputProduct", "CauseOrigin"),
    ("HumanActor", "Resource"), ("Equipment", "Resource"), ("Tooling", "Resource"),
    ("ArcWelding", "WeldingProcess"), ("ResistanceWelding", "WeldingProcess"),
    ("FrictionWelding", "WeldingProcess"), ("BeamWelding", "WeldingProcess"),
}
EXPECTED_EXTERNAL_EDGES = {("FMEAEntry", PROV.Entity), ("SourceRow", PROV.Entity), ("Effect", PROV.Entity),
                           ("AnnotationBasis", SKOS.Concept)}
LICENSE = URIRef("https://creativecommons.org/licenses/by/4.0/")
EXPECTED_CLASSES = {c for edge in EXPECTED_EDGES for c in edge} | {
    "FMEAEntry", "Case", "Cause", "Effect", "ProcessStep", "SourceRow", "Control", "Material", "Product",
    "WeldingProcess", "AnnotationBasis"}
EXPECTED_OBJECT_PROPERTIES = {
    "forCase", "hasEntry", "inProcessStep", "hasFailureMode", "hasCause", "hasEffect", "hasControl",
    "hasPreventionControl", "hasDetectionControl", "attributedTo", "usesMaterial", "usesProcess",
    "producesProduct", "moduleNameBasis", "jointTypeBasis", "materialBasis", "processBasis"}
EXPECTED_DATATYPE_PROPERTIES = {
    "severity", "occurrence", "detection", "rpn", "failureModeText", "processFunction", "causeText",
    "causeElementText", "effectText", "effectSeverity", "controlText", "moduleName", "jointType",
    "processEvidence", "lowConfidenceMapping", "sourceFile", "sourceSheet", "sourceRowNumber", "failureModeRowNumber"}
EXPECTED_DISJOINT = {frozenset({"WeldImperfection", "ProcessOrInspectionFailure"}), frozenset({"Resource", "InputProduct"})}
EXPECTED_SUBPROPERTY = {("hasPreventionControl", "hasControl"), ("hasDetectionControl", "hasControl")}
EXPECTED_BASIS = {"basis_docx", "basis_inferred", "basis_unverified", "basis_not_stated", "basis_annotation"}
DATATYPES = {XSD.string, XSD.integer, XSD.boolean}

results = []


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def local(uri):
    return str(uri)[len(NS):]


def is_fmea(node):
    return isinstance(node, URIRef) and str(node).startswith(NS)


def closure(graph):
    """Return a copy of `graph` closed under OWL-RL (the same call the reasoning step will use)."""
    g = Graph()
    g += graph
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(g)
    return g


def owlrl_errors(graph):
    return [str(o) for o in graph.objects(None, DAML_ERROR)]


def slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")


def main():
    # ---- A. parse ----
    g = Graph()
    try:
        g.parse(DEFAULT_ONTOLOGY, format="turtle")
        parsed = True
    except Exception as e:  # rdflib raises several exception types for bad Turtle
        record("A. fmea.ttl parses as Turtle", False, str(e)[:200])
        return 1
    onts = list(g.subjects(RDF.type, OWL.Ontology))
    creators = sorted(str(o).strip() for o in g.objects(onts[0], DCTERMS.creator)) if len(onts) == 1 else []
    record("A. fmea.ttl parses as Turtle, declares exactly one owl:Ontology with the CC BY 4.0 license and two creators",
           parsed and len(onts) == 1 and (onts[0], DCTERMS.license, LICENSE) in g and len(creators) == 2 and all(creators),
           f"{len(g)} triples; creators: {creators}")

    # ---- B. terms ----
    classes = {local(s) for s in g.subjects(RDF.type, OWL.Class) if is_fmea(s)}
    oprops = {local(s) for s in g.subjects(RDF.type, OWL.ObjectProperty) if is_fmea(s)}
    dprops = {local(s) for s in g.subjects(RDF.type, OWL.DatatypeProperty) if is_fmea(s)}
    individuals = {local(s) for s in g.subjects(RDF.type, None) if is_fmea(s)} - classes - oprops - dprops
    diff = [f"classes +{sorted(classes - EXPECTED_CLASSES)} -{sorted(EXPECTED_CLASSES - classes)}",
            f"object properties +{sorted(oprops - EXPECTED_OBJECT_PROPERTIES)} -{sorted(EXPECTED_OBJECT_PROPERTIES - oprops)}",
            f"datatype properties +{sorted(dprops - EXPECTED_DATATYPE_PROPERTIES)} -{sorted(EXPECTED_DATATYPE_PROPERTIES - dprops)}"]
    same = classes == EXPECTED_CLASSES and oprops == EXPECTED_OBJECT_PROPERTIES and dprops == EXPECTED_DATATYPE_PROPERTIES
    record("B1. declared classes and properties are exactly the expected set",
           same,
           f"{len(classes)} classes, {len(oprops)} object and {len(dprops)} datatype properties" if same else "; ".join(diff))

    def english(subject, predicate):
        return any(isinstance(o, Literal) and o.language == "en" and str(o).strip() for o in g.objects(subject, predicate))

    terms = [FMEA[t] for t in sorted(classes | oprops | dprops)]
    missing_doc = [local(t) for t in terms if not (english(t, RDFS.label) and english(t, RDFS.comment))]
    record("B2. every class and property has an English label and comment", not missing_doc, ", ".join(missing_doc[:6]))
    bad_dr = [local(p) for p in map(lambda n: FMEA[n], sorted(oprops | dprops))
              if not (any(g.objects(p, RDFS.domain)) and any(g.objects(p, RDFS.range)))]
    bad_range = [n for n in oprops if not all(is_fmea(r) and local(r) in classes for r in g.objects(FMEA[n], RDFS.range))]
    bad_range += [n for n in dprops if not all(r in DATATYPES for r in g.objects(FMEA[n], RDFS.range))]
    record("B3. every property has a domain and a range (a class for object, xsd string/integer/boolean for datatype)",
           not bad_dr and not bad_range, ", ".join(bad_dr + bad_range))
    names_ok = (all(re.fullmatch(r"[A-Z][A-Za-z0-9]*(_[A-Za-z0-9]+)*", c) for c in classes)
                and all(re.fullmatch(r"[a-z][A-Za-z0-9]*", p) for p in oprops | dprops)
                and all(re.fullmatch(r"basis_[a-z_]+", i) for i in individuals))
    used = {local(x) for t in g for x in t if is_fmea(x)}
    undeclared = sorted(used - classes - oprops - dprops - individuals)
    record("B4. naming conventions hold and no fmea: IRI is used without a declaration", names_ok and not undeclared,
           f"undeclared: {undeclared}" if undeclared else "")

    # ---- C. axioms ----
    edges = {(local(s), local(o)) for s, o in g.subject_objects(RDFS.subClassOf) if is_fmea(s) and is_fmea(o)}
    ext = {(local(s), o) for s, o in g.subject_objects(RDFS.subClassOf) if is_fmea(s) and not is_fmea(o)}
    record("C1. direct subclass edges between fmea classes are exactly the design", edges == EXPECTED_EDGES and ext == EXPECTED_EXTERNAL_EDGES,
           f"{len(edges)} edges; extra {sorted(edges - EXPECTED_EDGES)}, missing {sorted(EXPECTED_EDGES - edges)}")
    disjoint = {frozenset({local(s), local(o)}) for s, o in g.subject_objects(OWL.disjointWith)}
    subprops = {(local(s), local(o)) for s, o in g.subject_objects(RDFS.subPropertyOf) if is_fmea(s) and is_fmea(o)}
    inverse = {frozenset({local(s), local(o)}) for s, o in g.subject_objects(OWL.inverseOf)}
    basis = {local(s) for s in g.subjects(RDF.type, FMEA.AnnotationBasis)}
    record("C2. disjointWith pairs, subPropertyOf edges, inverseOf pair and basis individuals are exactly the design",
           disjoint == EXPECTED_DISJOINT and subprops == EXPECTED_SUBPROPERTY and inverse == {frozenset({"forCase", "hasEntry"})}
           and basis == EXPECTED_BASIS,
           f"disjoint {sorted(map(sorted, disjoint))}, subproperty {sorted(subprops)}, basis {sorted(basis)}")
    wrong = []
    for number, (gname, standard_name) in enumerate(ISO_GROUP_NAMES.items(), 1):
        label = " ".join(str(o).lower() for o in g.objects(FMEA[gname], RDFS.label))
        comment = " ".join(str(o).lower() for o in g.objects(FMEA[gname], RDFS.comment))
        reference = f"clause 3, group {number}: {standard_name}"
        if not (label.endswith(standard_name) and reference in comment and "iso 6520-1" in comment and "to be verified" not in comment):
            wrong.append(gname)
    record("C3. the six ISO group classes carry the group names of ISO 6520-1, clause 3", not wrong, ", ".join(wrong))
    reused = [str(c).rsplit("/", 1)[-1] for c in (PROV.Entity, SKOS.Concept)
              if not (g.value(c, RDF.type) == OWL.Class and english(c, RDFS.label) and english(c, RDFS.comment))]
    superclasses = {o for s, o in g.subject_objects(RDFS.subClassOf) if is_fmea(s) and not is_fmea(o)}
    record("C4. the reused classes (prov:Entity, skos:Concept) are declared as owl:Class with a label and a comment",
           not reused and superclasses == {PROV.Entity, SKOS.Concept}, f"incomplete: {reused}; used as superclass: {sorted(map(str, superclasses))}" if reused or superclasses != {PROV.Entity, SKOS.Concept} else "")

    # ---- D. agreement with the CSV tables ----
    fm = pd.read_csv(DEFAULT_FM, dtype=str, keep_default_na=False)
    rs = pd.read_csv(DEFAULT_RES, dtype=str, keep_default_na=False)
    cs = pd.read_csv(DEFAULT_CASES, dtype=str, keep_default_na=False)

    def leaf_below(parent, names):
        below = {local(c) for c in g.transitive_subjects(RDFS.subClassOf, FMEA[parent]) if is_fmea(c)} - {parent}
        return all(n in below and not any(g.subjects(RDFS.subClassOf, FMEA[n])) for n in names)

    cat_ok = leaf_below("FailureMode", set(fm.failure_category))
    cls_ok = leaf_below("CauseOrigin", set(rs.resource_class))
    fam_ok = all(FMEA[f] in set(g.transitive_subjects(RDFS.subClassOf, FMEA.WeldingProcess)) and f != "WeldingProcess"
                 for f in set(cs.process_family))
    bases = set(cs.module_name_basis) | set(cs.joint_type_basis) | set(cs.material_basis) | set(cs.process_basis)
    basis_ok = all("basis_" + b.replace(" ", "_") in basis for b in bases)
    record("D. categories, resource classes, process families and bases used in mappings/*.csv exist in the ontology",
           cat_ok and cls_ok and fam_ok and basis_ok,
           f"categories {sorted(set(fm.failure_category))}; classes {sorted(set(rs.resource_class))}; families {sorted(set(cs.process_family))}")

    # ---- E. reasoning on the real vocabulary ----
    data = Graph()
    data += g
    for name, cat in fm[["canonical_failure_mode", "failure_category"]].drop_duplicates().itertuples(index=False):
        data.add((FD["fm/" + slug(name)], RDF.type, FMEA[cat]))
    for name, cls in rs[["canonical_resource", "resource_class"]].drop_duplicates().itertuples(index=False):
        data.add((FD["res/" + slug(name)], RDF.type, FMEA[cls]))
    for proc, fam in cs[["welding_process", "process_family"]].drop_duplicates().itertuples(index=False):
        data.add((FD["process/" + slug(proc)], RDF.type, FMEA[fam]))
    closed = closure(data)

    def types(iri):
        return {t for t in closed.objects(iri, RDF.type)}

    bad = []
    for name, cat in fm[["canonical_failure_mode", "failure_category"]].drop_duplicates().itertuples(index=False):
        t, weld = types(FD["fm/" + slug(name)]), cat.startswith("Group_")
        want = {FMEA.FailureMode, FMEA.CanonicalTerm, FMEA.WeldImperfection if weld else FMEA.ProcessOrInspectionFailure}
        unwanted = FMEA.ProcessOrInspectionFailure if weld else FMEA.WeldImperfection
        if not want <= t or unwanted in t:
            bad.append(name)
    for name, cls in rs[["canonical_resource", "resource_class"]].drop_duplicates().itertuples(index=False):
        t = types(FD["res/" + slug(name)])
        if not {FMEA.CauseOrigin, FMEA.CanonicalTerm} <= t or (FMEA.Resource in t) != (cls != "InputProduct"):
            bad.append(name)
    for proc, fam in cs[["welding_process", "process_family"]].drop_duplicates().itertuples(index=False):
        t = types(FD["process/" + slug(proc)])
        others = {FMEA[f] for f in ("ArcWelding", "ResistanceWelding", "FrictionWelding", "BeamWelding")} - {FMEA[fam]}
        if FMEA.WeldingProcess not in t or t & others:
            bad.append(proc)
    n_fm, n_rs, n_pr = fm.canonical_failure_mode.nunique(), rs.canonical_resource.nunique(), cs.welding_process.nunique()
    record("E. OWL-RL closure gives the expected parent classes for every canonical failure mode, resource and process, and no unwanted ones",
           not bad, f"{n_fm} failure modes, {n_rs} resources, {n_pr} processes; wrong: {bad[:5]}" if bad else f"{n_fm} failure modes, {n_rs} resources, {n_pr} processes")

    # ---- F. reasoning on the property axioms ----
    ex = Graph()
    ex += g
    e1, case1, k1, k2, r1, c2, fmx, p2 = (FD[n] for n in ("entry1", "case1", "ctl1", "ctl2", "origin1", "cause2", "fm_untyped", "process2"))
    ex.add((e1, FMEA.forCase, case1))
    ex.add((e1, FMEA.hasPreventionControl, k1))
    ex.add((e1, FMEA.hasDetectionControl, k2))
    ex.add((c2, FMEA.attributedTo, r1))          # c2 and r1 appear only here: typed by domain and range alone
    ex.add((e1, FMEA.hasFailureMode, fmx))
    ex.add((case1, FMEA.usesProcess, p2))
    closed_f = closure(ex)
    has = lambda s, p, o: (s, p, o) in closed_f  # noqa: E731
    expect = {
        "forCase gives inverse hasEntry": has(case1, FMEA.hasEntry, e1),
        "subPropertyOf gives hasControl (both)": has(e1, FMEA.hasControl, k1) and has(e1, FMEA.hasControl, k2),
        "range + subClassOf: ctl1 is a PreventionControl and a Control": has(k1, RDF.type, FMEA.PreventionControl) and has(k1, RDF.type, FMEA.Control),
        "domain: cause2 is a Cause": has(c2, RDF.type, FMEA.Cause),
        "range: origin1 is a CauseOrigin": has(r1, RDF.type, FMEA.CauseOrigin),
        "domain/range of forCase: entry1 is an FMEAEntry and prov:Entity, case1 a Case": has(e1, RDF.type, FMEA.FMEAEntry) and has(e1, RDF.type, PROV.Entity) and has(case1, RDF.type, FMEA.Case),
        "range of hasFailureMode / usesProcess types the objects": has(fmx, RDF.type, FMEA.FailureMode) and has(p2, RDF.type, FMEA.WeldingProcess),
    }
    not_expected = {
        "ctl1 is NOT a DetectionControl": has(k1, RDF.type, FMEA.DetectionControl),
        "origin1 is NOT a Resource (the range only gives CauseOrigin)": has(r1, RDF.type, FMEA.Resource),
        "untyped failure mode is NOT a WeldImperfection": has(fmx, RDF.type, FMEA.WeldImperfection),
    }
    wrong = [k for k, v in expect.items() if not v] + [k for k, v in not_expected.items() if v]
    record("F. domain, range, subPropertyOf, inverseOf and subClassOf entail what they should and nothing more",
           not wrong and not owlrl_errors(closed_f), "; ".join(wrong) or f"{len(expect)} entailments present, {len(not_expected)} non-entailments absent")

    # ---- G. disjointness is detected, not raised ----
    clash = Graph()
    clash += g
    clash.add((FD.clash1, RDF.type, FMEA.Group_500_ImperfectShape))
    clash.add((FD.clash1, RDF.type, FMEA.InspectionOrMonitoringFailure))
    clash.add((FD.clash2, RDF.type, FMEA.Equipment))
    clash.add((FD.clash2, RDF.type, FMEA.InputProduct))
    errs = owlrl_errors(closure(clash))
    detected = any("clash1" in e for e in errs) and any("clash2" in e for e in errs)
    clean_errs = owlrl_errors(closed) + owlrl_errors(closed_f)
    record("G. owlrl reports both disjointWith violations as error nodes and none on the real vocabulary",
           detected and not clean_errs, f"{len(errs)} errors on the violating graph, {len(clean_errs)} on the real vocabulary")

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
