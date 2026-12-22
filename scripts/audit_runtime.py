#!/usr/bin/env python3
"""Audit requirements.txt, accepting an advisory only while it has no fix.

`pip-audit --ignore-vuln` hides an advisory for good: a fixed release would come
out and nothing would say so. This reads pip-audit's own report instead, so an
accepted advisory fails again the day a fixed version is listed, and an
acceptance covers one version of one package only. Rules: docs/contributing/ci-and-locks.md.
"""
import json
import subprocess
import sys
import urllib.request

LOCK = "requirements.txt"
# (package, version) -> the flaw's CVE and GHSA ids, and why it cannot be reached.
ACCEPTED = {
    ("pillow", "13.0.0"): (
        {"CVE-2026-137940", "GHSA-rr9w-vmjp-9cg9"},
        "crash in ImageMath integer division; nothing here or in the lock calls ImageMath"),
}


def pypi_records(name: str, version: str) -> list[dict]:
    """PyPI's own advisory records for one release, the source pip-audit reads."""
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
        return json.load(response)["vulnerabilities"]


def failures(report: dict) -> list[str]:
    """Every reason the audit fails, empty when it passes."""
    dependencies = report["dependencies"]
    if not dependencies:
        return ["pip-audit reported no packages, so nothing was audited"]
    bad = []
    for package in dependencies:
        if "skip_reason" in package:
            bad.append(f"{package['name']} was not audited: {package['skip_reason']}")
            continue
        for advisory in package["vulns"]:
            # pip-audit leads with a PYSEC id once one is published and moves the
            # CVE to the aliases, so the lead id alone would stop matching.
            ids = [advisory["id"], *advisory["aliases"]]
            # Every id but PyPI's own, so one record covering a second flaw still fails.
            named = {name for name in ids if not name.startswith("PYSEC-")}
            known, _ = ACCEPTED.get((package["name"], package["version"]), (set(), ""))
            accepted = named and named <= known
            fixes = set(advisory["fix_versions"])
            if accepted:
                # pip-audit merges the records of one flaw and keeps the fixes of
                # the first alone, so an acceptance reads every record itself,
                # under each id it accepted: the two lists may name different ones.
                fixes.update(fix for record in pypi_records(package["name"], package["version"])
                             if record.get("withdrawn") is None and {record["id"], *record["aliases"]} & (known | set(ids))
                             for fix in record["fixed_in"])
            fixed = ", ".join(sorted(fixes))
            if not accepted or fixed:
                bad.append(f"{package['name']} {package['version']} {ids[0]}: "
                           + (f"fixed in {fixed}" if fixed else "no fixed release"))
    return bad


def main() -> int:
    run = subprocess.run(["pip-audit", "-r", LOCK, "-f", "json"], capture_output=True, text=True)
    try:
        # 0 is clean and 1 is "advisories found"; anything else never finished.
        bad = failures(json.loads(run.stdout)) if run.returncode in (0, 1) else ["pip-audit failed"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        bad = [f"unreadable advisory data: {type(exc).__name__}: {exc}"]
    if bad:
        print(run.stderr.strip(), *bad, sep="\n", file=sys.stderr)
        return 1
    print(f"{LOCK}: no advisory outside this accepted list:")
    for key, (known, reason) in ACCEPTED.items():
        print(f"  {' '.join(key)} {' '.join(sorted(known))} ({reason})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
