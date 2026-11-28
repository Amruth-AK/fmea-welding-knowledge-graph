"""Run the whole pipeline from the raw workbooks to the inferred graph, then every check.

Build steps (each rewrites its outputs):
  parse_fmea -> apply_mappings -> build_external_info -> convert_to_rdf -> reason
Check steps (read-only):
  check_parser, check_mappings, check_ontology, check_rdf, check_reasoning,
  check_external_links (offline; with --live it also compares the links with live Wikidata)

The run stops at the first step that fails and prints that step's output. It needs no network by default.
Validation steps (validate.py, check_shapes.py) are included when those scripts are present.
The live public-KG snapshot is refreshed separately:
  python -I scripts/kg_coverage.py && python -I scripts/kg_coverage.py --details && python -I scripts/build_external_info.py

Usage: python -I scripts/run_all.py [--build-only | --checks-only] [--live]
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

BUILD = [
    ("parse the xlsx files", "parse_fmea.py", []),
    ("apply the mapping tables", "apply_mappings.py", []),
    ("build the offline external info", "build_external_info.py", []),
    ("convert to RDF", "convert_to_rdf.py", []),
    ("reason (OWL-RL)", "reason.py", []),
    ("validate (SHACL)", "validate.py", []),
]
CHECKS = [
    ("check parser output", "check_parser.py", []),
    ("check mapping tables", "check_mappings.py", []),
    ("check ontology", "check_ontology.py", []),
    ("check RDF conversion", "check_rdf.py", []),
    ("check reasoning", "check_reasoning.py", []),
    ("check SHACL shapes", "check_shapes.py", []),
]
OPTIONAL = {"validate.py", "check_shapes.py"}  # validation steps, run only when the scripts are present


def run_step(name, script, args):
    start = time.time()
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / script), *args], cwd=ROOT, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    seconds = time.time() - start
    lines = [l for l in (proc.stdout + proc.stderr).splitlines() if l.strip()]
    passed = next((l.strip() for l in reversed(lines) if re.search(r"\d+/\d+ checks passed", l)), None)
    note = passed or (lines[0].strip() if lines else "")
    return proc.returncode, seconds, note[:110], proc.stdout + proc.stderr


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--build-only", action="store_true", help="only the build steps")
    group.add_argument("--checks-only", action="store_true", help="only the check steps")
    ap.add_argument("--live", action="store_true", help="also compare the Wikidata links with live Wikidata (needs the network)")
    args = ap.parse_args(argv)

    steps = ([] if args.checks_only else BUILD) + ([] if args.build_only else CHECKS)
    if not args.build_only:
        steps.append(("check external links" + (" (live)" if args.live else " (offline)"), "check_external_links.py", [] if args.live else ["--offline"]))
    steps = [s for s in steps if s[1] not in OPTIONAL or (SCRIPTS / s[1]).is_file()]
    total = time.time()
    for i, (name, script, extra) in enumerate(steps, 1):
        code, seconds, note, output = run_step(name, script, extra)
        status = "ok  " if code == 0 else "FAIL"
        print(f"[{status}] {i:2}/{len(steps)} {name:34} {seconds:6.1f} s  {note}", flush=True)
        if code != 0:
            print(f"\n{script} exited with {code}. Its output:\n", file=sys.stderr)
            print("\n".join(output.splitlines()[-60:]), file=sys.stderr)
            return 1
    print(f"\nAll {len(steps)} steps passed in {time.time() - total:.0f} s.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
