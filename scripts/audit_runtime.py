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
        release = (package["name"], package["version"])
        known, _ = ACCEPTED.get(release, (set(), ""))
        found = [(vuln["id"], vuln["aliases"], vuln["fix_versions"]) for vuln in package["vulns"]]
        if known:
            # pip-audit merges the records of one flaw and can drop a fix or an
            # id, or miss the flaw, so each record PyPI has not withdrawn must
            # pass as well.
            found += [(record["id"], record["aliases"], record["fixed_in"])
                      for record in pypi_records(*release) if record.get("withdrawn") is None]
        for lead, aliases, fixes in found:
            # PyPI's own id says nothing of which flaw it is; any other must be accepted.
            named = {name for name in (lead, *aliases) if not name.startswith("PYSEC-")}
            if fixes or not named or not named <= known:
                bad.append(f"{' '.join(release)} {lead}: "
                           + (f"fixed in {', '.join(sorted(fixes))}" if fixes else "no fixed release"))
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
