"""Run the competency questions of queries/*.rq without and with reasoning and save the results.

Each .rq file starts with comment lines (# CQn: question, # Type:, # Needs:, # Expected:) followed by a SPARQL query.
Every query runs on
  * the asserted graph (ontology + instance data, no reasoning), and
  * the saved inferred graph data/rdf/fmea_inferred.ttl (OWL-RL closure, see scripts/reason.py).
A query whose Needs line mentions the snapshot also sees the saved public-KG snapshot data/external/external_info.json
(Wikidata labels and descriptions, DBpedia sameAs links and categories), loaded as a second graph, so that the
result is reproducible offline.

Writes
  * data/rdf/competency_results.json  every result, with and without reasoning,
  * docs/competency_results.md        summary table and the results (generated).

Usage: python scripts/run_queries.py [--json JSON] [--doc MD]
"""
import argparse
import json
import re
import sys
import warnings
from decimal import Decimal
from pathlib import Path

warnings.filterwarnings("ignore")
from rdflib import Graph, Literal, Namespace, URIRef  # noqa: E402
from rdflib.namespace import DCTERMS, OWL, RDFS  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import reason  # noqa: E402

ROOT = reason.ROOT
QUERIES = ROOT / "queries"
EXTERNAL = ROOT / "data" / "external" / "external_info.json"
JSON_OUT = ROOT / "data" / "rdf" / "competency_results.json"
DOC = ROOT / "docs" / "competency_results.md"
SCHEMA = Namespace("http://schema.org/")
WIKIDATA_ENTITY = "http://www.wikidata.org/entity/"
DBPEDIA_CATEGORY = "http://dbpedia.org/resource/Category:"
DOC_ROWS = 12
CELL_WIDTH = 90


def snapshot_graph(path=None):
    """The saved public-KG snapshot as RDF: Wikidata label and description per Q-id, DBpedia resource owl:sameAs the
    Wikidata entity, with its categories (dct:subject)."""
    data = json.loads((path or EXTERNAL).read_text(encoding="utf-8"))
    g = Graph()
    for item in data["items"]:
        for link in item.get("links", []):
            wd = URIRef(link["uri"])
            g.add((wd, RDFS.label, Literal(link["label"], lang="en")))
            if link.get("description"):
                g.add((wd, SCHEMA.description, Literal(link["description"], lang="en")))
        db = item.get("dbpedia")
        if db:
            resource = URIRef(db["resource"])
            g.add((resource, OWL.sameAs, URIRef(WIKIDATA_ENTITY + db["from_qid"])))
            for category in db.get("categories", []):
                g.add((resource, DCTERMS.subject, URIRef(DBPEDIA_CATEGORY + category)))
    return g, data["snapshot_checked_at"][:10]


def parse_query(path):
    """Header fields and SPARQL text of one .rq file."""
    text = path.read_text(encoding="utf-8")
    header, key = {}, None
    for line in text.splitlines():
        if not line.startswith("#"):
            break
        m = re.match(r"#\s*(CQ\d+|Type|Needs|Parameter|Expected):\s*(.*)", line)
        if m:
            key = "question" if m.group(1).startswith("CQ") else m.group(1).lower()
            if key == "question":
                header["id"] = m.group(1)
            header[key] = (header.get(key, "") + " " + m.group(2)).strip()
        elif key:  # continuation line of the previous field
            header[key] = (header[key] + " " + line.lstrip("# ").strip()).strip()
    header["file"] = path.name
    header["sparql"] = text
    return header


def cell(value):
    """A result value as a plain JSON-friendly value."""
    if value is None:
        return None
    if isinstance(value, URIRef):
        return str(value).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
    py = value.toPython() if isinstance(value, Literal) else value
    if isinstance(py, (Decimal, float)) and py == int(py):
        return int(py)
    if isinstance(py, (int, str)):
        return py
    return str(py)


def run_query(graph, sparql):
    result = graph.query(sparql)
    variables = [str(v) for v in result.vars]
    rows = [[cell(row[v]) for v in result.vars] for row in result]
    return {"variables": variables, "rows": rows}


def compute(queries_dir=None, ontology=None, data=None, inferred=None, external=None):
    """Return (list of per-question dicts, snapshot date). Nothing is written."""
    asserted = reason.load(ontology, data)
    saved = Graph().parse(inferred or reason.OUT, format="turtle")
    snapshot, snapshot_date = snapshot_graph(external)
    out = []
    for path in sorted((queries_dir or QUERIES).glob("cq*.rq")):
        q = parse_query(path)
        needs_snapshot = "snapshot" in q.get("needs", "").lower()
        graphs = {"without_reasoning": asserted, "with_reasoning": saved}
        results = {}
        for name, graph in graphs.items():
            if needs_snapshot:
                combined = Graph()
                combined += graph
                combined += snapshot
                graph = combined
            results[name] = run_query(graph, q["sparql"])
        out.append({"id": q["id"], "file": q["file"], "question": q["question"], "type": q.get("type", ""),
                    "needs": q.get("needs", ""), "expected": q.get("expected", ""), "uses_snapshot": needs_snapshot,
                    **results})
    return out, snapshot_date


def md_cell(value):
    text = "" if value is None else str(value)
    text = text.replace("|", "/").replace("\n", " ")
    return text if len(text) <= CELL_WIDTH else text[:CELL_WIDTH - 1] + "…"


def md_table(result, limit=DOC_ROWS):
    if not result["rows"]:
        return ["_no rows_", ""]
    lines = ["| " + " | ".join(result["variables"]) + " |", "|" + "---|" * len(result["variables"])]
    lines += ["| " + " | ".join(md_cell(v) for v in row) + " |" for row in result["rows"][:limit]]
    if len(result["rows"]) > limit:
        lines.append(f"| … {len(result['rows']) - limit} more rows | " + " | ".join("" for _ in result["variables"][1:]) + " |")
    return lines + [""]


def doc_markdown(results, snapshot_date):
    lines = ["# Competency question results", "",
             "Generated by `scripts/run_queries.py`; do not edit by hand.", "",
             "Each query in `queries/` runs on the asserted graph (ontology + instance data, no reasoning) and on the saved "
             "inferred graph (`data/rdf/fmea_inferred.ttl`, OWL-RL closure). Every result is checked against an independent "
             "computation from `data/clean/fmea_mapped.csv` by `scripts/check_queries.py`. "
             f"CQ14 reads the saved Wikidata and DBpedia snapshot of {snapshot_date} (`data/external/external_info.json`), "
             "so it does not depend on the public endpoints being reachable.", "",
             "## Summary", "",
             "| CQ | Question | Type | Rows without reasoning | Rows with reasoning |", "|---|---|---|---|---|"]
    for r in results:
        a, b = len(r["without_reasoning"]["rows"]), len(r["with_reasoning"]["rows"])
        lines.append(f"| {r['id']} | {r['question']} | {r['type']} | {a} | {b}{' (differs)' if r['without_reasoning'] != r['with_reasoning'] else ''} |")
    lines.append("")
    for r in results:
        lines += [f"## {r['id']}: {r['question']}", "", f"Query: `queries/{r['file']}`. Type: {r['type']}. Needs: {r['needs']}", ""]
        same = r["without_reasoning"] == r["with_reasoning"]
        lines += ["**Result with reasoning**" if not same else "**Result (identical without and with reasoning)**", ""]
        lines += md_table(r["with_reasoning"])
        if not same:
            lines += ["**Result without reasoning**", ""] + md_table(r["without_reasoning"])
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", type=Path, default=JSON_OUT)
    ap.add_argument("--doc", type=Path, default=DOC)
    args = ap.parse_args(argv)
    results, snapshot_date = compute()
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps({"snapshot_date": snapshot_date, "questions": results}, indent=1, ensure_ascii=False) + "\n",
                         encoding="utf-8", newline="\n")
    args.doc.parent.mkdir(parents=True, exist_ok=True)
    args.doc.write_text(doc_markdown(results, snapshot_date), encoding="utf-8", newline="\n")
    print(f"{len(results)} competency questions run (snapshot {snapshot_date})")
    for r in results:
        a, b = len(r["without_reasoning"]["rows"]), len(r["with_reasoning"]["rows"])
        print(f"  {r['id']:5} rows without reasoning {a:3}  with reasoning {b:3}  {r['question'][:70]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
