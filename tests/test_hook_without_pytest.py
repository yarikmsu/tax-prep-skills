"""The skill hook in a workspace that has only the runtime packages."""
import os
import shutil
import sys
import venv

import pytest

from tests.test_claude_hooks import SKILL_STAMP, _fake_venv, _run_skill_hook

pytestmark = [pytest.mark.skipif(shutil.which("jq") is None or os.name == "nt", reason="the hook needs bash and jq"), pytest.mark.slow]
SKILL = ".agents/skills/tax-setup/SKILL.md"


def test_a_venv_without_pytest_is_no_red_test(tmp_path):
    """`python -m pytest` ends with 1 when pytest is missing, the same code as a red test."""
    venv.create(tmp_path / ".venv", with_pip=False, symlinks=True)
    done = _run_skill_hook(tmp_path, str(tmp_path / SKILL))
    assert (done.returncode, done.stderr.strip()) == (0, "")
    assert not (tmp_path / SKILL_STAMP).exists(), "nothing was checked, so the change stays pending"


@pytest.mark.parametrize("lines", [
    ["E   ModuleNotFoundError: No module named pytest", "1 failed"],
    [f"{sys.executable}: No module named openpyxl"],
    ["1 failed"], []])
def test_any_other_failure_is_still_reported(tmp_path, lines):
    (tmp_path / ".claude").mkdir()
    _fake_venv(tmp_path, exit_code=1, lines=lines)
    done = _run_skill_hook(tmp_path, str(tmp_path / SKILL))
    assert done.returncode == 2 and "Skill invariants FAILED" in done.stderr
