#!/usr/bin/env python3
"""Audit requirements.txt, accepting an advisory only while it has no fix.

`pip-audit --ignore-vuln` hides an advisory for good: a fixed release would come
out and nothing would say so. This reads pip-audit's own report instead, so an
accepted advisory fails again the day a fixed version is listed, and an
acceptance covers one version of one package only. Rules: docs/contributing/ci-and-locks.md.
"""
import json
import re
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

LOCK = "requirements.txt"
# A pin's name, with any extras (`name[extra]==1.0`) left out as pip-audit does, and its version.
PIN = re.compile(r"([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?==([^\s;\\]+)")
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


def listed(value: object, kind: type) -> list:
    """The value, if it is a list of that kind: null or {} would read as "nothing found"."""
    if not isinstance(value, list) or not all(isinstance(item, kind) for item in value):
        raise TypeError(f"advisory data holds {value!r} where a list of {kind.__name__} belongs")
    return value


def withdrawn(record: dict) -> bool:
    """Whether PyPI has withdrawn the record; a date that cannot be read raises."""
    when = record.get("withdrawn")
    return when is not None and datetime.fromisoformat(when) <= datetime.now(UTC)


def unsound(report: dict, status: int, lock: str) -> list[str]:
    """Why the report cannot be believed, whatever it says of any package.

    Accepting an advisory means passing where pip-audit exited 1, so its
    status no longer speaks for the audit and the report has to.
    """
    dependencies = report["dependencies"]
    # Hashes and comments are indented or start with "#"; every other line is a pin.
    lines = [line for line in lock.splitlines() if line[:1] not in ("", "#", " ", "\t")]
    read = [PIN.match(line) for line in lines]
    pins = {pin.groups() for pin in read if pin}
    differ = pins ^ {(package["name"], package.get("version")) for package in dependencies}
    bad = [f"the report and {LOCK} differ on {name}" for name in sorted({name for name, _ in differ})]
    bad += [f"{LOCK} has a line that is not a pin: {line}" for line, pin in zip(lines, read) if not pin]
    if not pins:
        bad.append(f"no pin was read from {LOCK}")
    # 0 is clean and 1 is "advisories found"; anything else never finished.
    if status != int(any(package.get("vulns") for package in dependencies)):
        bad.append(f"pip-audit exited {status}, which its report does not explain")
    return bad


def failures(report: dict) -> list[str]:
    """Every advisory or unaudited package that fails the audit."""
    bad = []
    for package in report["dependencies"]:
        if "skip_reason" in package:
            bad.append(f"{package['name']} was not audited: {package['skip_reason']}")
            continue
        release = (package["name"], package["version"])
        known, _ = ACCEPTED.get(release, (set(), ""))
        found = [(vuln["id"], vuln["aliases"], vuln["fix_versions"]) for vuln in listed(package["vulns"], dict)]
        if known:
            # pip-audit merges the records of one flaw and can drop a fix or an
            # id, or miss the flaw, so each record PyPI has not withdrawn must
            # pass as well.
            found += [(record["id"], record["aliases"], record["fixed_in"])
                      for record in listed(pypi_records(*release), dict) if not withdrawn(record)]
        for lead, aliases, fixes in found:
            # PyPI's own id says nothing of which flaw it is; any other must be accepted.
            named = {name for name in listed([lead], str) + listed(aliases, str) if not name.startswith("PYSEC-")}
            if listed(fixes, str) or not named or not named <= known:
                bad.append(f"{' '.join(release)} {lead}: "
                           + (f"fixed in {', '.join(sorted(fixes))}" if fixes else "no fixed release"))
    return bad


def main() -> int:
    run = subprocess.run(["pip-audit", "-r", LOCK, "-f", "json"], capture_output=True, text=True)
    try:
        report = json.loads(run.stdout)
        bad = unsound(report, run.returncode, Path(LOCK).read_text(encoding="utf-8")) + failures(report)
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
