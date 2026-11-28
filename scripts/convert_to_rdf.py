"""Convert the CSV tables to RDF instance data.

Reads mappings/cases.csv, failure_modes.csv, resources.csv, external_links.csv (optional) and
data/clean/fmea_mapped.csv, fmea_effects.csv; writes data/rdf/fmea_data.ttl (instance data only, the schema is
ontology/fmea.ttl) and docs/column_map.md.

No column is dropped silently:
  * COLUMN_MAP below lists every column of every input CSV as 'carried' or 'not carried' with a reason. The
    converter stops when a CSV has a column that is not in the map, or the map names a column the CSV lacks;
  * values that have no place in the graph stop the run (non-empty duplicate_of, RPN that differs from
    S x O x D, empty ratings, control wordings that would be merged with different text);
  * scripts/check_rdf.py reads the graph back and compares every 'carried' column with the CSVs.

Usage: python scripts/convert_to_rdf.py [--out TTL] [--column-map MD]
"""
import argparse
import hashlib
import re
import sys
from pathlib import Path

import pandas as pd
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, PROV, RDF, RDFS, SKOS, XSD

ROOT = Path(__file__).resolve().parents[1]
PATHS = {
    "cases.csv": ROOT / "mappings" / "cases.csv",
    "failure_modes.csv": ROOT / "mappings" / "failure_modes.csv",
    "resources.csv": ROOT / "mappings" / "resources.csv",
    "external_links.csv": ROOT / "mappings" / "external_links.csv",
    "fmea_mapped.csv": ROOT / "data" / "clean" / "fmea_mapped.csv",
    "fmea_effects.csv": ROOT / "data" / "clean" / "fmea_effects.csv",
}
DEFAULT_OUT = ROOT / "data" / "rdf" / "fmea_data.ttl"
DEFAULT_COLUMN_MAP = ROOT / "docs" / "column_map.md"

FMEA = Namespace("http://example.org/fmea#")
FD = Namespace("http://example.org/fmea/data/")
WD = "http://www.wikidata.org/entity/"
# exactMatch: the same concept. broadMatch: Wikidata only has a broader concept than ours.
LINK_PROPERTIES = {"exactMatch": SKOS.exactMatch, "broadMatch": SKOS.broadMatch}
BASIS_VALUES = {"docx", "inferred", "unverified", "not stated", "annotation"}

C, N = "carried", "not carried"
# Every column of every input CSV: (column, treatment, where it lands in the graph or why it does not).
COLUMN_MAP = {
    "cases.csv": [
        ("parse_order", N, "processing order of the parser; no meaning in the graph"),
        ("case_id", C, "IRI fd:case_<case_id>"),
        ("docx_name", C, "rdfs:label of the case"),
        ("xlsx_filename", C, "dcterms:source of the case"),
        ("module_name", C, "fmea:moduleName"),
        ("module_name_basis", C, "fmea:moduleNameBasis (fmea:basis_*)"),
        ("joint_type", C, "fmea:jointType"),
        ("joint_type_basis", C, "fmea:jointTypeBasis"),
        ("material", C, "fmea:usesMaterial: Material individual fd:material_<slug> with rdfs:label"),
        ("material_basis", C, "fmea:materialBasis"),
        ("welding_process", C, "fmea:usesProcess: process individual fd:process_<slug> with rdfs:label"),
        ("process_basis", C, "fmea:processBasis"),
        ("process_family", C, "rdf:type of the process individual (fmea:ArcWelding, ...)"),
        ("output_product", C, "fmea:producesProduct: Product individual fd:product_<slug> with rdfs:label"),
        ("process_evidence", C, "fmea:processEvidence when not empty"),
        ("notes", C, "skos:note on the case when not empty"),
    ],
    "failure_modes.csv": [
        ("failure_mode_source", C, "skos:altLabel of the canonical failure mode (skipped when equal to its prefLabel); the exact text also stays on each entry as fmea:failureModeText"),
        ("canonical_failure_mode", C, "IRI fd:failuremode_<slug> and skos:prefLabel"),
        ("failure_category", C, "rdf:type of the canonical failure mode (leaf class of fmea:FailureMode)"),
        ("low_confidence", C, "fmea:lowConfidenceMapping true on the canonical failure mode; false is the absence of the triple"),
        ("rationale", N, "reviewer note of the hand-made mapping; stays in the table as audit trail"),
    ],
    "resources.csv": [
        ("cause_element_source", C, "skos:altLabel of the canonical cause origin (skipped when equal to its prefLabel); the exact text also stays on each cause as fmea:causeElementText"),
        ("canonical_resource", C, "IRI fd:origin_<slug> and skos:prefLabel"),
        ("resource_class", C, "rdf:type of the canonical cause origin (HumanActor, Equipment, Tooling or InputProduct)"),
        ("low_confidence", C, "fmea:lowConfidenceMapping true on the canonical cause origin; false is the absence of the triple"),
        ("evidence", N, "reviewer note of the hand-made mapping; stays in the table as audit trail"),
    ],
    "external_links.csv": [
        ("kind", C, "selects the individual: material or process"),
        ("local_label", C, "rdfs:label of the individual that gets the link"),
        ("match", C, "selects the SKOS property: exactMatch (same concept) or broadMatch (Wikidata only has a broader concept)"),
        ("wikidata_qid", C, "object of that property: http://www.wikidata.org/entity/<qid>"),
        ("wikidata_label", N, "audit trail of the coverage check; display text comes from data/external/external_info.json"),
        ("wikidata_description", N, "audit trail of the coverage check; display text comes from data/external/external_info.json"),
        ("evidence", N, "audit trail: how the match was verified"),
        ("checked_on", N, "audit trail: date of the coverage check"),
    ],
    "fmea_mapped.csv": [
        ("fmea_id", C, "IRI fd:entry_<fmea_id> and dcterms:identifier; the cause is fd:cause_<fmea_id>"),
        ("module_name", C, "carried at case level; each row must equal cases.csv"),
        ("joint_type", C, "carried at case level; each row must equal cases.csv"),
        ("material", C, "carried at case level; each row must equal cases.csv"),
        ("welding_process", C, "carried at case level; each row must equal cases.csv"),
        ("process_step", C, "fmea:inProcessStep: ProcessStep individual fd:step_<case>_<slug> with rdfs:label"),
        ("function", C, "fmea:processFunction"),
        ("failure_mode", C, "fmea:failureModeText (original wording)"),
        ("effects", C, "via fmea_effects.csv: fmea:hasEffect links; the effect texts joined with ' | ' must equal this column"),
        ("severity", C, "fmea:severity"),
        ("cause_element", C, "fmea:causeElementText on the cause"),
        ("cause", C, "fmea:causeText on the cause"),
        ("prevention_control", C, "fmea:hasPreventionControl: Control individual fd:control_prevention_<hash> with fmea:controlText, when not empty"),
        ("detection_control", C, "fmea:hasDetectionControl: Control individual fd:control_detection_<hash> with fmea:controlText, when not empty"),
        ("occurrence", C, "fmea:occurrence"),
        ("detection", C, "fmea:detection"),
        ("rpn_source", C, "fmea:rpn"),
        ("source_file", C, "fmea:sourceFile on the SourceRow"),
        ("rpn_check", N, "derived S x O x D; the converter stops if it differs from rpn_source"),
        ("case_id", C, "fmea:forCase"),
        ("source_sheet", C, "fmea:sourceSheet on the SourceRow"),
        ("source_row", C, "fmea:sourceRowNumber on the SourceRow (fd:source_<case>_<row>); prov:wasDerivedFrom"),
        ("failure_mode_row", C, "fmea:failureModeRowNumber on the SourceRow"),
        ("module_name_basis", C, "carried at case level; each row must equal cases.csv"),
        ("joint_type_basis", C, "carried at case level; each row must equal cases.csv"),
        ("material_basis", C, "carried at case level; each row must equal cases.csv"),
        ("process_basis", C, "carried at case level; each row must equal cases.csv"),
        ("duplicate_of", N, "must be empty for every row; the converter stops otherwise because the graph has no place for it"),
        ("canonical_failure_mode", C, "fmea:hasFailureMode to fd:failuremode_<slug>"),
        ("failure_category", C, "rdf:type of that canonical failure mode"),
        ("failure_mode_low_confidence", C, "fmea:lowConfidenceMapping on that canonical failure mode"),
        ("canonical_resource", C, "fmea:attributedTo to fd:origin_<slug>"),
        ("resource_class", C, "rdf:type of that canonical cause origin"),
        ("resource_low_confidence", C, "fmea:lowConfidenceMapping on that canonical cause origin"),
    ],
    "fmea_effects.csv": [
        ("effect_id", C, "IRI fd:effect_<effect_id>"),
        ("case_id", C, "with failure_mode_row: fmea:hasEffect from every entry of that failure-mode block"),
        ("source_file", C, "fmea:sourceFile on the SourceRow of the effect"),
        ("source_sheet", C, "fmea:sourceSheet on the SourceRow of the effect"),
        ("failure_mode_row", C, "fmea:failureModeRowNumber on the SourceRow of the effect; with case_id the block key"),
        ("effect_row", C, "fmea:sourceRowNumber on the SourceRow of the effect; prov:wasDerivedFrom"),
        ("effect_text", C, "fmea:effectText"),
        ("effect_severity", C, "fmea:effectSeverity"),
    ],
}


class ConversionError(Exception):
    pass


def collapse(text):
    return " ".join(str(text).split())


def slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")


def control_key(text):
    """Identical wording (whitespace collapsed, case ignored) shares one control individual."""
    return hashlib.sha1(collapse(text).lower().encode("utf-8")).hexdigest()[:10]


def to_int(value, what):
    if not re.fullmatch(r"-?\d+", value or ""):
        raise ConversionError(f"{what}: '{value}' is not an integer")
    return Literal(int(value), datatype=XSD.integer)


def read_tables(paths=None):
    tables = {}
    for name, path in (paths or PATHS).items():
        expected = [c for c, _, _ in COLUMN_MAP[name]]
        if name == "external_links.csv" and not Path(path).is_file():
            tables[name] = pd.DataFrame(columns=expected)
            continue
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        extra, missing = sorted(set(df.columns) - set(expected)), sorted(set(expected) - set(df.columns))
        if extra or missing:
            raise ConversionError(f"{name}: columns not in COLUMN_MAP: {extra}; columns of the map missing in the file: {missing}. "
                                  f"Decide how each new column is carried and add it to COLUMN_MAP.")
        tables[name] = df
    return tables


def basis_iri(value, what):
    if value not in BASIS_VALUES:
        raise ConversionError(f"{what}: basis '{value}' is not one of {sorted(BASIS_VALUES)}")
    return FMEA["basis_" + value.replace(" ", "_")]


def canonical_individuals(g, table, source_col, name_col, class_col, flag_col, prefix, what):
    """One individual per canonical name, typed with its leaf class; every source wording becomes an altLabel."""
    by_name, slugs = {}, {}
    for name, grp in table.groupby(name_col, sort=False):
        classes = set(grp[class_col])
        if len(classes) != 1:
            raise ConversionError(f"{what} '{name}' has several classes: {sorted(classes)}")
        if slug(name) in slugs:
            raise ConversionError(f"{what} slug clash: '{name}' and '{slugs[slug(name)]}'")
        slugs[slug(name)] = name
        iri = FD[f"{prefix}_{slug(name)}"]
        g.add((iri, RDF.type, FMEA[classes.pop()]))
        g.add((iri, SKOS.prefLabel, Literal(name)))
        for source in grp[source_col]:
            if source != name:  # SKOS integrity: a prefLabel must not also be an altLabel
                g.add((iri, SKOS.altLabel, Literal(source)))
        flags = set(grp[flag_col])
        if "true" in flags:
            if flags != {"true"}:
                raise ConversionError(f"{what} '{name}': low_confidence differs between its source texts")
            g.add((iri, FMEA.lowConfidenceMapping, Literal(True)))
        by_name[name] = iri
    return by_name


def build(paths=None):
    """Return (Graph, stats). Raises ConversionError instead of dropping anything."""
    t = read_tables(paths)
    g = Graph()
    for prefix, ns in (("fmea", FMEA), ("fd", FD), ("rdfs", RDFS), ("skos", SKOS), ("prov", PROV),
                       ("dcterms", DCTERMS), ("xsd", XSD)):
        g.bind(prefix, ns)

    # ---- cases, materials, processes, products ----
    case_rows, process_family, individuals = {}, {}, {"material": {}, "process": {}}
    for r in t["cases.csv"].to_dict("records"):
        cid = r["case_id"]
        case = FD[f"case_{cid}"]
        case_rows[cid] = r
        g.add((case, RDF.type, FMEA.Case))
        g.add((case, RDFS.label, Literal(r["docx_name"])))
        g.add((case, DCTERMS.source, Literal(r["xlsx_filename"])))
        g.add((case, FMEA.moduleName, Literal(r["module_name"])))
        g.add((case, FMEA.moduleNameBasis, basis_iri(r["module_name_basis"], f"case {cid} module_name_basis")))
        g.add((case, FMEA.jointType, Literal(r["joint_type"])))
        g.add((case, FMEA.jointTypeBasis, basis_iri(r["joint_type_basis"], f"case {cid} joint_type_basis")))
        material = FD[f"material_{slug(r['material'])}"]
        g.add((material, RDF.type, FMEA.Material))
        g.add((material, RDFS.label, Literal(r["material"])))
        g.add((case, FMEA.usesMaterial, material))
        g.add((case, FMEA.materialBasis, basis_iri(r["material_basis"], f"case {cid} material_basis")))
        individuals["material"][r["material"]] = material
        process = FD[f"process_{slug(r['welding_process'])}"]
        if process_family.setdefault(r["welding_process"], r["process_family"]) != r["process_family"]:
            raise ConversionError(f"process '{r['welding_process']}' has two families")
        g.add((process, RDF.type, FMEA[r["process_family"]]))
        g.add((process, RDFS.label, Literal(r["welding_process"])))
        g.add((case, FMEA.usesProcess, process))
        g.add((case, FMEA.processBasis, basis_iri(r["process_basis"], f"case {cid} process_basis")))
        individuals["process"][r["welding_process"]] = process
        product = FD[f"product_{slug(r['output_product'])}"]
        g.add((product, RDF.type, FMEA.Product))
        g.add((product, RDFS.label, Literal(r["output_product"])))
        g.add((case, FMEA.producesProduct, product))
        if r["process_evidence"]:
            g.add((case, FMEA.processEvidence, Literal(r["process_evidence"])))
        if r["notes"]:
            g.add((case, SKOS.note, Literal(r["notes"])))

    # ---- canonical failure modes and cause origins ----
    fm_table, res_table = t["failure_modes.csv"], t["resources.csv"]
    canon_fm = canonical_individuals(g, fm_table, "failure_mode_source", "canonical_failure_mode", "failure_category",
                                     "low_confidence", "failuremode", "canonical failure mode")
    canon_origin = canonical_individuals(g, res_table, "cause_element_source", "canonical_resource", "resource_class",
                                         "low_confidence", "origin", "canonical resource")
    fm_category = dict(zip(fm_table.canonical_failure_mode, fm_table.failure_category))
    origin_class = dict(zip(res_table.canonical_resource, res_table.resource_class))

    # ---- source rows (shared by entries and effects) ----
    source_rows = {}

    def source_row(case_id, file, sheet, row, fm_row):
        iri = FD[f"source_{case_id}_{row}"]
        props = (file, sheet, int(row), int(fm_row))
        if source_rows.setdefault(iri, props) != props:
            raise ConversionError(f"{iri}: two different descriptions of the same source row: {source_rows[iri]} vs {props}")
        g.add((iri, RDF.type, FMEA.SourceRow))
        g.add((iri, FMEA.sourceFile, Literal(file)))
        g.add((iri, FMEA.sourceSheet, Literal(sheet)))
        g.add((iri, FMEA.sourceRowNumber, to_int(row, f"{iri} source row")))
        g.add((iri, FMEA.failureModeRowNumber, to_int(fm_row, f"{iri} failure mode row")))
        return iri

    # ---- effects ----
    blocks = {}
    for r in t["fmea_effects.csv"].to_dict("records"):
        iri = FD[f"effect_{r['effect_id']}"]
        g.add((iri, RDF.type, FMEA.Effect))
        g.add((iri, FMEA.effectText, Literal(r["effect_text"])))
        g.add((iri, FMEA.effectSeverity, to_int(r["effect_severity"], f"{r['effect_id']} effect_severity")))
        g.add((iri, PROV.wasDerivedFrom, source_row(r["case_id"], r["source_file"], r["source_sheet"], r["effect_row"], r["failure_mode_row"])))
        blocks.setdefault((r["case_id"], r["failure_mode_row"]), []).append(iri)

    # ---- entries ----
    steps, controls, entry_blocks = {}, {}, set()

    def control(kind, text):
        iri = FD[f"control_{kind}_{control_key(text)}"]
        if controls.setdefault(iri, text) != text:
            raise ConversionError(f"control wordings would be merged: '{controls[iri]}' and '{text}'")
        g.add((iri, RDF.type, FMEA.PreventionControl if kind == "prevention" else FMEA.DetectionControl))
        g.add((iri, FMEA.controlText, Literal(text)))
        return iri

    for r in t["fmea_mapped.csv"].to_dict("records"):
        fid, cid = r["fmea_id"], r["case_id"]
        if r["duplicate_of"] != "":
            raise ConversionError(f"{fid}: duplicate_of is '{r['duplicate_of']}'; the graph has no place for it")
        case = case_rows.get(cid)
        if case is None:
            raise ConversionError(f"{fid}: case_id {cid} is not in cases.csv")
        for col in ("module_name", "joint_type", "material", "welding_process", "module_name_basis",
                    "joint_type_basis", "material_basis", "process_basis"):
            if r[col] != case[col]:
                raise ConversionError(f"{fid}: {col} '{r[col]}' differs from cases.csv '{case[col]}'")
        s, o, d, rpn = (int(to_int(r[k], f"{fid} {k}")) for k in ("severity", "occurrence", "detection", "rpn_source"))
        if s * o * d != rpn or r["rpn_check"] != str(rpn):
            raise ConversionError(f"{fid}: RPN {rpn} (check {r['rpn_check']}) differs from {s} x {o} x {d}")
        if r["failure_mode"] == "" or r["cause"] == "":
            raise ConversionError(f"{fid}: empty failure mode or cause text")
        if r["canonical_failure_mode"] not in canon_fm or fm_category[r["canonical_failure_mode"]] != r["failure_category"]:
            raise ConversionError(f"{fid}: canonical failure mode or category does not match failure_modes.csv")
        if r["canonical_resource"] not in canon_origin or origin_class[r["canonical_resource"]] != r["resource_class"]:
            raise ConversionError(f"{fid}: canonical resource or class does not match resources.csv")

        entry, cause = FD[f"entry_{fid}"], FD[f"cause_{fid}"]
        g.add((entry, RDF.type, FMEA.FMEAEntry))
        g.add((entry, DCTERMS.identifier, Literal(fid)))
        g.add((entry, FMEA.forCase, FD[f"case_{cid}"]))
        step_key = slug(r["process_step"])
        if steps.setdefault((cid, step_key), r["process_step"]) != r["process_step"]:
            raise ConversionError(f"{fid}: process step slug clash in case {cid}")
        step = FD[f"step_{cid}_{step_key}"]
        g.add((step, RDF.type, FMEA.ProcessStep))
        g.add((step, RDFS.label, Literal(r["process_step"])))
        g.add((entry, FMEA.inProcessStep, step))
        g.add((entry, FMEA.processFunction, Literal(r["function"])))
        g.add((entry, FMEA.hasFailureMode, canon_fm[r["canonical_failure_mode"]]))
        g.add((entry, FMEA.failureModeText, Literal(r["failure_mode"])))
        g.add((entry, FMEA.severity, Literal(s, datatype=XSD.integer)))
        g.add((entry, FMEA.occurrence, Literal(o, datatype=XSD.integer)))
        g.add((entry, FMEA.detection, Literal(d, datatype=XSD.integer)))
        g.add((entry, FMEA.rpn, Literal(rpn, datatype=XSD.integer)))
        g.add((entry, FMEA.hasCause, cause))
        g.add((cause, RDF.type, FMEA.Cause))
        g.add((cause, FMEA.causeText, Literal(r["cause"])))
        g.add((cause, FMEA.causeElementText, Literal(r["cause_element"])))
        g.add((cause, FMEA.attributedTo, canon_origin[r["canonical_resource"]]))
        if r["prevention_control"]:
            g.add((entry, FMEA.hasPreventionControl, control("prevention", r["prevention_control"])))
        if r["detection_control"]:
            g.add((entry, FMEA.hasDetectionControl, control("detection", r["detection_control"])))
        block = (cid, r["failure_mode_row"])
        effects = blocks.get(block)
        if not effects:
            raise ConversionError(f"{fid}: no effects found for failure-mode block {block}")
        for e in effects:
            g.add((entry, FMEA.hasEffect, e))
        entry_blocks.add(block)
        g.add((entry, PROV.wasDerivedFrom, source_row(cid, r["source_file"], r["source_sheet"], r["source_row"], r["failure_mode_row"])))

    orphans = sorted(set(blocks) - entry_blocks)
    if orphans:
        raise ConversionError(f"effects of failure-mode blocks without entries: {orphans}")

    # ---- Wikidata links from the coverage check ----
    linked = set()
    for r in t["external_links.csv"].to_dict("records"):
        kind, label = r["kind"], r["local_label"]
        if kind not in individuals or label not in individuals[kind]:
            raise ConversionError(f"external_links.csv: no {kind} individual labelled '{label}'")
        if not re.fullmatch(r"Q[1-9][0-9]*", r["wikidata_qid"]):
            raise ConversionError(f"external_links.csv: '{r['wikidata_qid']}' is not a Q-id")
        prop = LINK_PROPERTIES.get(r["match"])
        if prop is None:
            raise ConversionError(f"external_links.csv: match '{r['match']}' is not one of {sorted(LINK_PROPERTIES)}")
        if (kind, label, r["match"]) in linked:
            raise ConversionError(f"external_links.csv: two {r['match']} links for {kind} '{label}'")
        linked.add((kind, label, r["match"]))
        g.add((individuals[kind][label], prop, URIRef(WD + r["wikidata_qid"])))

    stats = {"cases": len(case_rows), "entries": len(t["fmea_mapped.csv"]), "effects": len(t["fmea_effects.csv"]),
             "canonical failure modes": len(canon_fm), "canonical cause origins": len(canon_origin),
             "control individuals": len(controls), "source rows": len(source_rows),
             "process steps": len(steps), "Wikidata links": len(linked), "triples": len(g)}
    return g, stats


def column_map_markdown():
    lines = ["# Column map: CSV tables to RDF", "",
             "Generated by `scripts/convert_to_rdf.py`; do not edit by hand. Every column of every input CSV is listed. "
             "The converter stops when a CSV has a column that is not in this map, and `scripts/check_rdf.py` compares "
             "every carried column with the graph.", ""]
    for name, cols in COLUMN_MAP.items():
        lines += [f"## {name}", "", "| Column | Treatment | Where it lands, or why not |", "|---|---|---|"]
        lines += [f"| `{c}` | {tr} | {note} |" for c, tr, note in cols]
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="instance data Turtle file")
    ap.add_argument("--column-map", type=Path, default=DEFAULT_COLUMN_MAP, help="generated column map (Markdown)")
    args = ap.parse_args(argv)
    try:
        g, stats = build()
    except ConversionError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    g.serialize(destination=args.out, format="turtle")
    args.column_map.parent.mkdir(parents=True, exist_ok=True)
    args.column_map.write_text(column_map_markdown(), encoding="utf-8", newline="\n")
    print(f"Wrote {args.out} and {args.column_map}")
    print(", ".join(f"{k}: {v}" for k, v in stats.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
