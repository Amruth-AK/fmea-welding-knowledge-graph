"""Materialise the OWL-RL inferences of ontology + instance data and save the inferred graph.

Reads ontology/fmea.ttl and data/rdf/fmea_data.ttl, closes the union with
owlrl.DeductiveClosure(OWLRL_Semantics), and writes
  * data/rdf/fmea_inferred.ttl      the saved graph (asserted triples + the inferred triples worth keeping),
  * data/rdf/reasoning_summary.json counts of the run,
  * docs/reasoning.md               the filter rule and the with/without reasoning counts (generated).

owlrl does not raise on an inconsistency: it adds error nodes (predicate daml:error) to the graph. This script
looks for them first; if there is any, it prints them, exits with 1 and writes nothing (an existing
fmea_inferred.ttl stays as it was).

Filter rule: the saved graph keeps every asserted triple plus every inferred triple whose subject is in our
namespaces (fmea: or fd:), except reflexive triples (x owl:sameAs x, x rdfs:subClassOf x, ...), subclass
statements about owl:Thing, and x rdf:type owl:Thing. Dropped are the inferred triples about OWL, RDF and
XSD vocabulary terms themselves and these trivial ones: they say nothing about our data and are most of the
new triples.

Usage: python scripts/reason.py [--out TTL] [--summary JSON] [--doc MD]
"""
import argparse
import json
import sys
import warnings
from collections import Counter
from pathlib import Path

warnings.filterwarnings("ignore")
import owlrl  # noqa: E402
from rdflib import Graph, URIRef  # noqa: E402
from rdflib.namespace import OWL, RDF, RDFS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ONTOLOGY = ROOT / "ontology" / "fmea.ttl"
DATA = ROOT / "data" / "rdf" / "fmea_data.ttl"
OUT = ROOT / "data" / "rdf" / "fmea_inferred.ttl"
SUMMARY = ROOT / "data" / "rdf" / "reasoning_summary.json"
DOC = ROOT / "docs" / "reasoning.md"

OURS = ("http://example.org/fmea#", "http://example.org/fmea/data/")
NS = OURS[0]
DAML_ERROR = URIRef("http://www.daml.org/2002/03/agents/agent-ont#error")
REFLEXIVE_PREDICATES = (OWL.sameAs, RDFS.subClassOf, RDFS.subPropertyOf, OWL.equivalentClass, OWL.equivalentProperty)
FILTER_RULE = ("The saved graph keeps every asserted triple plus every inferred triple whose subject is in our namespaces "
               "(`fmea:` or `fd:`), except reflexive triples (such as `x owl:sameAs x`), subclass statements about `owl:Thing` "
               "and `x rdf:type owl:Thing`; it drops the inferred triples about OWL, RDF and XSD vocabulary terms themselves and "
               "those trivial ones because they say nothing about our data and make up most of the new triples.")

# Questions whose answer needs inference: (label, SPARQL pattern with ?e as the entry)
COUNT_QUERIES = [
    ("entries with a weld imperfection failure mode", "?e fmea:hasFailureMode ?x . ?x a fmea:WeldImperfection"),
    ("entries with a process or inspection failure mode", "?e fmea:hasFailureMode ?x . ?x a fmea:ProcessOrInspectionFailure"),
    ("entries with an inspection or monitoring failure mode", "?e fmea:hasFailureMode ?x . ?x a fmea:InspectionOrMonitoringFailure"),
    ("entries whose cause is attributed to a resource", "?e fmea:hasCause ?c . ?c fmea:attributedTo ?x . ?x a fmea:Resource"),
    ("entries whose cause is attributed to a cause origin", "?e fmea:hasCause ?c . ?c fmea:attributedTo ?x . ?x a fmea:CauseOrigin"),
    ("entries with any control (hasControl)", "?e fmea:hasControl ?x"),
    ("entries reached from their case (hasEntry)", "?k fmea:hasEntry ?e"),
]


def is_ours(node):
    return isinstance(node, URIRef) and str(node).startswith(OURS)


def drop_reason(s, p, o):
    """Why an inferred triple is not kept, or None when it is kept."""
    if p == RDF.type and o == OWL.Thing:
        return "x rdf:type owl:Thing"
    if (p in REFLEXIVE_PREDICATES and s == o) or (p == RDFS.subClassOf and o == OWL.Thing):
        return "reflexive or trivial triple"
    if not is_ours(s):
        return "subject outside our namespaces"
    return None


def load(ontology=None, data=None):
    g = Graph()
    g.parse(ontology or ONTOLOGY, format="turtle")
    g.parse(data or DATA, format="turtle")
    return g


def close(asserted):
    closed = Graph()
    closed += asserted
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(closed)
    return closed


def owlrl_errors(graph):
    return [str(o) for o in graph.objects(None, DAML_ERROR)]


def local(uri):
    return str(uri).rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def count(graph, where):
    q = f"PREFIX fmea: <{NS}> SELECT (COUNT(DISTINCT ?e) AS ?n) WHERE {{ ?e a fmea:FMEAEntry . {where} }}"
    return int(next(iter(graph.query(q)))[0])


def ranked(counter, limit=None):
    """Counts from high to low, ties by name, so that the written files are the same on every run."""
    return dict(sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit])


def compute(ontology=None, data=None):
    """Return (saved graph, asserted graph, closed graph, errors, summary). Nothing is written."""
    asserted = load(ontology, data)
    closed = close(asserted)
    errors = owlrl_errors(closed)
    inferred = set(closed) - set(asserted)
    dropped, kept = Counter(), set()
    for s, p, o in inferred:
        why = drop_reason(s, p, o)
        if why:
            dropped[why] += 1
        else:
            kept.add((s, p, o))
    saved = Graph()
    for prefix, ns in asserted.namespaces():
        saved.bind(prefix, ns)
    for t in set(asserted) | kept:
        saved.add(t)
    by_kind = Counter()
    for s, p, o in kept:
        by_kind["rdf:type" if p == RDF.type else local(p) if p in (URIRef(NS + "hasControl"), URIRef(NS + "hasEntry")) else "schema (domain, range, subclass, ...)"] += 1
    types = Counter(local(o) for s, p, o in kept if p == RDF.type)
    rows = [{"question": label, "asserted": count(asserted, where), "inferred": count(saved, where)} for label, where in COUNT_QUERIES]
    summary = {
        "asserted_triples": len(asserted), "closure_triples": len(closed), "inferred_triples": len(inferred),
        "kept_inferred": len(kept), "dropped": dict(sorted(dropped.items())), "saved_triples": len(saved),
        "kept_by_kind": ranked(by_kind), "kept_types": ranked(types, 12),
        "owlrl_error_nodes": len(errors), "counts_with_and_without_reasoning": rows,
    }
    return saved, asserted, closed, errors, summary


def doc_markdown(s):
    dropped = sum(s["dropped"].values())
    lines = ["# Reasoning", "",
             "Generated by `scripts/reason.py`; do not edit by hand.", "",
             "## What is saved", "",
             f"`data/rdf/fmea_inferred.ttl` is the saved graph used by queries and by the SHACL validation. {FILTER_RULE}", "",
             "| | Triples |", "|---|---|",
             f"| asserted (ontology + instance data) | {s['asserted_triples']} |",
             f"| closure computed by owlrl (OWL-RL) | {s['closure_triples']} |",
             f"| inferred by owlrl | {s['inferred_triples']} |",
             f"| inferred and kept | {s['kept_inferred']} |",
             f"| inferred and dropped | {dropped} ({100 * dropped // max(s['inferred_triples'], 1)} percent) |",
             f"| saved graph | {s['saved_triples']} |", "",
             "Dropped by reason: " + "; ".join(f"{k}: {v}" for k, v in sorted(s["dropped"].items())) + ".", "",
             "Kept inferred triples by kind: " + "; ".join(f"{k}: {v}" for k, v in s["kept_by_kind"].items()) + ".", "",
             f"owlrl error nodes (inconsistencies): {s['owlrl_error_nodes']}.", "",
             "## Without and with reasoning", "",
             "Number of FMEA entries that a question finds on the asserted graph (ontology + instance data) and on the saved inferred graph.", "",
             "| Question | Without reasoning | With reasoning |", "|---|---|---|"]
    lines += [f"| {r['question']} | {r['asserted']} | {r['inferred']} |" for r in s["counts_with_and_without_reasoning"]]
    return "\n".join(lines) + "\n"


def run(ontology=None, data=None, out=None, summary_out=None, doc_out=None):
    saved, _asserted, _closed, errors, summary = compute(ontology, data)
    if errors:
        print(f"ERROR: owlrl found {len(errors)} inconsistencies; nothing was written.", file=sys.stderr)
        for e in errors[:10]:
            print("  " + e, file=sys.stderr)
        return 1
    text = saved.serialize(format="turtle")
    (out or OUT).parent.mkdir(parents=True, exist_ok=True)
    (out or OUT).write_text(text, encoding="utf-8", newline="\n")
    (summary_out or SUMMARY).write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8", newline="\n")
    (doc_out or DOC).parent.mkdir(parents=True, exist_ok=True)
    (doc_out or DOC).write_text(doc_markdown(summary), encoding="utf-8", newline="\n")
    dropped = sum(summary["dropped"].values())
    print(f"asserted {summary['asserted_triples']}, closure {summary['closure_triples']}, inferred {summary['inferred_triples']} "
          f"(kept {summary['kept_inferred']}, dropped {dropped}); saved {summary['saved_triples']} triples to {out or OUT}")
    print("owlrl error nodes: 0")
    for r in summary["counts_with_and_without_reasoning"]:
        print(f"  {r['question']}: {r['asserted']} -> {r['inferred']}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--summary", type=Path, default=SUMMARY)
    ap.add_argument("--doc", type=Path, default=DOC)
    args = ap.parse_args(argv)
    return run(out=args.out, summary_out=args.summary, doc_out=args.doc)


if __name__ == "__main__":
    sys.exit(main())
