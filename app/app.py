"""FMEA knowledge reuse for welding: Streamlit app.

Pick a material and a welding process and see which failure modes, causes and controls occurred in comparable past
processes, including processes that are related only at the level of the process family (for example arc welding).
Every row can be traced to its source workbook, sheet and row.

Data: the saved inferred graph data/rdf/fmea_inferred.ttl (queried with rdflib) and the saved public-KG snapshot
data/external/external_info.json (Wikidata and DBpedia). The app works offline; the optional refresh needs the network,
uses short timeouts and leaves the saved file unchanged when it fails.

Run: streamlit run app/app.py
"""
import copy
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st
from rdflib import Graph, Literal, URIRef

ROOT = Path(__file__).resolve().parents[1]
INFERRED = ROOT / "data" / "rdf" / "fmea_inferred.ttl"
EXTERNAL = ROOT / "data" / "external" / "external_info.json"
REASONING = ROOT / "data" / "rdf" / "reasoning_summary.json"
SHACL = ROOT / "data" / "rdf" / "shacl_summary.json"
CQ_RESULTS = ROOT / "data" / "rdf" / "competency_results.json"
QUERIES = ROOT / "queries"

PREFIXES = """
PREFIX fmea:    <http://example.org/fmea#>
PREFIX rdfs:    <http://www.w3.org/2000/01/rdf-schema#>
PREFIX skos:    <http://www.w3.org/2004/02/skos/core#>
PREFIX prov:    <http://www.w3.org/ns/prov#>
PREFIX dcterms: <http://purl.org/dc/terms/>
"""

# Which of our two filters a result matches, from the closest to the most general.
SAME_PROCESS_AND_MATERIAL, SAME_PROCESS, SAME_FAMILY = 1, 2, 3
LEVEL_LABELS = {SAME_PROCESS_AND_MATERIAL: "Same process and material", SAME_PROCESS: "Same process, other material"}
SORT_RPN, SORT_MATCH = "Highest RPN", "Closest match first"

ENTRY_QUERY = PREFIXES + """
SELECT ?entry ?id ?caseIri ?caseLabel ?matIri ?material ?procIri ?process ?familyLabel ?step ?failureMode ?categoryLabel
       ?cause ?originLabel ?originTypeLabel ?severity ?occurrence ?detection ?rpn ?prevention ?detectionControl
       ?file ?sheet ?row
WHERE {
  VALUES ?selected { <PROCESS> }
  ?selected a ?family .
  ?family rdfs:subClassOf fmea:WeldingProcess ;
          rdfs:label ?familyLabel .
  FILTER(?family != fmea:WeldingProcess)
  ?procIri a ?family ;
           rdfs:label ?process .
  ?caseIri fmea:usesProcess ?procIri ;
           fmea:usesMaterial ?matIri ;
           rdfs:label ?caseLabel .
  ?matIri rdfs:label ?material .
  ?entry fmea:forCase ?caseIri ;
         dcterms:identifier ?id ;
         fmea:inProcessStep/rdfs:label ?step ;
         fmea:hasFailureMode ?fm ;
         fmea:hasCause ?c ;
         fmea:severity ?severity ;
         fmea:occurrence ?occurrence ;
         fmea:detection ?detection ;
         fmea:rpn ?rpn ;
         prov:wasDerivedFrom ?src .
  ?fm skos:prefLabel ?failureMode ;
      a ?category .
  ?category rdfs:label ?categoryLabel .
  FILTER(?category NOT IN (fmea:FailureMode, fmea:CanonicalTerm, fmea:WeldImperfection, fmea:ProcessOrInspectionFailure))
  ?c fmea:causeText ?cause ;
     fmea:attributedTo ?origin .
  ?origin skos:prefLabel ?originLabel ;
          a ?originType .
  ?originType rdfs:label ?originTypeLabel .
  FILTER(?originType IN (fmea:HumanActor, fmea:Equipment, fmea:Tooling, fmea:InputProduct))
  ?src fmea:sourceFile ?file ;
       fmea:sourceSheet ?sheet ;
       fmea:sourceRowNumber ?row .
  OPTIONAL { ?entry fmea:hasPreventionControl/fmea:controlText ?prevention }
  OPTIONAL { ?entry fmea:hasDetectionControl/fmea:controlText ?detectionControl }
}
"""

EFFECT_QUERY = PREFIXES + """
SELECT ?entry ?effect ?severity
WHERE { ?entry fmea:hasEffect ?e . ?e fmea:effectText ?effect ; fmea:effectSeverity ?severity }
"""

OPTION_QUERY = PREFIXES + """
SELECT DISTINCT ?kind ?iri ?label ?familyLabel
WHERE {
  ?case fmea:usesMaterial|fmea:usesProcess ?iri .
  ?iri rdfs:label ?label .
  OPTIONAL { ?iri a ?family . ?family rdfs:subClassOf fmea:WeldingProcess ; rdfs:label ?familyLabel .
             FILTER(?family != fmea:WeldingProcess) }
  BIND(IF(EXISTS { ?iri a fmea:Material }, "material", "process") AS ?kind)
}
"""


# --- graph and queries --------------------------------------------------------------------------------------------------

def to_py(term):
    if term is None:
        return None
    if isinstance(term, Literal):
        value = term.toPython()
        return value if isinstance(value, (int, float, str)) else str(value)
    return str(term)


def load_graph(path=INFERRED):
    return Graph().parse(path, format="turtle")


def run(graph, sparql):
    """Run a SELECT query; one dict per result row."""
    result = graph.query(sparql)
    names = [str(v) for v in result.vars]
    return [{n: to_py(row[n]) for n in names} for row in result]


def options(graph):
    """Materials and welding processes of the cases: lists of (iri, label[, family label]), sorted by label."""
    rows = run(graph, OPTION_QUERY)
    materials = sorted((r["iri"], r["label"]) for r in rows if r["kind"] == "material")
    processes = sorted((r["iri"], r["label"], r["familyLabel"]) for r in rows if r["kind"] == "process")
    return materials, processes


def match_label(level, family):
    return LEVEL_LABELS.get(level) or f"Same family: {family}"


def plan(graph, material_iri, process_iri):
    """One row per FMEA entry of the cases whose process is in the family of the selected process, with its match level.

    Level 1: the case has the selected process and material. Level 2: the selected process with another material.
    Level 3: another process of the same family (for example MIG for TIG welding, both arc welding)."""
    rows = run(graph, ENTRY_QUERY.replace("<PROCESS>", f"<{process_iri}>"))
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    controls = ["prevention", "detectionControl"]
    agg = {c: "first" for c in df.columns if c not in controls + ["entry"]}
    agg.update({c: (lambda s: " | ".join(sorted(set(s.dropna()))) or None) for c in controls})
    df = df.groupby("entry", as_index=False).agg(agg)  # one row per entry even if an entry had several controls
    for c in controls:  # a missing control is None, not NaN (NaN counts as true in a condition); object dtype keeps the None
        df[c] = pd.Series([v if isinstance(v, str) else None for v in df[c]], dtype=object, index=df.index)
    effects = {}
    for r in run(graph, EFFECT_QUERY):
        effects.setdefault(r["entry"], []).append((r["effect"], r["severity"]))
    df["effects"] = df["entry"].map(lambda e: sorted(effects.get(e, [])))
    df["level"] = [SAME_PROCESS_AND_MATERIAL if (p == process_iri and m == material_iri) else SAME_PROCESS if p == process_iri else SAME_FAMILY
                   for p, m in zip(df["procIri"], df["matIri"])]
    df["match"] = [match_label(lv, fam) for lv, fam in zip(df["level"], df["familyLabel"])]
    return df.sort_values(["rpn", "id"], ascending=[False, True]).reset_index(drop=True)


def summarise(df, sort=SORT_RPN):
    """One row per canonical failure mode: closest match, number of cases and entries, highest recorded RPN."""
    if df.empty:
        return pd.DataFrame(columns=["Failure mode", "Category", "Match", "Cases", "Entries", "Highest RPN"])
    g = (df.groupby(["failureMode", "categoryLabel"])
           .agg(level=("level", "min"), family=("familyLabel", "first"), cases=("caseIri", "nunique"),
                entries=("entry", "count"), rpn=("rpn", "max")).reset_index())
    g["match"] = [match_label(lv, fam) for lv, fam in zip(g["level"], g["family"])]
    order = ["rpn", "level", "failureMode"] if sort == SORT_RPN else ["level", "rpn", "failureMode"]
    g = g.sort_values(order, ascending=[False, True, True] if sort == SORT_RPN else [True, False, True]).reset_index(drop=True)
    out = g[["failureMode", "categoryLabel", "match", "cases", "entries", "rpn"]]
    out.columns = ["Failure mode", "Category", "Match", "Cases", "Entries", "Highest RPN"]
    return out


def run_competency_query(graph, number):
    """Run queries/cqNN_*.rq on the graph; returns (question, DataFrame)."""
    path = next(QUERIES.glob(f"cq{number:02d}_*.rq"))
    text = path.read_text(encoding="utf-8")
    question = re.match(r"#\s*CQ\d+:\s*(.*)", text).group(1)
    return question, pd.DataFrame(run(graph, text))


# --- external information (offline first) -------------------------------------------------------------------------------

def load_external(path=EXTERNAL):
    data = json.loads(path.read_text(encoding="utf-8"))
    return data, {(it["kind"], it["local_label"]): it for it in data["items"]}


def external_text(item):
    """What the app shows for one linked individual: (match type, Wikidata link, label, description, DBpedia description,
    DBpedia categories, where the description comes from)."""
    link = item["links"][0]
    db = item.get("dbpedia") or {}
    db_text = db.get("description")
    description = db_text or link.get("description") or ""
    source = "DBpedia" if db_text else "Wikidata" if link.get("description") else "none"
    return {"match": link["match"], "qid": link["qid"], "uri": link["uri"], "label": link["label"],
            "wikidata_description": link.get("description") or "", "dbpedia_resource": db.get("resource"),
            "description": description, "description_source": source, "categories": db.get("categories") or []}


WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
DBPEDIA_SPARQL = "https://dbpedia.org/sparql"
AGENT = "fmea-welding-kg-course-project/1.0"
TIMEOUT = 5  # seconds per request


def _select(endpoint, query, timeout):
    from SPARQLWrapper import JSON, SPARQLWrapper
    client = SPARQLWrapper(endpoint, agent=AGENT)
    client.setQuery(query)
    client.setReturnFormat(JSON)
    client.setTimeout(timeout)
    return client.query().convert()["results"]["bindings"]


WIKIDATA_API = "https://www.wikidata.org/w/api.php"


def fetch_wikidata(qids, timeout=TIMEOUT):
    """{qid: (label, description)} for the given Q-ids. The SPARQL endpoint is tried first; when it fails (it rate-limits
    often) the Wikidata API answers the same question."""
    try:
        return fetch_wikidata_sparql(qids, timeout)
    except Exception:
        return fetch_wikidata_api(qids, timeout)


def fetch_wikidata_api(qids, timeout=TIMEOUT):
    import requests
    response = requests.get(WIKIDATA_API, timeout=timeout, headers={"User-Agent": AGENT},
                            params={"action": "wbgetentities", "ids": "|".join(qids), "props": "labels|descriptions", "languages": "en", "format": "json"})
    response.raise_for_status()
    entities = response.json()["entities"]
    return {q: (e.get("labels", {}).get("en", {}).get("value", ""), e.get("descriptions", {}).get("en", {}).get("value", ""))
            for q, e in entities.items() if "missing" not in e}


def fetch_wikidata_sparql(qids, timeout=TIMEOUT):
    """{qid: (label, description)} for the given Q-ids, in one SPARQL request."""
    values = " ".join(f"wd:{q}" for q in qids)
    query = f"""PREFIX wd: <http://www.wikidata.org/entity/> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
    PREFIX schema: <http://schema.org/>
    SELECT ?item ?label ?description WHERE {{ VALUES ?item {{ {values} }}
      OPTIONAL {{ ?item rdfs:label ?label FILTER(LANG(?label) = "en") }}
      OPTIONAL {{ ?item schema:description ?description FILTER(LANG(?description) = "en") }} }}"""
    out = {}
    for b in _select(WIKIDATA_SPARQL, query, timeout):
        qid = b["item"]["value"].rsplit("/", 1)[-1]
        out[qid] = (b.get("label", {}).get("value", ""), b.get("description", {}).get("value", ""))
    return out


def fetch_dbpedia(resources, timeout=TIMEOUT):
    """{resource: (description or None, [categories])} for the given DBpedia resources, in one request."""
    values = " ".join(f"<{r}>" for r in resources)
    query = f"""PREFIX dbo: <http://dbpedia.org/ontology/> PREFIX dct: <http://purl.org/dc/terms/>
    SELECT ?r ?description ?category WHERE {{ VALUES ?r {{ {values} }}
      OPTIONAL {{ ?r dbo:description ?description FILTER(LANG(?description) = "en") }}
      OPTIONAL {{ ?r dct:subject ?category }} }}"""
    out = {}
    for b in _select(DBPEDIA_SPARQL, query, timeout):
        entry = out.setdefault(b["r"]["value"], [None, []])
        if "description" in b:
            entry[0] = b["description"]["value"]
        if "category" in b and b["category"]["value"] not in entry[1]:
            entry[1].append(b["category"]["value"])
    return {r: (d, [c.rsplit("Category:", 1)[-1] for c in cats]) for r, (d, cats) in out.items()}


def refresh_external(path=EXTERNAL, fetch_wd=fetch_wikidata, fetch_db=fetch_dbpedia, now=None):
    """Refresh the saved external information from Wikidata (required) and DBpedia (best effort).

    Returns (ok, message). When Wikidata cannot be reached, answers incompletely or the file cannot be written,
    the saved file stays exactly as it was."""
    data = json.loads(path.read_text(encoding="utf-8"))
    qids = sorted({link["qid"] for item in data["items"] for link in item["links"]})
    try:
        wikidata = fetch_wd(qids)
    except Exception as error:  # timeouts, HTTP errors, malformed answers
        return False, f"Refresh failed ({type(error).__name__}). The saved information is unchanged."
    missing = [q for q in qids if q not in wikidata or not wikidata[q][0]]
    if missing:
        return False, f"Wikidata returned no label for {', '.join(missing)}. The saved information is unchanged."
    new = copy.deepcopy(data)
    for item in new["items"]:
        for link in item["links"]:
            link["label"], link["description"] = wikidata[link["qid"]]
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    new["snapshot_checked_at"] = stamp
    note = ""
    try:
        dbpedia = fetch_db(sorted({item["dbpedia"]["resource"] for item in new["items"] if item.get("dbpedia")}))
        for item in new["items"]:
            db = item.get("dbpedia")
            if db and db["resource"] in dbpedia:
                db["description"], db["categories"] = dbpedia[db["resource"]]
        new["dbpedia_details_checked_at"] = stamp
    except Exception:
        note = " DBpedia was not reachable, so its saved descriptions and categories are kept."
    temp = None
    try:
        fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(new, f, indent=1, ensure_ascii=False)
            f.write("\n")
        os.replace(temp, path)
    except OSError as error:
        if temp and os.path.exists(temp):
            os.remove(temp)
        return False, f"The refreshed information could not be saved ({type(error).__name__}). The saved information is unchanged."
    return True, f"External information refreshed from Wikidata on {stamp[:10]}.{note}"


# --- screens ------------------------------------------------------------------------------------------------------------

def md(text):
    """Escape characters that Markdown would interpret, so that source wording is shown as written."""
    return re.sub(r"([\\`*_{}\[\]()#+!|~$<>])", r"\\\1", str(text))


def external_card(container, title, kind, label, info):
    item = info.get((kind, label))
    container.markdown(f"**{title}: {md(label)}**")
    if not item:
        container.caption("No Wikidata link for this item.")
        return
    t = external_text(item)
    concept = ("Same concept (skos:exactMatch)" if t["match"] == "exactMatch"
               else "Broader concept only (skos:broadMatch): the text below describes the broader concept")
    container.markdown(f"[{md(t['label'])}]({t['uri']}) ({t['qid']}). {concept}.")
    if t["description"]:
        container.write(t["description"])
        container.caption(f"Description from {t['description_source']}." + (" DBpedia has none, so the Wikidata description is shown." if t["description_source"] == "Wikidata" and t["dbpedia_resource"] else ""))
    else:
        container.caption("Neither Wikidata nor DBpedia has a description for this item.")
    if t["categories"]:
        container.caption("DBpedia categories: " + ", ".join(c.replace("_", " ") for c in t["categories"][:8]))


def entry_card(r):
    title = f"{r.id}   RPN {r.rpn}   {r.match}   {r.caseLabel}"
    with st.expander(title):
        left, right = st.columns(2)
        effects = "\n".join(f"- {md(text)} (severity {sev})" for text, sev in r.effects) or "- none recorded"
        left.markdown(f"**Process step:** {md(r.step)}\n\n**Cause:** {md(r.cause)}\n\n**Cause origin:** {md(r.originLabel)} ({r.originTypeLabel})\n\n"
                      f"**Failure mode category:** {r.categoryLabel}\n\n**Effects:**\n{effects}")
        right.markdown(f"**Prevention control:** {md(r.prevention) if r.prevention else 'none recorded'}\n\n"
                       f"**Detection control:** {md(r.detectionControl) if r.detectionControl else 'none recorded'}\n\n"
                       f"**Severity x occurrence x detection:** {r.severity} x {r.occurrence} x {r.detection} = {r.rpn}\n\n"
                       f"**Source:** {md(r.file)}, sheet {md(r.sheet)}, row {r.row}\n\n**Process and material:** {md(r.process)}, {md(r.material)}")


def view_plan(graph):
    materials, processes = options(graph)
    st.header("Plan a process")
    st.write("Choose the material and the welding process you plan. The tool lists the failure modes recorded in comparable past processes, "
             "with the closest match first or by the highest recorded RPN. Nothing is predicted: the RPN is the value in the source FMEA.")
    c1, c2 = st.columns(2)
    material = c1.selectbox("Material", [m[1] for m in materials], index=[m[1] for m in materials].index("Aluminium") if "Aluminium" in [m[1] for m in materials] else 0, key="material")
    proc_labels = [p[1] for p in processes]
    process = c2.selectbox("Welding process", proc_labels, index=proc_labels.index("MIG Welding") if "MIG Welding" in proc_labels else 0, key="process")
    mat_iri = dict((m[1], m[0]) for m in materials)[material]
    proc_iri, family = next((p[0], p[2]) for p in processes if p[1] == process)
    df = plan(graph, mat_iri, proc_iri)
    if df.empty:
        st.warning("No entries found for this process family.")
        return
    levels = set(df["level"])
    if SAME_PROCESS_AND_MATERIAL in levels:
        st.success(f"{process} on {material} occurs in the data. Rows from other processes of the family ({family}) are marked as related.")
    elif SAME_PROCESS in levels:
        st.info(f"No case in the data combines {process} with {material}. Showing {process} on other materials and related processes of the family ({family}).")
    else:
        st.info(f"No case in the data uses {process}. Showing related processes of the family ({family}) only.")
    m1, m2, m3 = st.columns(3)
    m1.metric("Failure modes", df["failureMode"].nunique())
    m2.metric("Entries", len(df))
    m3.metric("Cases", df["caseIri"].nunique())

    sort = st.radio("Sort by", [SORT_RPN, SORT_MATCH], horizontal=True, key="sort")
    wanted = st.multiselect("Show matches", [LEVEL_LABELS[1], LEVEL_LABELS[2], f"Same family: {family}"],
                            default=[LEVEL_LABELS[1], LEVEL_LABELS[2], f"Same family: {family}"], key="matches")
    shown = df[df["match"].isin(wanted)]
    table = summarise(shown, sort)
    st.dataframe(table, hide_index=True, width="stretch")
    if table.empty:
        st.info("Select at least one kind of match.")
    else:
        st.subheader("Entries behind a failure mode")
        choice = st.selectbox("Failure mode", list(table["Failure mode"]), key="failure_mode")
        for r in shown[shown["failureMode"] == choice].sort_values(["level", "rpn"], ascending=[True, False]).itertuples():
            entry_card(r)

    st.subheader("External information")
    info_all, info = load_external()
    a, b = st.columns(2)
    external_card(a, "Material", "material", material, info)
    external_card(b, "Welding process", "process", process, info)
    st.caption(f"Saved snapshot of Wikidata and DBpedia from {info_all['snapshot_checked_at'][:10]}. The app does not need the network.")
    if st.button("Refresh external info (live, 5 s timeout)", key="refresh"):
        ok, message = refresh_external()
        (st.success if ok else st.warning)(message)


def view_explore(graph):
    st.header("Explore")
    st.write("Aggregations over all 103 entries of the 7 cases, and the checks of the knowledge graph.")
    tabs = st.tabs(["Recurring failure modes", "Highest RPN", "Cause origins", "Common controls", "Reasoning", "SHACL"])
    for tab, number in zip(tabs[:4], (10, 11, 12, 13)):
        with tab:
            question, df = run_competency_query(graph, number)
            st.subheader(question)
            st.dataframe(df, hide_index=True, width="stretch")
    with tabs[4]:
        reasoning = json.loads(REASONING.read_text(encoding="utf-8"))
        st.subheader("What reasoning adds")
        st.write(f"OWL-RL reasoning turns {reasoning['asserted_triples']} asserted triples into {reasoning['closure_triples']}; "
                 f"{reasoning['kept_inferred']} inferred triples about our data are kept in the saved graph.")
        rows = pd.DataFrame(reasoning["counts_with_and_without_reasoning"])
        rows.columns = ["Question (entries found)", "Without reasoning", "With reasoning"]
        st.dataframe(rows, hide_index=True, width="stretch")
    with tabs[5]:
        shacl = json.loads(SHACL.read_text(encoding="utf-8"))
        inf, ass = shacl["inferred"], shacl["asserted"]
        st.subheader("SHACL validation")
        a, b, c = st.columns(3)
        a.metric("Entries checked", inf["entries"])
        b.metric("Violations", inf["violations"])
        c.metric("Warnings", inf["warnings"])
        st.write(f"On the graph without reasoning the same shapes report {ass['violations']} violations, because the control and case links "
                 "only exist after reasoning.")
        warnings = pd.DataFrame([{"Entry": r["focus_id"], "Message": r["message"]} for r in shacl["results"] if r["severity"] == "Warning"])
        if not warnings.empty:
            st.write("Warnings: entries that have only one kind of control.")
            st.dataframe(warnings, hide_index=True, width="stretch")


def view_questions():
    st.header("Competency questions")
    st.write("The 14 questions the graph is evaluated with, each run without and with reasoning. Snapshot-based questions use the saved Wikidata and DBpedia data.")
    data = json.loads(CQ_RESULTS.read_text(encoding="utf-8"))
    questions = data["questions"]
    names = [f"{q['id']}: {q['question']}" for q in questions]
    q = questions[names.index(st.selectbox("Question", names, key="question"))]
    st.caption(f"Type: {q['type']}. Needs: {q['needs']}")
    st.write(f"Expected: {q['expected']}")
    left, right = st.columns(2)
    for column, key, title in ((left, "without_reasoning", "Without reasoning"), (right, "with_reasoning", "With reasoning")):
        result = q[key]
        column.markdown(f"**{title}** ({len(result['rows'])} rows)")
        if result["rows"]:
            column.dataframe(pd.DataFrame(result["rows"], columns=result["variables"]), hide_index=True, width="stretch")
        else:
            column.info("No rows.")
    with st.expander("SPARQL query"):
        st.code((QUERIES / q["file"]).read_text(encoding="utf-8"), language="sparql")


@st.cache_resource
def get_graph():
    return load_graph()


def main():
    st.set_page_config(page_title="FMEA knowledge reuse for welding", layout="wide")
    st.title("FMEA knowledge reuse for welding")
    st.caption("Failure modes, causes and controls of past welding processes, combined with Wikidata and DBpedia. Every answer is traceable to its source row.")
    view = st.sidebar.radio("View", ["Plan a process", "Explore", "Competency questions"], key="view")
    graph = get_graph()
    if view == "Plan a process":
        view_plan(graph)
    elif view == "Explore":
        view_explore(graph)
    else:
        view_questions()


if st.runtime.exists():
    main()
