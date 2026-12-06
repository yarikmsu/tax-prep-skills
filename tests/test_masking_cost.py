import pdfplumber

from agents.lib import parse_utils, secure_fs
from scripts.bench_masking import dense_page, ordinary_table, statement_page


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


def test_statement_with_one_font_skips_font_resource_replay(tmp_path, monkeypatch):
    path = statement_page(tmp_path / "statement.pdf")
    original = parse_utils._font_resource_chars
    replays = 0

    def count(page, tick):
        nonlocal replays
        replays += 1
        return original(page, tick)

    monkeypatch.setattr(parse_utils, "_font_resource_chars", count)
    result = parse_utils.extract_pdf_text(str(path), workspace=str(tmp_path))
    assert result[0].count("Interest") == 40
    assert replays == 0


def test_page_with_distinct_font_names_skips_font_resource_replay(tmp_path, monkeypatch):
    from pdfminer.pdffont import PDFSimpleFont, PDFUnicodeNotDefined
    from reportlab.pdfgen.canvas import Canvas

    path = tmp_path / "distinct.pdf"
    canvas = Canvas(str(path))
    canvas.setFont("Helvetica", 9)
    canvas.drawString(36, 700, "A-")
    canvas.setFont("Courier", 9)
    canvas.drawString(36, 680, "Readable")
    canvas.save()
    decode = PDFSimpleFont.to_unichr

    def unmap_hyphen(font, cid):
        if cid == ord("-"):
            raise PDFUnicodeNotDefined(None, cid)
        return decode(font, cid)

    monkeypatch.setattr(PDFSimpleFont, "to_unichr", unmap_hyphen)
    with pdfplumber.open(path) as source:
        chars = source.pages[0].chars
        assert len({char["fontname"] for char in chars}) == 2
        assert any(char["text"].startswith("(cid:") for char in chars)

    def unexpected_replay(page, tick):
        raise AssertionError("Distinct fonts should use the existing layout")

    monkeypatch.setattr(parse_utils, "_font_resource_chars", unexpected_replay)
    assert "Readable" in parse_utils.extract_pdf_text(str(path), workspace=str(tmp_path))[0]
