"""Checks for scripts/reason.py and data/rdf/fmea_inferred.ttl.

  A. Fresh: the saved graph and reasoning_summary.json (and docs/reasoning.md, if present) equal a fresh run.
  B. owlrl reports no inconsistency (no error nodes) for the real data, in the closure and in the saved graph.
  C. The saved graph contains every asserted triple (ontology + instance data).
  D. The filter rule holds, tested independently of reason.py: every kept inferred triple has a subject in our
     namespaces and is neither x rdf:type owl:Thing nor reflexive, and every such inferred triple of the closure
     is kept.
  E. Entailments that queries and the SHACL shapes rely on are in the saved graph and equal the counts from the CSVs;
     the ones that need reasoning are 0 on the asserted graph.
  F. An inconsistent graph (an individual that is both a weld imperfection and an inspection failure) makes
     reason.py exit with 1 and write nothing; an existing saved file stays as it was.
  G. The saved graph is stable: closing it again and filtering adds nothing to it.

Run: python -I scripts/check_reasoning.py      (exit code 0 only if every check passes)
"""
import contextlib
import io
import json
import sys
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import pandas as pd  # noqa: E402
from rdflib import Graph, URIRef  # noqa: E402
from rdflib.namespace import OWL, RDF, RDFS  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import reason  # noqa: E402

ROOT = reason.ROOT
results = []


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def ours(node):
    return isinstance(node, URIRef) and (str(node).startswith("http://example.org/fmea#") or str(node).startswith("http://example.org/fmea/data/"))


def trivial(s, p, o):
    """Independent restatement of the filter's exclusions."""
    return ((p == RDF.type and o == OWL.Thing) or (s == o and p in (OWL.sameAs, RDFS.subClassOf, RDFS.subPropertyOf, OWL.equivalentClass, OWL.equivalentProperty))
            or (p == RDFS.subClassOf and o == OWL.Thing))


def main():
    saved, asserted, closed, errors, summary = reason.compute()
    on_disk = Graph().parse(reason.OUT, format="turtle") if reason.OUT.is_file() else Graph()
    summary_ok = reason.SUMMARY.is_file() and json.loads(reason.SUMMARY.read_text(encoding="utf-8")) == json.loads(json.dumps(summary))
    doc_ok = not reason.DOC.is_file() or reason.DOC.read_text(encoding="utf-8") == reason.doc_markdown(summary)
    record("A. fmea_inferred.ttl and reasoning_summary.json (and the generated note) equal a fresh run",
           set(on_disk) == set(saved) and summary_ok and doc_ok,
           f"{len(on_disk)} triples" if set(on_disk) == set(saved) and summary_ok and doc_ok else "run scripts/reason.py to refresh them")

    saved_errors = reason.owlrl_errors(on_disk)
    record("B. owlrl reports no inconsistency for the real data", not errors and not saved_errors,
           f"{len(errors)} error nodes in the closure, {len(saved_errors)} in the saved graph")

    missing = set(asserted) - set(on_disk)
    record("C. the saved graph contains every asserted triple", not missing, f"{len(asserted)} asserted triples" if not missing else f"{len(missing)} missing")

    saved_new = set(on_disk) - set(asserted)
    bad_kept = [t for t in saved_new if not ours(t[0]) or trivial(*t)]
    should_keep = {t for t in set(closed) - set(asserted) if ours(t[0]) and not trivial(*t)}
    record("D. the filter rule holds: kept = inferred triples about our terms, without reflexive and owl:Thing triples",
           not bad_kept and saved_new == should_keep,
           f"{len(saved_new)} kept inferred triples; wrongly kept {len(bad_kept)}, wrongly dropped {len(should_keep - saved_new)}")

    mapped = pd.read_csv(ROOT / "data" / "clean" / "fmea_mapped.csv", dtype=str, keep_default_na=False)
    cases = pd.read_csv(ROOT / "mappings" / "cases.csv", dtype=str, keep_default_na=False)
    weld = int(mapped.failure_category.str.startswith("Group_").sum())
    expected = {
        "entries with a weld imperfection failure mode": weld,
        "entries with a process or inspection failure mode": len(mapped) - weld,
        "entries with an inspection or monitoring failure mode": int((mapped.failure_category == "InspectionOrMonitoringFailure").sum()),
        "entries whose cause is attributed to a resource": int((mapped.resource_class != "InputProduct").sum()),
        "entries whose cause is attributed to a cause origin": len(mapped),
        "entries with any control (hasControl)": len(mapped),
        "entries reached from their case (hasEntry)": len(mapped),
    }
    wrong, needs_reasoning_ok = [], True
    for label, where in reason.COUNT_QUERIES:
        after, before = reason.count(on_disk, where), reason.count(asserted, where)
        if after != expected[label]:
            wrong.append(f"{label}: saved {after} vs csv {expected[label]}")
        if label != "entries with an inspection or monitoring failure mode" and before != 0:
            needs_reasoning_ok = False
    record("E. entailments in the saved graph equal the CSV counts; the ones that need reasoning are 0 without it",
           not wrong and needs_reasoning_ok and len(cases) == len(list(on_disk.subjects(RDF.type, reason.URIRef(reason.NS + "Case")))),
           "; ".join(wrong) or f"{len(expected)} counts match")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bad_data = tmp / "bad_data.ttl"
        bad_data.write_text(reason.DATA.read_text(encoding="utf-8") + "\n@prefix fmea: <http://example.org/fmea#> .\n@prefix fd: <http://example.org/fmea/data/> .\n"
                            "fd:clash a fmea:Group_500_ImperfectShape, fmea:InspectionOrMonitoringFailure .\n", encoding="utf-8")
        sentinel = tmp / "fmea_inferred.ttl"
        sentinel.write_text("SENTINEL", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = reason.run(data=bad_data, out=sentinel, summary_out=tmp / "s.json", doc_out=tmp / "d.md")
        record("F. an inconsistent graph makes reason.py exit with 1, report the clash and leave the saved file and the other outputs untouched",
               code == 1 and sentinel.read_text(encoding="utf-8") == "SENTINEL" and not (tmp / "s.json").exists() and not (tmp / "d.md").exists()
               and "clash" in err.getvalue(), f"exit {code}; {len(err.getvalue().splitlines()) - 1} error lines")

    again = reason.close(on_disk)
    grown = [t for t in set(again) - set(on_disk) if ours(t[0]) and not trivial(*t)]
    record("G. the saved graph is stable: closing it again adds no triple that the filter would keep", not grown,
           f"{len(grown)} new kept triples" if grown else "fixed point of closure + filter")

    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
