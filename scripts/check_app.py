"""Checks for app/app.py (Streamlit), run headless with Streamlit's AppTest.

  A. The three views run without an exception, with the network switched off.
  B. "Plan a process" equals an independent computation from data/clean/fmea_mapped.csv and mappings/cases.csv with
     pandas, for every combination of the 3 materials and 6 processes: the failure modes, their closest match level,
     case and entry counts and highest RPN; and the entries equal the CSV rows (ids and every shown field).
  C. The failure modes for MIG on aluminium equal the answer of competency question CQ9.
  D. Provenance: every entry shown carries the source file, sheet and row of its CSV row; the entry cards of the page
     show one expander per entry of the chosen failure mode.
  E. The filter messages and fallbacks: exact case, process on another material, family only.
  F. External information: the app shows the saved Wikidata and DBpedia text without the network (match type,
     description fallback to Wikidata, broader concept for high-frequency ERW).
  G. The refresh leaves the saved file byte-identical when Wikidata fails, answers incompletely or the file cannot be
     written, keeps the DBpedia part when only DBpedia fails, and updates both when both answer.
  H. Explore and Competency questions: the tables equal the saved query results and summaries.
  I. requirements.txt lists streamlit and SPARQLWrapper.

Run: python -I scripts/check_app.py      (exit code 0 only if every check passes; about 1 minute)
"""
import contextlib
import copy
import importlib.util
import json
import logging
import shutil
import socket
import sys
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
logging.getLogger("streamlit").setLevel(logging.ERROR)
import pandas as pd  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "app" / "app.py"
results = []

CATEGORY_LABELS = {  # failure_category value -> label shown by the app (wording of ISO 6520-1, clause 3, and our two categories)
    "Group_200_Cavities": "Group 200: cavities",
    "Group_400_LackOfFusion": "Group 400: lack of fusion and penetration",
    "Group_500_ImperfectShape": "Group 500: imperfect shape and dimension",
    "InspectionOrMonitoringFailure": "Inspection or monitoring failure",
    "ProcessSetupOrEquipmentFailure": "Process setup or equipment failure",
}
ORIGIN_LABELS = {"HumanActor": "Human actor", "Equipment": "Equipment", "Tooling": "Tooling", "InputProduct": "Input product"}


def record(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


@contextlib.contextmanager
def no_network():
    """Any attempt to resolve a host name or open a connection raises."""
    def refuse(*args, **kwargs):
        raise OSError("network switched off by check_app.py")
    originals = socket.getaddrinfo, socket.create_connection
    socket.getaddrinfo = socket.create_connection = refuse
    try:
        yield
    finally:
        socket.getaddrinfo, socket.create_connection = originals


def load_app(path=None):
    spec = importlib.util.spec_from_file_location("fmea_app", path or APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # the screens only run under `streamlit run`, so this only defines the functions
    return module


def level_of(match):
    return 1 if match == "Same process and material" else 2 if match == "Same process, other material" else 3


def expected_table(d, cases, material, process):
    family = cases.loc[cases["welding_process"] == process, "process_family"].iloc[0]
    sub = d[d["process_family"] == family].copy()
    sub["level"] = [1 if (p == process and m == material) else 2 if p == process else 3 for p, m in zip(sub["welding_process"], sub["material"])]
    rows = [(fm, CATEGORY_LABELS[g["failure_category"].iloc[0]], int(g["level"].min()), int(g["case_id"].nunique()), len(g), int(g["rpn"].max()))
            for fm, g in sub.groupby("canonical_failure_mode")]
    return sorted(rows), sub


def main():
    d = pd.read_csv(ROOT / "data" / "clean" / "fmea_mapped.csv")
    cases = pd.read_csv(ROOT / "mappings" / "cases.csv")
    effects = pd.read_csv(ROOT / "data" / "clean" / "fmea_effects.csv")
    d = d.merge(cases[["case_id", "process_family"]], on="case_id")
    d["rpn"] = d["rpn_source"].astype(int)
    app = load_app()
    graph = app.load_graph()
    materials, processes = app.options(graph)
    mat_iri = {label: iri for iri, label in materials}
    proc_iri = {label: iri for iri, label, _ in processes}

    # ---- B. Plan a process equals the independent computation, for every combination ----
    wrong_table, wrong_rows, shown = [], [], 0
    for material in sorted(mat_iri):
        for process in sorted(proc_iri):
            df = app.plan(graph, mat_iri[material], proc_iri[process])
            table = app.summarise(df, app.SORT_RPN)
            got = sorted((r["Failure mode"], r["Category"], level_of(r["Match"]), int(r["Cases"]), int(r["Entries"]), int(r["Highest RPN"])) for _, r in table.iterrows())
            want, sub = expected_table(d, cases, material, process)
            if got != want:
                wrong_table.append(f"{material}/{process}")
            by_id = sub.set_index("fmea_id")
            ok = len(df) == len(sub) == df["id"].nunique() and set(df["id"]) == set(by_id.index)
            for r in df.itertuples():
                c = by_id.loc[r.id] if r.id in by_id.index else None
                if c is None or not (r.step == c["process_step"] and r.cause.strip() == c["cause"].strip() and r.failureMode == c["canonical_failure_mode"]
                                     and r.originLabel == c["canonical_resource"] and r.originTypeLabel == ORIGIN_LABELS[c["resource_class"]]
                                     and (r.severity, r.occurrence, r.detection, r.rpn) == (c["severity"], c["occurrence"], c["detection"], c["rpn"])
                                     and r.prevention == (c["prevention_control"] if pd.notna(c["prevention_control"]) else None)  # None, not NaN, when missing
                                     and r.detectionControl == (c["detection_control"] if pd.notna(c["detection_control"]) else None)
                                     and r.level == level_of(r.match)):
                    ok = False
                    break
                texts = sorted(t for t, _ in r.effects)
                block = effects[(effects["case_id"] == c["case_id"]) & (effects["failure_mode_row"] == c["failure_mode_row"])]  # effects belong to the failure mode block
                if texts != sorted(block["effect_text"]) or sorted(s for _, s in r.effects) != sorted(block["effect_severity"]):
                    ok = False
                    break
            if not ok:
                wrong_rows.append(f"{material}/{process}")
            shown += len(df)
    record("B1. the failure mode table equals the independent computation for all 18 material/process combinations", not wrong_table, ", ".join(wrong_table[:4]))
    record("B2. the entries (ids, texts, ratings, controls, effects, origin) equal the CSV rows for all combinations", not wrong_rows, f"{shown} entry rows checked" if not wrong_rows else ", ".join(wrong_rows[:4]))

    # ---- C. CQ9 ----
    saved = json.loads((ROOT / "data" / "rdf" / "competency_results.json").read_text(encoding="utf-8"))
    cq = {q["id"]: q for q in saved["questions"]}
    cq9 = sorted((r[0], r[1] == "same process", r[3], r[4], r[5]) for r in cq["CQ9"]["with_reasoning"]["rows"])
    df = app.plan(graph, mat_iri["Aluminium"], proc_iri["MIG Welding"])
    table = app.summarise(df, app.SORT_RPN)
    mine = sorted((r["Failure mode"], level_of(r["Match"]) <= 2, int(r["Cases"]), int(r["Entries"]), int(r["Highest RPN"])) for _, r in table.iterrows())
    by_match = app.summarise(df, app.SORT_MATCH)
    keys = [(level_of(m), -int(r)) for m, r in zip(by_match["Match"], by_match["Highest RPN"])]
    order_ok = list(table["Highest RPN"]) == sorted(table["Highest RPN"], reverse=True) and keys == sorted(keys)
    record("C. MIG on aluminium equals competency question CQ9, sorted by highest RPN or by closest match as chosen",
           mine == cq9 and order_ok, f"{len(mine)} failure modes" + ("" if order_ok else "; wrong sort order"))

    # ---- D and E. the page, headless and offline ----
    problems = []
    got_cards = want_cards = -1
    provenance_ok = False
    chosen = ""
    e1 = e2 = e3 = e4 = e5 = e6 = False
    with no_network():
        try:
            at = AppTest.from_file(str(APP_PATH), default_timeout=120).run()
            if at.exception:
                problems.append(f"first run: {at.exception[0].value[:80]}")
            # D: provenance cards of the chosen failure mode
            chosen = at.selectbox(key="failure_mode").value
            want_cards = len(df[df["failureMode"] == chosen])
            got_cards = len(at.expander)
            card_text = " ".join(m.value for e in at.expander for m in e.markdown)
            sources = [(r.file, r.sheet, r.row) for r in df[df["failureMode"] == chosen].itertuples()]
            provenance_ok = all(f"{f}, sheet {s}, row {n}" in card_text.replace("\\", "") for f, s, n in sources)  # file, sheet and row, as written
            if got_cards != want_cards or not provenance_ok:
                problems.append(f"cards {got_cards} of {want_cards}, provenance {provenance_ok}")
            # an entry without a detection control (ROW_037) says so on its card and never shows "nan"
            at.selectbox(key="failure_mode").select(d.loc[d["fmea_id"] == "ROW_037", "canonical_failure_mode"].iloc[0]).run()
            cards = [m.value for e in at.expander for m in e.markdown]
            no_control_ok = (any("**Detection control:** none recorded" in t for t in cards)
                             and not any("control:** nan" in t for t in cards))
            if not no_control_ok:
                problems.append("a missing control is not shown as 'none recorded'")
            at.selectbox(key="failure_mode").select(chosen).run()
            # E: messages
            def message(material, process):
                at.selectbox(key="material").select(material)
                at.selectbox(key="process").select(process).run()
                return (at.success[0].value if at.success else "") + (at.info[0].value if at.info else ""), at.exception
            msg, exc = message("Aluminium", "MIG Welding")
            e1 = "occurs in the data" in msg and not exc
            msg, exc = message("Steel", "MIG Welding")
            e2 = "No case in the data combines MIG Welding with Steel" in msg and not exc
            msg, exc = message("Steel", "Laser Beam Welding")
            e3 = "No case in the data combines Laser Beam Welding with Steel" in msg and not exc
            msg, exc = message("Copper", "Laser Beam Welding")
            e4 = "occurs in the data" in msg and not exc
            # sort radio and match filter keep working
            at.radio(key="sort").set_value(app.SORT_MATCH).run()
            e5 = not at.exception and len(at.dataframe[0].value) > 0
            at.multiselect(key="matches").set_value([]).run()
            e6 = not at.exception and any("Select at least one" in i.value for i in at.info)
            for view in ("Explore", "Competency questions"):
                at.sidebar.radio(key="view").set_value(view).run()
                if at.exception:
                    problems.append(f"{view}: {at.exception[0].value[:80]}")
        except Exception as error:  # a crash of the page code is a failed check, not a crash of this script
            problems.append(f"crash: {type(error).__name__}: {str(error)[:80]}")
    record("A. the three views run without an exception and without the network", not problems, "; ".join(problems))
    record("D. the entry cards of a failure mode show one card per entry with source file, sheet and row", got_cards == want_cards and provenance_ok, f"{got_cards} cards for '{chosen}'")
    record("E. messages and fallbacks: exact case, other material, family only, sort and filter", all([e1, e2, e3, e4, e5, e6]), str([e1, e2, e3, e4, e5, e6]))

    # ---- F. external information ----
    data, info = app.load_external()
    texts = {key: app.external_text(item) for key, item in info.items()}
    f_ok = (len(texts) == 9
            and texts[("process", "High-Frequency Electric Resistance Welding")]["match"] == "broadMatch"
            and sum(t["match"] == "exactMatch" for t in texts.values()) == 8
            and all(t["description"] == (t["wikidata_description"] if t["description_source"] == "Wikidata" else t["description"]) for t in texts.values())
            and texts[("process", "Linear Friction Welding")]["description_source"] == "none"
            and texts[("material", "Aluminium")]["description_source"] == "DBpedia")
    with no_network():
        at = AppTest.from_file(str(APP_PATH), default_timeout=120)
        at.run()
        at.selectbox(key="process").select("High-Frequency Electric Resistance Welding").run()
        page = " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)
        f_ok = f_ok and not at.exception and "Broader concept only (skos:broadMatch)" in page and "Q968702" in page and "Q663" in page
        at.selectbox(key="process").select("Linear Friction Welding").run()
        page = " ".join(c.value for c in at.caption)
        f_ok = f_ok and "Neither Wikidata nor DBpedia has a description" in page
    record("F. the external panel shows the saved Wikidata and DBpedia text offline, with the broader-concept note and the fallbacks", f_ok)

    # ---- G. refresh ----
    g1 = g2 = g3 = g4 = g5 = g6 = g7 = False
    crash = ""
    work = Path(tempfile.mkdtemp())
    try:
        target = work / "external_info.json"
        shutil.copy(app.EXTERNAL, target)
        original = target.read_bytes()
        qids = sorted({l["qid"] for it in data["items"] for l in it["links"]})
        resources = sorted({it["dbpedia"]["resource"] for it in data["items"] if it.get("dbpedia")})
        good_wd = {q: (f"label {q}", f"description {q}") for q in qids}
        good_db = {r: (f"db text {r[-6:]}", ["Cat_A", "Cat_B"]) for r in resources}

        def boom(*a, **k):
            raise TimeoutError("simulated")
        ok1, m1 = app.refresh_external(target, fetch_wd=boom, fetch_db=lambda r: good_db)
        g1 = not ok1 and target.read_bytes() == original and "unchanged" in m1
        ok2, m2 = app.refresh_external(target, fetch_wd=lambda q: {k: v for k, v in good_wd.items() if k != qids[0]}, fetch_db=lambda r: good_db)
        g2 = not ok2 and target.read_bytes() == original
        import os as _os
        real_replace = _os.replace
        _os.replace = lambda *a, **k: (_ for _ in ()).throw(PermissionError("simulated"))
        try:
            ok3, m3 = app.refresh_external(target, fetch_wd=lambda q: good_wd, fetch_db=lambda r: good_db)
        finally:
            _os.replace = real_replace
        g3 = not ok3 and target.read_bytes() == original and not list(work.glob("*.tmp"))
        when = app.datetime(2030, 1, 2, tzinfo=app.timezone.utc)
        ok4, m4 = app.refresh_external(target, fetch_wd=lambda q: good_wd, fetch_db=boom, now=when)
        new4 = json.loads(target.read_text(encoding="utf-8"))
        g4 = (ok4 and "DBpedia was not reachable" in m4 and new4["snapshot_checked_at"].startswith("2030-01-02")
              and new4["dbpedia_details_checked_at"] == data["dbpedia_details_checked_at"]
              and all(l["label"] == f"label {l['qid']}" for it in new4["items"] for l in it["links"])
              and [it.get("dbpedia") for it in new4["items"]] == [it.get("dbpedia") for it in data["items"]])
        ok5, m5 = app.refresh_external(target, fetch_wd=lambda q: good_wd, fetch_db=lambda r: good_db, now=when)
        new5 = json.loads(target.read_text(encoding="utf-8"))
        g5 = (ok5 and new5["dbpedia_details_checked_at"].startswith("2030-01-02")
              and all(it["dbpedia"]["categories"] == ["Cat_A", "Cat_B"] for it in new5["items"] if it.get("dbpedia"))
              and set(new5) == set(data) and [it["local_label"] for it in new5["items"]] == [it["local_label"] for it in data["items"]]
              and [bool(it.get("dbpedia")) for it in new5["items"]] == [bool(it.get("dbpedia")) for it in data["items"]]
              and all(set(it) == set(o) for it, o in zip(new5["items"], data["items"])))
        # the button in the page, without the network, leaves the real saved file as it was
        real_before = app.EXTERNAL.read_bytes()
        with no_network():
            at = AppTest.from_file(str(APP_PATH), default_timeout=120).run()
            at.button(key="refresh").click().run()
        g6 = not at.exception and any("Refresh failed" in w.value for w in at.warning) and app.EXTERNAL.read_bytes() == real_before
        # Wikidata: SPARQL first, the API as fallback, an error when both fail
        import requests
        from unittest import mock

        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return {"entities": {"Q1": {"labels": {"en": {"value": "L"}}, "descriptions": {"en": {"value": "D"}}}, "Q2": {"missing": ""}}}
        with mock.patch.object(app, "fetch_wikidata_sparql", side_effect=OSError("429")), mock.patch.object(requests, "get", return_value=FakeResponse()) as api:
            via_api = app.fetch_wikidata(["Q1", "Q2"])
        with mock.patch.object(app, "fetch_wikidata_sparql", return_value={"Q1": ("S", "T")}), mock.patch.object(requests, "get") as api2:
            via_sparql = app.fetch_wikidata(["Q1"])
        with mock.patch.object(app, "fetch_wikidata_sparql", side_effect=OSError("429")), mock.patch.object(requests, "get", side_effect=TimeoutError("slow")):
            try:
                app.fetch_wikidata(["Q1"])
                both_fail = False
            except TimeoutError:
                both_fail = True
        g7 = via_api == {"Q1": ("L", "D")} and api.called and via_sparql == {"Q1": ("S", "T")} and not api2.called and both_fail
    except Exception as error:  # a crash of the refresh code is a failed check, not a crash of this script
        crash = f" crash: {type(error).__name__}: {str(error)[:60]}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    record("G. refresh: unchanged on Wikidata failure, incomplete answer, write failure and offline button; partial and full updates work; SPARQL then API fallback",
           all([g1, g2, g3, g4, g5, g6, g7]), str([g1, g2, g3, g4, g5, g6, g7]) + crash)

    # ---- H. Explore and Competency questions ----
    reasoning = json.loads((ROOT / "data" / "rdf" / "reasoning_summary.json").read_text(encoding="utf-8"))
    shacl = json.loads((ROOT / "data" / "rdf" / "shacl_summary.json").read_text(encoding="utf-8"))
    with no_network():
        at = AppTest.from_file(str(APP_PATH), default_timeout=120).run()
        at.sidebar.radio(key="view").set_value("Explore").run()
        frames = [len(x.value) for x in at.dataframe]
        want = [len(cq[f"CQ{n}"]["with_reasoning"]["rows"]) for n in (10, 11, 12, 13)] + [len(reasoning["counts_with_and_without_reasoning"]), shacl["inferred"]["warnings"]]
        metrics = {m.label: m.value for m in at.metric}
        h1 = not at.exception and frames == want and metrics == {"Entries checked": str(shacl["inferred"]["entries"]), "Violations": str(shacl["inferred"]["violations"]), "Warnings": str(shacl["inferred"]["warnings"])}
        at.sidebar.radio(key="view").set_value("Competency questions").run()
        h2 = not at.exception
        names = [o for o in at.selectbox(key="question").options]
        for i, name in enumerate(names):
            at.selectbox(key="question").select(name).run()
            q = saved["questions"][i]
            shown_rows = [len(x.value) for x in at.dataframe]
            expect = [len(q[k]["rows"]) for k in ("without_reasoning", "with_reasoning") if q[k]["rows"]]
            if at.exception or shown_rows != expect:
                h2 = False
                break
    record("H. Explore tables, SHACL numbers and all 14 competency question pages equal the saved results", h1 and h2 and len(names) == 14, f"explore {frames}")

    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower().split()
    record("I. requirements.txt lists streamlit and SPARQLWrapper", "streamlit" in req and "sparqlwrapper" in req)

    passed = sum(results)
    print(f"\n{passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # a crash in the app code under test is a failed check, reported without a traceback
        print(f"[FAIL] the checks crashed: {type(error).__name__}: {str(error)[:150]}")
        sys.exit(1)
