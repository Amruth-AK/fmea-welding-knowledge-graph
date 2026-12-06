# FMEA Knowledge Reuse for Welding

A knowledge graph for quality engineers. The user picks a material and a welding process and sees which failure modes, causes and controls occurred in comparable past processes, including processes that are related only at the level of the process family (for example arc welding). Every answer points to the workbook, sheet and row it comes from. The tool does not predict anything: it sorts by the RPN recorded in the source.

Project for IE650 Knowledge Graphs, University of Mannheim (Data and Web Science Group), 2026.
Authors: Amruth Amruth, Aya El Majjouti.

## What is in the project

- **Own knowledge graph.** Seven FMEA exports of metal welding cases (103 entries) are parsed, mapped to canonical failure modes and cause origins with hand-made tables, and converted to RDF with a small ontology that keeps the source row of every entry (PROV-O) and reuses SKOS.
- **Public knowledge graphs.** Materials and welding processes are linked to Wikidata with `skos:exactMatch` or `skos:broadMatch`. DBpedia is reached through `owl:sameAs` from Wikidata and gives short descriptions and categories.
- **Processing beyond display.** OWL-RL reasoning with owlrl, SHACL validation with pySHACL, SPARQL aggregations, and 14 competency questions that are run with and without reasoning.
- **App.** A Streamlit app with three views: plan a process, explore, and competency questions.

## Quick start

Python 3.11 or newer. No Java and no triple store are needed.

```
git clone --recurse-submodules https://github.com/Amruth-AK/fmea-welding-knowledge-graph
cd fmea-welding-knowledge-graph
pip install -r requirements.txt
python -I scripts/run_all.py
streamlit run app/app.py
```

`run_all.py` rebuilds every generated file from the raw workbooks and then runs all checks. It takes about two minutes, needs no network and stops at the first failure. It also writes short Markdown summaries to `docs/`. The app reads the saved graph and the saved Wikidata and DBpedia snapshot, so it works without the network and without running the pipeline first. If the repository was cloned without `--recurse-submodules`, run `git submodule update --init`.

Tested with Python 3.11, pandas 3.1, rdflib 7.6, owlrl 7.6, pySHACL 0.40 and Streamlit 1.67.

## Repository layout

| Path | Content |
| --- | --- |
| `app/app.py` | Streamlit app |
| `ontology/fmea.ttl` | Ontology (schema only) |
| `shapes/fmea_shapes.ttl` | SHACL shapes |
| `queries/` | The 14 competency questions as SPARQL files |
| `mappings/` | Hand-made tables: case metadata, failure modes, cause origins, Wikidata links |
| `scripts/` | Pipeline scripts and check scripts |
| `data/raw/` | The FMEA dataset (git submodule) |
| `data/clean/` | Parsed and mapped CSV tables |
| `data/rdf/` | Instance graph, inferred graph, SHACL report, reasoning and query results |
| `data/external/` | Saved Wikidata and DBpedia snapshot and the file the app reads |

## Pipeline

```
data/raw (xlsx)
  -> parse_fmea.py       -> data/clean/clean_fmea.csv, fmea_effects.csv
  -> apply_mappings.py   -> data/clean/fmea_mapped.csv
  -> convert_to_rdf.py   -> data/rdf/fmea_data.ttl
  -> reason.py           -> data/rdf/fmea_inferred.ttl
  -> validate.py         -> data/rdf/shacl_report.ttl, shacl_summary.json
  -> run_queries.py      -> data/rdf/competency_results.json
build_external_info.py   -> data/external/external_info.json
```

The nine `check_*.py` scripts hold 72 checks. Results are compared with independent computations from the raw workbooks and the CSV files, and `check_shapes.py` applies 26 deliberate corruptions to the data to show that every SHACL shape fires.

## Results at a glance

- 7 cases, 103 entries, 45 canonical failure modes (from 64 source texts) and 19 canonical cause origins (from 22 source texts).
- Reasoning turns 3,999 asserted triples into 8,198. The saved graph keeps the asserted triples and the 1,054 inferred triples about our own data (5,053 in total).
- SHACL: 13 shapes. The inferred graph has no violation and three warnings. The graph without reasoning has 110 violations, so the validation needs the reasoning step.
- Five of the 14 competency questions (CQ4 to CQ8) return nothing without reasoning.

## Public knowledge graph snapshot

The Wikidata and DBpedia answers are saved in `data/external/kg_coverage_raw.json` (snapshot of 24 November 2026), so the app and the evaluation are reproducible offline. Which Wikidata candidate is an exact match is decided by hand and recorded with its evidence in `mappings/external_links.csv`. To refresh the snapshot, which needs the network:

```
python -I scripts/kg_coverage.py
python -I scripts/kg_coverage.py --details
python -I scripts/build_external_info.py
```

The public DBpedia endpoint has no `dbo:abstract` and is often unreachable, so the app falls back to the Wikidata description.

## Licences and data sources

- **Code:** MIT, see `LICENSE`.
- **Ontology:** CC BY 4.0, as declared in `ontology/fmea.ttl`.
- **FMEA data:** the dataset of [ranjith-24-prog/fmea-knowledge-reuse-dataset](https://github.com/ranjith-24-prog/fmea-knowledge-reuse-dataset) (commit `3eb9e9c`), data of the paper "Human-in-the-Loop Reuse of Risk Analysis Knowledge Using Large Language Models and Case-Based Reasoning". It is included as a git submodule. That repository has no licence, so it is not covered by the licence of this repository. The CSV and RDF files in `data/` are derived from it and contain extracts of its text.
- **Wikidata and DBpedia:** the saved snapshot holds Wikidata labels and descriptions (CC0) and DBpedia short descriptions and categories (CC BY-SA 3.0, derived from Wikipedia).
