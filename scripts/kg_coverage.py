"""Public-KG coverage check: do Wikidata and DBpedia cover our materials and welding processes?

For every material and welding process individual of mappings/cases.csv (plus the process families and the
root 'welding') it
  1. searches Wikidata (wbsearchentities, English) with the search terms of SEARCH_TERMS,
  2. fetches label, description, aliases, instance-of (P31) and subclass-of (P279) of the top candidates,
  3. fetches all superclasses (wdt:P279*) of those candidates from the Wikidata SPARQL endpoint,
  4. asks DBpedia (owl:sameAs from Wikidata) for the matching resource,
and saves everything to data/external/kg_coverage_raw.json with a timestamp. It prints a readable table.
It never writes mappings/external_links.csv: a person decides which candidate is an exact match, based on this
output, and records the evidence there. scripts/check_external_links.py then re-verifies those rows live.

Usage: python scripts/kg_coverage.py [--top N] [--out JSON] [--dbpedia-only | --details]
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "mappings" / "cases.csv"
DEFAULT_OUT = ROOT / "data" / "external" / "kg_coverage_raw.json"
WD_API = "https://www.wikidata.org/w/api.php"
WD_SPARQL = "https://query.wikidata.org/sparql"
DBPEDIA_SPARQL = "https://dbpedia.org/sparql"
# A generic client name; no personal data in the request headers.
HEADERS = {"User-Agent": "IE650-FMEA-course-project/0.1 (student project, University of Mannheim)", "Accept": "application/json"}

# Search terms per local label (exact labels of the individuals in the graph). A new case with a new
# material or process stops the run until its terms are added here.
SEARCH_TERMS = {
    ("material", "Aluminium"): ["aluminium", "aluminum"],
    ("material", "Steel"): ["steel"],
    ("material", "Copper"): ["copper"],
    ("process", "TIG Welding"): ["gas tungsten arc welding", "TIG welding"],
    ("process", "MIG Welding"): ["gas metal arc welding", "MIG welding"],
    ("process", "Resistance Spot Welding"): ["resistance spot welding", "spot welding"],
    ("process", "High-Frequency Electric Resistance Welding"): ["high-frequency welding", "electric resistance welding", "ERW"],
    ("process", "Linear Friction Welding"): ["linear friction welding", "friction welding"],
    ("process", "Laser Beam Welding"): ["laser beam welding", "laser welding"],
    ("family", "ArcWelding"): ["arc welding"],
    ("family", "ResistanceWelding"): ["resistance welding"],
    ("family", "FrictionWelding"): ["friction welding"],
    ("family", "BeamWelding"): ["beam welding", "electron beam welding"],
    ("root", "Welding"): ["welding"],
}


def get(url, timeout=(20, 90), accept=None, **params):
    """GET with polite pacing; on 429/503 wait (Retry-After if given, else growing waits) and retry."""
    headers = {**HEADERS, "Accept": accept} if accept else HEADERS
    for attempt in range(6):
        time.sleep(1.2)
        r = requests.get(url, params=params, headers=headers, timeout=timeout)
        if r.status_code in (429, 503):
            wait = int(r.headers["Retry-After"]) if r.headers.get("Retry-After", "").isdigit() else 8 * 2 ** attempt
            print(f"  {r.status_code} from {url.split('/')[2]}; waiting {wait} s (attempt {attempt + 1}/6)", file=sys.stderr)
            time.sleep(min(wait, 120))
            continue
        r.raise_for_status()
        return r.json()
    raise requests.RequestException(f"giving up on {url.split('/')[2]} after repeated rate limiting")


def search(term, limit):
    data = get(WD_API, action="wbsearchentities", search=term, language="en", uselang="en", type="item", limit=limit, format="json")
    return [{"id": h["id"], "label": h.get("label", ""), "description": h.get("description", ""), "match": h.get("match", {}).get("text", "")}
            for h in data.get("search", [])]


def entity_details(qids):
    out = {}
    for i in range(0, len(qids), 40):
        chunk = qids[i:i + 40]
        data = get(WD_API, action="wbgetentities", ids="|".join(chunk), props="labels|descriptions|aliases|claims",
                   languages="en", format="json")
        for qid, e in data.get("entities", {}).items():
            def ids(prop):
                return [c["mainsnak"]["datavalue"]["value"]["id"] for c in e.get("claims", {}).get(prop, [])
                        if c["mainsnak"].get("datavalue")]
            out[qid] = {"label": e.get("labels", {}).get("en", {}).get("value", ""),
                        "description": e.get("descriptions", {}).get("en", {}).get("value", ""),
                        "aliases": [a["value"] for a in e.get("aliases", {}).get("en", [])],
                        "instance_of": ids("P31"), "subclass_of": ids("P279")}
    return out


def ancestors(qids):
    """All superclasses (wdt:P279*) of each candidate, with English labels, from the Wikidata SPARQL endpoint."""
    values = " ".join(f"wd:{q}" for q in qids)
    query = f"""SELECT ?c ?a ?aLabel WHERE {{ VALUES ?c {{ {values} }} ?c wdt:P279* ?a .
                SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }} }}"""
    data = get(WD_SPARQL, query=query, format="json")
    out = {}
    for b in data["results"]["bindings"]:
        c, a = b["c"]["value"].rsplit("/", 1)[-1], b["a"]["value"].rsplit("/", 1)[-1]
        if a != c:
            out.setdefault(c, []).append({"id": a, "label": b.get("aLabel", {}).get("value", a)})
    return out


def dbpedia(qids):
    """DBpedia resources linked from Wikidata with owl:sameAs, and whether they have an English abstract."""
    values = " ".join(f"<http://www.wikidata.org/entity/{q}>" for q in qids)
    query = f"""PREFIX owl: <http://www.w3.org/2002/07/owl#> PREFIX dbo: <http://dbpedia.org/ontology/>
                SELECT ?wd ?s (COUNT(?abs) AS ?abstracts) WHERE {{ VALUES ?wd {{ {values} }}
                ?s owl:sameAs ?wd . FILTER(STRSTARTS(STR(?s), "http://dbpedia.org/resource/"))
                OPTIONAL {{ ?s dbo:abstract ?abs FILTER(lang(?abs) = "en") }} }} GROUP BY ?wd ?s"""
    data = get(DBPEDIA_SPARQL, timeout=(15, 120), accept="application/sparql-results+json", query=query)
    out = {}
    for b in data["results"]["bindings"]:
        out[b["wd"]["value"].rsplit("/", 1)[-1]] = {"resource": b["s"]["value"], "has_english_abstract": int(b["abstracts"]["value"]) > 0}
    return out


def dbpedia_details(resources):
    """English label, short description (dbo:description) and categories (dct:subject) of DBpedia resources."""
    values = " ".join(f"<{r}>" for r in resources)
    query = f"""PREFIX dbo: <http://dbpedia.org/ontology/> PREFIX dct: <http://purl.org/dc/terms/>
                PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
                SELECT ?s ?label ?desc ?cat WHERE {{ VALUES ?s {{ {values} }}
                OPTIONAL {{ ?s rdfs:label ?label FILTER(LANG(?label) = "en") }}
                OPTIONAL {{ ?s dbo:description ?desc FILTER(LANG(?desc) = "en") }}
                OPTIONAL {{ ?s dct:subject ?cat }} }}"""
    data = get(DBPEDIA_SPARQL, timeout=(15, 120), accept="application/sparql-results+json", query=query)
    out = {}
    for b in data["results"]["bindings"]:
        d = out.setdefault(b["s"]["value"], {"label": None, "description": None, "categories": []})
        d["label"] = b.get("label", {}).get("value", d["label"])
        d["description"] = b.get("desc", {}).get("value", d["description"])
        cat = b.get("cat", {}).get("value", "").replace("http://dbpedia.org/resource/Category:", "")
        if cat and cat not in d["categories"]:
            d["categories"].append(cat)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--top", type=int, default=5, help="candidates kept per search term")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--dbpedia-only", action="store_true", help="keep the Wikidata part of the snapshot and redo only the DBpedia part")
    ap.add_argument("--details", action="store_true",
                    help="fetch DBpedia label, description and categories of the linked items into the snapshot (used by build_external_info.py)")
    args = ap.parse_args(argv)

    if args.details:
        snapshot = json.loads(args.out.read_text(encoding="utf-8"))
        links = pd.read_csv(ROOT / "mappings" / "external_links.csv", dtype=str, keep_default_na=False)
        resources = {q: snapshot["dbpedia"][q]["resource"] for q in links.wikidata_qid if q in (snapshot.get("dbpedia") or {})}
        try:
            fetched = dbpedia_details(sorted(set(resources.values())))
        except requests.RequestException as e:
            print(f"ERROR: DBpedia not reachable, the snapshot was not changed: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            return 1
        details = {q: {"resource": res, **fetched.get(res, {"label": None, "description": None, "categories": []})} for q, res in resources.items()}
        snapshot["dbpedia_details"] = details
        snapshot["dbpedia_details_checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        args.out.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False), encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        for q, d in sorted(details.items()):
            print(f"  {q:>10} {d['resource'].rsplit('/', 1)[-1]:32} description: {d['description'] is not None!s:5} categories: {len(d['categories'])}")
        print(f"{len(details)} linked items; {sum(1 for q in links.wikidata_qid if q not in details)} without a DBpedia resource")
        return 0

    if args.dbpedia_only:
        snapshot = json.loads(args.out.read_text(encoding="utf-8"))
        top_ids = sorted({h["id"] for per in snapshot["searches"].values() for hits in per.values() for h in hits[:3]})
        try:
            snapshot["dbpedia"], snapshot["dbpedia_error"] = dbpedia(top_ids), None
        except requests.RequestException as e:
            snapshot["dbpedia_error"] = f"{type(e).__name__}: {str(e)[:160]}"
        snapshot["dbpedia_checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        args.out.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False), encoding="utf-8")
        found = snapshot["dbpedia"] or {}
        print(f"DBpedia: {len(found)} of {len(top_ids)} candidates have an owl:sameAs resource; error: {snapshot['dbpedia_error']}")
        for q, d in sorted(found.items()):
            print(f"  {q:>10} -> {d['resource']} (English abstract: {d['has_english_abstract']})")
        return 0

    cases = pd.read_csv(CASES, dtype=str, keep_default_na=False)
    needed = ({("material", m) for m in cases.material} | {("process", p) for p in cases.welding_process})
    missing = sorted(needed - set(SEARCH_TERMS))
    if missing:
        print(f"ERROR: add search terms for {missing} to SEARCH_TERMS", file=sys.stderr)
        return 1

    try:
        searches = {f"{kind}|{label}": {term: search(term, args.top) for term in terms}
                    for (kind, label), terms in SEARCH_TERMS.items()}
        qids = sorted({h["id"] for per in searches.values() for hits in per.values() for h in hits})
        details = entity_details(qids)
        supers = ancestors(qids)
    except requests.RequestException as e:
        print(f"ERROR: Wikidata is not reachable or keeps rate limiting: {e}", file=sys.stderr)
        return 1

    snapshot = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "endpoints": [WD_API, WD_SPARQL, DBPEDIA_SPARQL],
                "searches": searches, "entities": details, "superclasses": supers, "dbpedia": None, "dbpedia_error": None}

    def save():
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False), encoding="utf-8")

    save()  # the Wikidata part is kept even if DBpedia fails
    top_ids = sorted({h["id"] for per in searches.values() for hits in per.values() for h in hits[:3]})
    try:
        dbp = snapshot["dbpedia"] = dbpedia(top_ids)
    except requests.RequestException as e:  # an unreachable DBpedia is a coverage finding, not a crash
        dbp = {}
        snapshot["dbpedia_error"] = f"{type(e).__name__}: {str(e)[:160]}"
        print(f"WARNING: DBpedia not reachable: {snapshot['dbpedia_error']}", file=sys.stderr)
    save()

    sys.stdout.reconfigure(encoding="utf-8")
    for key, per in searches.items():
        print(f"\n== {key}")
        for term, hits in per.items():
            print(f"  search '{term}': {len(hits)} hits")
            for h in hits[:3]:
                welding = [a["label"] for a in supers.get(h["id"], []) if "welding" in a["label"].lower()]
                d = dbp.get(h["id"])
                print(f"    {h['id']:>10}  {h['label'][:38]:38} | {h['description'][:70]:70} | welding ancestors: {welding[:3]} | DBpedia: "
                      f"{d['resource'].rsplit('/', 1)[-1] + (' +abstract' if d['has_english_abstract'] else ' no abstract') if d else 'none'}")
    print(f"\nSnapshot with {len(qids)} candidates written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
