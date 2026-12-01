import pdfplumber

from agents.lib import parse_utils, secure_fs
from scripts.bench_masking import dense_page, ordinary_table


def test_ordinary_table_reuses_identifier_label_checks(monkeypatch):
    rows = ordinary_table(200)
    original = secure_fs._is_id_label_cell
    label_calls = 0

    def count(cell):
        nonlocal label_calls
        label_calls += 1
        return original(cell)

    monkeypatch.setattr(secure_fs, "_is_id_label_cell", count)
    assert secure_fs.mask_table(rows) == rows
    # The parent made 4,206 checks over 1,206 cells. Allow one per cell
    # and one joined-caption check per adjacent row pair in the three
    # digit-free columns (Description, Category and Note).
    assert label_calls <= sum(map(len, rows)) + 3 * (len(rows) - 1)


def test_dense_page_bounds_glyphs_in_overlay_probes(tmp_path, monkeypatch):
    path = dense_page(tmp_path / "dense.pdf")
    with pdfplumber.open(path) as source:
        page_glyphs = len(source.pages[0].chars)
    original = parse_utils._overlaid_digits
    overlay_glyphs = 0

    def count(chars, *args, **kwargs):
        nonlocal overlay_glyphs
        overlay_glyphs += len(chars)
        return original(chars, *args, **kwargs)

    monkeypatch.setattr(parse_utils, "_overlaid_digits", count)
    result = parse_utils.extract_pdf_text(str(path), workspace=str(tmp_path))
    assert result[0].count("Interest") == 48
    # The parent visited every glyph 29 times on this page.
    assert overlay_glyphs <= 2 * page_glyphs
