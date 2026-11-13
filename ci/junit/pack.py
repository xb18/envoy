#!/usr/bin/env python3
"""Pack the JUnit XML that collect.py collected as it is kept in the bucket.

Each run, `<in>/<workflow>/<run id>/` with its run.json and the XML of its jobs, becomes, under
`<out>/<day the run was created>/`:

- `<run id>.tar.gz`, of the run's directory, if any XML was collected for it.
- `<run id>.json`, its run.json, which says that the run was collected, whether or not any tests
  were executed in it. A run that could not all be looked at is `<run id>.partial.json` instead,
  so that it is collected again.

The JSON has what the XML says, in brief, for what shows it to read without the archive: how
many targets were tested and their cases, and which targets failed, and which were flaky, failing
and then passing when Bazel tried them again. A target that Bazel ran more than once has XML for
each attempt.

The JSON is for finding runs without opening their archives, and is to be uploaded after them,
as it is what says that a run is there.
"""

import argparse
import json
import os
import re
import sys
import tarfile
import xml.etree.ElementTree as ET

# How many failed or flaky targets are listed for a run, at most, and how much of a message.
MAX_LISTED = 200
MAX_MESSAGE = 300
# How many of a target's failed cases are named.
MAX_CASES = 10


def attempt(path):
    # (target, whether it passed, its failed cases, the first failure's message, cases, seconds)
    # for the XML of one attempt at a target.
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as e:
        print(f"{path}: not read ({e})")
        return None
    target = ""
    for prop in root.iter("property"):
        if prop.get("name") == "dd_tags[envoy.target]":
            target = prop.get("value", "")
            break
    cases = failed = 0
    names, message, seconds = [], "", 0.0
    for case in root.iter("testcase"):
        cases += 1
        try:
            seconds += float(case.get("time") or 0)
        except ValueError:
            pass
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        if bad is not None:
            failed += 1
            name = ".".join(part for part in (case.get("classname"), case.get("name")) if part)
            if len(names) < MAX_CASES:
                names.append(name)
            if not message:
                message = (bad.get("message") or bad.text or "").strip()[:MAX_MESSAGE]
    return target, failed == 0, names, message, cases, seconds


def summarise(src, meta):
    # The tests of a run, in brief, from the XML of its jobs.
    targets = {}
    for job in sorted(meta.get("jobs", {})):
        job_dir = os.path.join(src, job)
        for top, _, names in os.walk(job_dir):
            for name in sorted(names):
                if not name.endswith(".xml"):
                    continue
                result = attempt(os.path.join(top, name))
                if not result or not result[0]:
                    continue
                targets.setdefault((job, result[0]), []).append(result)
    summary = {"targets": len(targets), "cases": 0, "seconds": 0.0, "failed": 0, "flaky": 0}
    failed, flaky = [], []
    for (job, target), attempts in sorted(targets.items()):
        passed = [a for a in attempts if a[1]]
        summary["cases"] += max(a[4] for a in attempts)
        summary["seconds"] += sum(a[5] for a in attempts)
        if len(passed) == len(attempts):
            continue
        bad = next(a for a in attempts if not a[1])
        entry = {
            "target": target,
            "job": meta["jobs"][job].get("leg", job),
            "attempts": len(attempts),
            "cases": bad[2],
            "message": bad[3],
        }
        if passed:
            summary["flaky"] += 1
            flaky.append(entry)
        else:
            summary["failed"] += 1
            failed.append(entry)
    summary["seconds"] = round(summary["seconds"], 1)
    return summary, failed[:MAX_LISTED], flaky[:MAX_LISTED]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--junit-dir", default="junit")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    runs = archives = 0
    for workflow in sorted(os.listdir(args.junit_dir)) if os.path.isdir(args.junit_dir) else []:
        for run_id in sorted(os.listdir(os.path.join(args.junit_dir, workflow))):
            src = os.path.join(args.junit_dir, workflow, run_id)
            try:
                with open(os.path.join(src, "run.json")) as f:
                    meta = json.load(f)
            except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError) as e:
                print(f"{src}: no run.json ({e})")
                continue
            day = (meta.get("created_at") or "")[:10]
            if not run_id.isdigit() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                print(f"{src}: unexpected run ({run_id}, created {day!r})")
                continue
            dest = os.path.join(args.out, day)
            os.makedirs(dest, exist_ok=True)
            if any(name.endswith(".xml") for _, _, names in os.walk(src) for name in names):
                with tarfile.open(os.path.join(dest, f"{run_id}.tar.gz"), "w:gz") as tar:
                    tar.add(src, arcname=run_id)
                archives += 1
                meta["tests"], meta["failed"], meta["flaky"] = summarise(src, meta)
            name = f"{run_id}.partial.json" if meta.get("incomplete") else f"{run_id}.json"
            with open(os.path.join(dest, name), "w") as f:
                json.dump(meta, f)
            runs += 1
    print(f"{runs} runs, {archives} with XML")


if __name__ == "__main__":
    sys.exit(main())
