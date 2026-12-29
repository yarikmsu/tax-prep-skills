"""docs/QUICKSTART.md is a new reader's first run, so its commands run here as printed."""
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
# A command block that calls the engine, and the next fenced block: what the page says it prints.
_STEP = re.compile(r"```bash\n(sh agents/lib/run\.sh -m agents\.lib\.(\w+).*?)```.*?```\n(.*?)```", re.S)
PAGE = (REPO / "docs" / "QUICKSTART.md").read_text()
STEPS = {name: (command, printed) for command, name, printed in _STEP.findall(PAGE)}


def test_the_page_still_shows_both_steps():
    assert set(STEPS) == {"projection", "loss_harvest"}
    # Each engine command on the page is one of them, and each shows what it prints.
    assert len(re.findall(r"-m\s+agents\.lib\.", PAGE)) == 2
    assert all(printed.strip() for _, printed in STEPS.values())


@pytest.mark.parametrize("name", sorted(STEPS))
def test_the_command_prints_what_the_page_shows(name):
    command, printed = STEPS[name]
    run = subprocess.run(["sh", "-c", command], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    lines = iter(run.stdout.splitlines())
    # In order, with other lines of the longer report allowed between them.
    missing = [shown for shown in filter(None, printed.splitlines()) if shown not in lines]
    assert not missing, missing
