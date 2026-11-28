"""Checks for mappings/external_links.csv, the Wikidata links found by scripts/kg_coverage.py, and for the
offline file with the external information (data/external/external_info.json).

Offline part:
  A. the file has exactly the expected columns and every cell is filled (a description may be empty when
     Wikidata itself has none);
  B. every link names an existing individual of mappings/cases.csv (kind material or process); match is
     exactMatch or broadMatch; at most one exactMatch per individual; Q-ids are well formed and unique;
     checked_on is a date;
  C. every Q-id was a candidate of the coverage check (data/external/kg_coverage_raw.json) and the recorded
     label and description equal the snapshot. exactMatch: our label equals the Wikidata label or an English
     alias. broadMatch: our label contains the Wikidata label and is longer (Wikidata's concept is broader);
  E. data/external/external_info.json equals a fresh build from the links and the snapshot and has an item for
     every linked individual, so it can be used without network access.
Live part (skipped with --offline):
  D. every Q-id is fetched again from Wikidata; it still exists and its English label and description still
     equal the recorded ones (drift detection), and the label rule of C still holds.
Then prints the individuals without any link and those with a broadMatch only (informational).

Run: python -I scripts/check_external_links.py [--offline]      (exit 0 all pass, 1 a check failed, 2 live part could not run)
"""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))  # needed because -I drops the script dir
import build_external_info as bi  # noqa: E402
import kg_coverage as kc  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LINKS = ROOT / "mappings" / "external_links.csv"
SNAPSHOT = ROOT / "data" / "external" / "kg_coverage_raw.json"
INFO = bi.DEFAULT_OUT
COLUMNS = ["kind", "local_label", "match", "wikidata_qid", "wikidata_label", "wikidata_description", "evidence", "checked_on"]
MATCHES = {"exactMatch", "broadMatch"}
results = []


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def names(entity):
    return {entity["label"].casefold(), *(a.casefold() for a in entity["aliases"])}


def label_ok(row, entity):
    """exactMatch: our label is the Wikidata label or an alias. broadMatch: it refines the Wikidata label."""
    local, wd = row["local_label"].casefold(), entity["label"].casefold()
    if row["match"] == "exactMatch":
        return local in names(entity)
    return wd in local and wd != local


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true", help="skip the live Wikidata comparison")
    args = ap.parse_args(argv)

    links = pd.read_csv(LINKS, dtype=str, keep_default_na=False)
    cases = pd.read_csv(kc.CASES, dtype=str, keep_default_na=False)
    individuals = {("material", m) for m in cases.material} | {("process", p) for p in cases.welding_process}

    required = [c for c in COLUMNS if c != "wikidata_description"]  # a sparse Wikidata item may have no description
    record("A. columns are exactly the expected ones and no cell is empty (except a description Wikidata itself lacks)",
           list(links.columns) == COLUMNS and not (links[required] == "").any().any(), f"{len(links)} links")

    keys = list(zip(links.kind, links.local_label))
    exact_counts = Counter(k for k, m in zip(keys, links.match) if m == "exactMatch")
    bad_date = [d for d in links.checked_on if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) or date.fromisoformat(d) > date.today()]
    ok_b = (set(keys) <= individuals and set(links.match) <= MATCHES and all(v == 1 for v in exact_counts.values())
            and len(set(zip(keys, links.match))) == len(keys) and links.wikidata_qid.is_unique
            and links.wikidata_qid.str.fullmatch(r"Q[1-9][0-9]*").all() and not bad_date)
    record("B. links name real individuals, match is exactMatch or broadMatch, one exactMatch per individual, Q-ids are "
           "well formed and unique, dates are valid", ok_b,
           f"unknown individuals: {sorted(set(keys) - individuals)}" if not set(keys) <= individuals else "")

    snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    problems = []
    for r in links.to_dict("records"):
        e = snap["entities"].get(r["wikidata_qid"])
        if e is None:
            problems.append(f"{r['wikidata_qid']} was not a candidate of the coverage check")
            continue
        if e["label"] != r["wikidata_label"] or e["description"] != r["wikidata_description"]:
            problems.append(f"{r['wikidata_qid']}: recorded label or description differs from the snapshot")
        if not label_ok(r, e):
            problems.append(f"{r['wikidata_qid']}: '{r['local_label']}' does not satisfy the {r['match']} label rule")
    record("C. every Q-id comes from the coverage snapshot with the same label and description, and our label satisfies "
           "the exactMatch or broadMatch rule", not problems, "; ".join(problems[:3]) or f"snapshot of {snap['checked_at']}")

    # E. the offline file
    try:
        fresh = bi.build(LINKS, SNAPSHOT)
        on_disk = json.loads(INFO.read_text(encoding="utf-8")) if INFO.is_file() else None
        item_keys = {(i["kind"], i["local_label"]) for i in fresh["items"]}
        with_dbpedia = sum(1 for i in fresh["items"] if i["dbpedia"])
        record("E. data/external/external_info.json equals a fresh offline build and has an item for every linked individual",
               on_disk == fresh and item_keys == set(keys) and all(i["links"] and i["links"][0]["label"] for i in fresh["items"]),
               f"{len(fresh['items'])} items, {with_dbpedia} with DBpedia details" if on_disk == fresh
               else "run scripts/build_external_info.py to refresh it")
    except (KeyError, ValueError) as e:
        record("E. data/external/external_info.json equals a fresh offline build", False, f"{type(e).__name__}: {e}")

    code_live = 0
    if args.offline:
        print("      live comparison skipped (--offline)")
    else:
        try:
            live = kc.entity_details(sorted(links.wikidata_qid))
        except Exception as e:  # network or rate limit: the live part could not run, which is not the same as failing
            print(f"      live comparison could not run: {type(e).__name__}: {str(e)[:120]}")
            live, code_live = None, 2
        if live is not None:
            drift = []
            for r in links.to_dict("records"):
                e = live.get(r["wikidata_qid"])
                if not e or not e["label"]:
                    drift.append(f"{r['wikidata_qid']} no longer exists or has no English label")
                    continue
                if e["label"] != r["wikidata_label"] or e["description"] != r["wikidata_description"]:
                    drift.append(f"{r['wikidata_qid']}: label or description changed on Wikidata")
                if not label_ok(r, e):
                    drift.append(f"{r['wikidata_qid']}: '{r['local_label']}' no longer satisfies the {r['match']} label rule")
            record("D. live Wikidata still has every Q-id with the recorded label and description", not drift,
                   "; ".join(drift[:3]) or f"{len(links)} entities compared")

    linked = set(keys)
    broad_only = sorted(linked - set(exact_counts))
    print(f"\nindividuals without any link: {sorted(individuals - linked) or 'none'}")
    print(f"individuals with a broadMatch only: {broad_only or 'none'}")
    print(f"{sum(results)}/{len(results)} checks passed")
    return 1 if not all(results) else code_live


if __name__ == "__main__":
    sys.exit(main())
