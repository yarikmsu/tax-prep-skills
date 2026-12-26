"""An agent that meets a document before /tax-parse must be told of the reader that masks a Social Security number, and gets long papers whole."""

import csv
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib import review_findings
from evals import software_returns
from evals.households import CASES

REPO = Path(__file__).resolve().parents[1]
READER = "sh agents/lib/run.sh agents/lib/parse_utils.py extract"
NUMBER = "-".join(("123", "45", "8890"))


@pytest.mark.parametrize(("name", "before"), [
    ("AGENTS.md", "## 2. "),
    ("docs/START-HERE.md", "## What to type"),
    (".agents/skills/tax-setup/SKILL.md", "### 1. "),
    (".agents/skills/tax-project/SKILL.md", "2. **Load or create"),
])
def test_the_masked_reader_is_named_before_the_first_document_is_read(name, before):
    """In December no step uses /tax-parse, the one skill that named it: 2 of 4 agents printed a pay stub with the full number."""
    start, found, _ = (REPO / name).read_text(encoding="utf-8").partition(before)
    assert found, f"{name} has no {before!r}"
    assert READER in " ".join(start.split())


def test_the_command_that_is_named_masks_a_pay_stub(tmp_path):
    from reportlab.pdfgen import canvas
    documents = tmp_path / "documents"
    documents.mkdir()
    page = canvas.Canvas(str(documents / "stub.pdf"))
    for row, line in enumerate(("Harbor Design LLC - payroll", f"SSN: {NUMBER}", "Gross Pay 3,500.00 80,500.00")):
        page.drawString(40, 700 - 20 * row, line)
    page.save()
    said = subprocess.run([sys.executable, "agents/lib/parse_utils.py", "--workspace", str(tmp_path), "extract", "documents/stub.pdf"],
                          cwd=REPO, capture_output=True, encoding="utf-8", check=True).stdout
    assert "80,500.00" in said and "8890" in said and NUMBER not in said


def test_a_long_broker_statement_is_given_whole(tmp_path, capsys):
    """1,500 sales, and the total of the wash sales only behind the last one, as robo-advisers print it."""
    CASES["investor"].build(tmp_path)
    with open(tmp_path / "documents" / "Northgate_sales.csv", "w", newline="", encoding="utf-8") as file:
        rows = csv.writer(file)
        rows.writerows([f"{n}.125 ALPHA HOLDINGS CORP", "2025-01-15", "2025-06-10", "1,234.56", "1,200.00", "0.00", "34.56"] for n in range(1500))
        rows.writerow(["Total of this part", "", "", "1,851,840.00", "1,803,400.00", "3,400.00", "51,840.00"])
    software_returns.write_software_return(tmp_path / "return.pdf", "investor", False)
    assert review_findings._main(["--workspace", str(tmp_path), "papers", "--software", "return.pdf"]) == 0
    assert "Too long" not in capsys.readouterr().out
    papers = (tmp_path / "reviews" / "2025-software-check-papers.md").read_text(encoding="utf-8")
    assert "1,851,840.00" in papers and review_findings._CUT not in papers
