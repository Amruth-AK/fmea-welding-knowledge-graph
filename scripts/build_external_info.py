"""Build data/external/external_info.json, the external information for each linked individual.

No network access: it combines mappings/external_links.csv with the saved coverage snapshot
(data/external/kg_coverage_raw.json, including the DBpedia details fetched by `kg_coverage.py --details`).
The file can therefore be used offline; only a refresh of the snapshot needs the public endpoints.

One item per linked individual (material or process): its links (exactMatch and/or broadMatch) with the
Wikidata label, description and aliases, and, when the snapshot has them, the DBpedia label, short
description and categories of the exact match (else of the first link).

Usage: python scripts/build_external_info.py [--out JSON]
"""
import argparse
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
LINKS = ROOT / "mappings" / "external_links.csv"
SNAPSHOT = ROOT / "data" / "external" / "kg_coverage_raw.json"
DEFAULT_OUT = ROOT / "data" / "external" / "external_info.json"
WD = "http://www.wikidata.org/entity/"


def build(links_path=None, snapshot_path=None):
    links = pd.read_csv(links_path or LINKS, dtype=str, keep_default_na=False)
    snap = json.loads((snapshot_path or SNAPSHOT).read_text(encoding="utf-8"))
    details = snap.get("dbpedia_details") or {}
    items = {}
    for r in links.to_dict("records"):
        e = snap["entities"][r["wikidata_qid"]]
        item = items.setdefault((r["kind"], r["local_label"]), {"kind": r["kind"], "local_label": r["local_label"], "links": [], "dbpedia": None})
        item["links"].append({"match": r["match"], "qid": r["wikidata_qid"], "uri": WD + r["wikidata_qid"], "label": e["label"],
                              "description": e["description"], "aliases": e["aliases"]})
    for item in items.values():
        item["links"].sort(key=lambda link: (link["match"] != "exactMatch", link["qid"]))  # the exact match first
        for link in item["links"]:
            d = details.get(link["qid"])
            if d:
                item["dbpedia"] = {"from_qid": link["qid"], "resource": d["resource"], "label": d["label"],
                                   "description": d["description"], "categories": d["categories"]}
                break
    return {"snapshot_checked_at": snap["checked_at"], "dbpedia_details_checked_at": snap.get("dbpedia_details_checked_at"),
            "note": "Built offline from mappings/external_links.csv and data/external/kg_coverage_raw.json by scripts/build_external_info.py.",
            "items": [items[k] for k in sorted(items)]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)
    info = build()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(info, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    with_dbp = sum(1 for i in info["items"] if i["dbpedia"])
    print(f"Wrote {len(info['items'])} items to {args.out} ({with_dbp} with DBpedia details)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
