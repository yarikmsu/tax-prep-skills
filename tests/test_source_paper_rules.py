"""Claude Code may not open a source paper directly: only the masked reader hides a Social Security number."""
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DENY = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8")).get("permissions", {}).get("deny", [])


@pytest.mark.parametrize("folder", ["documents/**/", "archive/*/documents/**/"])
@pytest.mark.parametrize("kind", ["pdf", "csv", "xlsx", "xls", "png", "jpg", "jpeg", "heic", "tif", "tiff", "webp", "txt"])
def test_a_paper_is_not_read_directly(folder, kind):
    """A leading slash is the project folder, so the rule holds after a `cd` too."""
    assert f"Read(/{folder}*.{kind})" in DENY


@pytest.mark.parametrize("kind", ["pdf", "csv", "xlsx"])
def test_the_software_return_beside_the_folder_is_not_read_directly(kind):
    assert f"Read(/*.{kind})" in DENY


def test_the_paystub_manifest_can_still_be_written():
    """A Read rule refuses Write too. /tax-project writes documents/paystub_manifest.json."""
    assert DENY and all(rule.startswith("Read(/") and not rule.endswith(("*)", "/)", ".json)")) for rule in DENY)
