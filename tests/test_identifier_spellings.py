"""AA102: source-preserving recognition of extracted identifier variants."""
import csv
from pathlib import Path
import re

import pytest

from agents.lib import parse_utils as P
from agents.lib.secure_fs import (
    identifier_spans, mask_row_runs, mask_runs, mask_ssn, mask_table, names_an_identifier, redact, split_spans)
from tests.test_parse_utils import LAST4, MASKED, ROUTING, _ssn, _workbook
from tests.test_typographic_identifiers import _pdf, _read


NEW_MARKS = ("\u2500", "\u2501", "\u2550", "\u30fc", "\u23af", "\u058a", "\u2e3a", "--", "(cid:17)")
INVISIBLE = ("\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u200e", "\u202a", "\u2066", "\u034f", "\ufe0f")
MORE_INVISIBLE = ("\x00", "\u0332", "\u115f", "\u1160", "\u17b4", "\u17b5", "\u3164", "\uffa0")


def _wide(text):
    return text.translate(str.maketrans("0123456789", "０１２３４５６７８９"))


def _comb(mark="-"):
    return (" " + mark + " ").join(" ".join(part) for part in ("000", "00", LAST4))


VALUES = [_comb(), *(_ssn(mark) for mark in NEW_MARKS),
          *(char.join(_ssn("-")) for char in INVISIBLE),
          _wide(_ssn("-")), _wide(_ssn("")), _wide(_comb()),
          _ssn("\uff0e"), _ssn("\uff0f"), *(char.join(_ssn("-")) for char in MORE_INVISIBLE),
          "(cid:3)".join(_ssn("")), _comb().replace(" ", "(cid:3)")]


@pytest.mark.parametrize("value", VALUES, ids=[f"variant-{i}" for i in range(len(VALUES))])
@pytest.mark.parametrize("runs", [None, ()])
def test_text_and_table_boundaries_mask_variants(value, runs):
    for prefix in ("SSN: ", "SSN\n", "Your social security number"):
        assert mask_ssn(prefix + value, runs) == prefix + MASKED
    assert mask_table([["SSN", value]], runs) == [["SSN", MASKED]]
    assert mask_table([["SSN"], [value]], runs) == [["SSN"], [MASKED]]
    assert mask_runs(value, {_ssn("")}) == MASKED
    assert names_an_identifier(value + ".csv")
    assert redact("documents/" + value + ".csv") == "documents/[REDACTED].csv"


def test_glued_ascii_label_uses_source_spans_without_an_unrelated_dash():
    text = f"Your social security number{_ssn('-')} / {' '.join('000' + '33' + '4444')}"
    assert mask_ssn(text) == "Your social security numberXXX-XX-" + LAST4 + " / XXX-XX-4444"


@pytest.mark.parametrize("value", VALUES, ids=[f"variant-{i}" for i in range(len(VALUES))])
def test_new_spellings_cannot_withdraw_an_existing_labels_reach(value):
    assert mask_ssn(f"SSN {value}\n{_ssn('')}").endswith("\n" + MASKED)


@pytest.mark.parametrize("value", [_comb(), _wide(_comb()), _ssn("(cid:17)")])
def test_positional_evidence_masks_variants_across_table_cells(value):
    cells = value.split(" ") if " " in value else [value[:3], value[3:]]
    result = mask_row_runs(cells, {_ssn("")})
    # The row keeps cell boundaries; its first five actual digits are gone.
    assert result != cells
    assert "000" not in " ".join(result)
    assert mask_table([["SSN", value]], {_ssn("")}) == [["SSN", MASKED]]


@pytest.mark.parametrize("value", [_comb(), _wide(_comb()), _ssn("(cid:17)")])
def test_source_offsets_after_normalization_do_not_touch_neighbouring_values(value):
    text = f"Café \u200e SSN: {value}; Wages 850.00; Routing {ROUTING}; ＡＢＣ １２３.４５"
    assert mask_ssn(text) == text.replace(value, MASKED)


def test_nine_digits_in_a_glyph_token_are_no_glyph_and_stay_text():
    """A glyph number fits 16 bits. Longer, it reads as the text it is."""
    token = "(cid:" + _ssn("") + ")"
    assert names_an_identifier(token + ".csv")
    assert _ssn("") not in redact(token)
    expected = "(cid:" + MASKED + ")"
    assert mask_ssn("SSN " + token) == "SSN " + expected
    assert mask_table([["SSN", token]]) == [["SSN", expected]]
    assert mask_table([["SSN", token + "; Reference " + _ssn("-")]], ()) == [
        ["SSN", expected + "; Reference " + MASKED]]
    assert mask_runs(token, {_ssn("")}) == expected


@pytest.mark.parametrize("text", ["Wages(cid:1)850(cid:1)00(cid:1)2025(cid:1)Box",
                                  "Rent(cid:1)$1,250(cid:1)00(cid:1)2025", _ssn("(cid:17)")])
def test_an_unmapped_glyph_needs_a_label(text):
    """As often the page's own space as a mark, so it reads as a mark set apart."""
    assert mask_ssn(text) == text
    assert mask_table([[text]]) == [[text]]


def test_an_unmapped_glyph_masks_with_a_label_or_a_known_run():
    value = _ssn("(cid:17)")
    assert mask_ssn("SSN: " + value) == "SSN: " + MASKED
    assert mask_runs("Box " + value, {_ssn("")}) == "Box " + MASKED


def test_a_missing_glyph_keeps_the_earlier_wrapped_separator_reading():
    value = _ssn("(cid:17)\n")
    tail = " Wages 850.00"
    expected = MASKED + "\n\n" + tail
    assert mask_ssn("SSN: " + value + tail) == "SSN: " + expected
    assert mask_runs(value + tail, {_ssn("")}) == expected
    assert redact(value + tail) == "[REDACTED]" + tail
    assert names_an_identifier(value + ".csv")


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables", "extract_csv", "extract_excel"])
def test_literal_cid_tokens_do_not_return_nine_digits(tmp_path, variant_font, route):
    token = "(cid:" + _ssn("") + ")"
    rows = [["SSN", token], ["Wages", "850.00"]]
    if route == "extract_csv":
        path = tmp_path / "literal.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)
    elif route == "extract_excel":
        path = _workbook(tmp_path / "literal.xlsx", rows=rows)
    else:
        path = _pdf(tmp_path / "literal.pdf", rows, variant_font)
    out = _read(route, path, tmp_path)
    assert _ssn("") not in out and MASKED in out
    assert "850.00" in out


@pytest.mark.parametrize("value", [_comb(), _wide(ROUTING), "\u200b".join(ROUTING)])
def test_unlabelled_spaced_and_bare_numbers_keep_their_original_text(value):
    text = f"Routing {value}; Wages 850.00; Date 01--31--2026"
    assert mask_ssn(text) == text
    assert mask_table([[text]]) == [[text]]


WRAPPED = [_ssn("-\n"), "000\n00\n" + LAST4, "\n".join(_ssn("")),
           "0 0 0 -\n0 0 -\n" + " ".join(LAST4)]


@pytest.mark.parametrize("value", WRAPPED, ids=[f"wrapped-{i}" for i in range(len(WRAPPED))])
def test_wrapped_values_mask_without_changing_page_row_count(value):
    text = "SSN: " + value + "\nWages 850.00"
    out = mask_ssn(text)
    assert MASKED in out and out.count("\n") == text.count("\n")
    assert out.endswith("\nWages 850.00")
    assert mask_table([["SSN", value]])[0][1].startswith(MASKED)
    assert mask_runs(value, {_ssn("")}).startswith(MASKED)
    assert names_an_identifier(value + ".csv")
    assert redact(value) == "[REDACTED]"


@pytest.fixture(scope="module")
def variant_font():
    """Real PDF ToUnicode mappings; no installed font or downloaded fixture."""
    import reportlab
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    font = TTFont("AA102Variants", str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"))
    font.face.name = b"AA102VariantsFace"
    for char in "".join(NEW_MARKS) + "".join(INVISIBLE + MORE_INVISIBLE) + "\uff0e\uff0f" + "０１２３４５６７８９":
        code = ord(char)
        ascii_char = str(code - ord("０")) if "０" <= char <= "９" else "-"
        if code not in font.face.charToGlyph:
            font.face.charToGlyph[code] = font.face.charToGlyph[ord(ascii_char)]
            font.face.charWidths[code] = font.face.charWidths[ord(ascii_char)]
    pdfmetrics.registerFont(font)
    return font.fontName


@pytest.mark.parametrize("value", VALUES, ids=[f"variant-{i}" for i in range(len(VALUES))])
@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables", "extract_csv", "extract_excel"])
def test_variants_are_masked_on_every_extraction_route(tmp_path, variant_font, value, route):
    if "\x00" in value and route == "extract_excel":
        pytest.skip("XML cannot hold NUL; text/PDF/CSV boundaries cover it")
    if "(cid:" in value and len(value) > 40 and route not in {"extract_csv", "extract_excel"}:
        pytest.skip("literal tokens exceed this table's cell; real CID glyphs have their own fixture")
    rows = [["SSN", value], ["Date", "01/31/2026"], ["Routing", ROUTING], ["Wages", "850.00"]]
    if route == "extract_csv":
        path = tmp_path / "variants.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)
    elif route == "extract_excel":
        path = _workbook(tmp_path / "variants.xlsx", rows=rows)
    else:
        path = _pdf(tmp_path / "variants.pdf", rows, variant_font)
        import pdfplumber
        with pdfplumber.open(path) as doc:
            assert value in doc.pages[0].extract_text(), "fixture must extract its original spelling"
    out = _read(route, path, tmp_path)
    assert value not in out and MASKED in out
    assert ROUTING in out and "850.00" in out


@pytest.mark.parametrize("value", VALUES, ids=[f"variant-{i}" for i in range(len(VALUES))])
def test_variant_filenames_refuse_without_disclosing_the_name(tmp_path, capsys, value):
    if "\x00" in value:
        pytest.skip("a filesystem path cannot contain NUL")
    path = tmp_path / (value + ".csv")
    path.write_text("Wages,850.00\n", encoding="utf-8")
    assert P.scan_workspace(str(tmp_path)) == []
    assert value not in capsys.readouterr().err


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_an_unmapped_pdf_glyph_extracts_as_cid_and_masks(tmp_path, variant_font, monkeypatch, route):
    """Drop a real PDF's mapping, rather than drawing the text `(cid:N)`."""
    from reportlab.pdfbase import ttfonts
    import pdfplumber
    original = ttfonts.makeToUnicodeCMap

    def unmapped(name, subset):
        cmap = original(name, subset)
        if ord("\u2500") in subset:
            cmap = re.sub(r"<[0-9A-Fa-f]+> <2500>\n", "", cmap)
            cmap = cmap.replace(f"{len(subset)} beginbfchar", f"{len(subset) - 1} beginbfchar")
        return cmap

    monkeypatch.setattr(ttfonts, "makeToUnicodeCMap", unmapped)
    path = _pdf(tmp_path / "unmapped.pdf", [["SSN", _ssn("\u2500")], ["Wages", "850.00"]], variant_font)
    with pdfplumber.open(path) as document:
        text = document.pages[0].extract_text()
    assert "(cid:" in text, "the real unmapped glyph must reach pdfminer's fallback"
    out = _read(route, path, tmp_path)
    assert MASKED in out and "850.00" in out


def _cid_pdf(path, *, mapped, shared_name=False, isolated_marks=False, symbols=(), items=None, widths=None,
             horizontal_scales=None, alternate_items=(), alternate_cids=None, in_forms=False, matrices=None):
    """A Type0 Identity-H font: missing mappings have no WinAnsi fallback.
    Every glyph is 600 units wide unless `widths` maps a character to another.

    A TrueType font with only ToUnicode entries removed is NOT an unmapped
    ASCII font: pdfminer falls back to WinAnsi and still reads its space/digits.
    """
    label, value = "Your social security number", _comb()
    mapping = "\n".join(f"<{ord(c):04X}> <{ord(c):04X}>" for c in sorted(mapped))
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> def\n"
            "/CMapName /Test def /CMapType 2 def\n"
            "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            f"{len(mapped)} beginbfchar\n{mapping}\nendbfchar\nendcmap end end").encode()
    content = b""
    form_contents = []
    if items is None:
        items = ((36, 700, label), (280, 700, value), (36, 680, "Wages"), (280, 680, "850.00"))
    for index, (x, y, text) in enumerate(items):
        scale = (horizontal_scales or {}).get(index, 100)
        font = "F3" if index in alternate_items else "F1"
        if index in alternate_items:
            text = "".join(chr((alternate_cids or {}).get(c, ord(c))) for c in text)
        place = f"{(matrices or {}).get(index, '1 0 0 1')} {x} {y} Tm"
        segment = f"BT /{font} 9 Tf {scale} Tz {place} <{text.encode('utf-16be').hex()}> Tj ET\n".encode()
        if in_forms:
            form_contents.append(segment)
            content += f"/X{index} Do\n".encode()
        else:
            content += segment
    content += b"32 670 m 520 670 l 520 715 l 32 715 l h S 32 693 m 520 693 l S 270 670 m 270 715 l S"
    if shared_name:
        content += b" BT /F2 9 Tf 36 740 Td (Readable) Tj ET"
    if isolated_marks:
        for i in range(13):
            content += f" BT /F1 9 Tf 36 {640 - i * 12} Td <007F> Tj ET".encode()

    for x, y, code in symbols:
        content += f" BT /F1 9 Tf {x} {y} Td <{code:04X}> Tj ET".encode()

    def stream(data):
        return f"<< /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"

    glyph_widths = " ".join(f"{ord(c)} [{w}]" for c, w in sorted((widths or {}).items()))
    glyph_widths = f"/W [{glyph_widths}]".encode() if widths else b""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 7 0 R >>",
               b"<< /Type /Font /Subtype /Type0 /BaseFont /Test /Encoding /Identity-H /DescendantFonts [5 0 R] /ToUnicode 6 0 R >>",
               (b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Test /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 600 "
                + glyph_widths + b" /FontDescriptor 8 0 R >>"),
               stream(cmap), stream(content),
               b"<< /Type /FontDescriptor /FontName /Test /Flags 32 /FontBBox [0 -200 1000 900] /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 >>"]
    if shared_name:
        objects[2] = objects[2].replace(b"/F1 4 0 R", b"/F1 4 0 R /F2 9 0 R")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Test /Encoding /WinAnsiEncoding /FontDescriptor 8 0 R >>")
    if alternate_items and not in_forms:
        objects[2] = objects[2].replace(b"/F1 4 0 R", f"/F1 4 0 R /F3 {len(objects) + 1} 0 R".encode())
        objects.append(objects[3])
    if in_forms:
        references = []
        for index, segment in enumerate(form_contents):
            references.append(f"/X{index} {len(objects) + 1} 0 R".encode())
            # Direct font dictionaries are not retained in pdfminer's font
            # cache; each form owns new resources even with identical names.
            resources = b"/Resources << /Font << /F1 " + objects[3] + b" /F3 " + objects[3] + b" >> >> "
            header = b"<< /Type /XObject /Subtype /Form /BBox [0 0 612 792] " + resources + b"/Length"
            objects.append(stream(segment).replace(b"<< /Length", header, 1))
        objects[2] = objects[2].replace(b"/Resources <<", b"/Resources << /XObject << " + b" ".join(references) + b" >>", 1)
    data = b"%PDF-1.4\n"
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    data += b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets[1:])
    data += f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_a_real_unmapped_space_in_a_label_and_comb_masks(tmp_path, route):
    import pdfplumber
    mapped = set("Your social security number" + _comb() + "Wages850.00") - {" "}
    path = _cid_pdf(tmp_path / "space.pdf", mapped=mapped)
    with pdfplumber.open(path) as document:
        assert "(cid:32)" in document.pages[0].extract_text()
    out = _read(route, path, tmp_path)
    assert MASKED in out and "850.00" in out


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
@pytest.mark.parametrize("shared_name", [False, True])
def test_a_wholly_unmapped_font_refuses_before_returning_glyph_numbers(tmp_path, route, shared_name):
    import pdfplumber
    path = _cid_pdf(tmp_path / "unreadable.pdf", mapped=set(), shared_name=shared_name)
    with pdfplumber.open(path) as document:
        chars = document.pages[0].chars
        assert sum(c["text"].startswith("(cid:") for c in chars) >= 9
        assert len({c["fontname"] for c in chars}) == 1, "fixture must reuse the undecodable font's name"
        assert any(c["text"] == "R" for c in chars) == shared_name
    with pytest.raises(ValueError, match="unmapped font") as error:
        _read(route, path, tmp_path)
    assert "(cid:" not in str(error.value) and _ssn("") not in str(error.value)


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_isolated_unmapped_marks_on_separate_rows_are_not_one_unreadable_run(tmp_path, route):
    mapped = set("Your social security number" + _comb() + "Wages850.00")
    path = _cid_pdf(tmp_path / "marks.pdf", mapped=mapped, isolated_marks=True)
    out = _read(route, path, tmp_path)
    assert MASKED in out and "850.00" in out


_READABLE = set("Your social security number" + _comb() + "Wages850.00")
_ON_ONE_ROW = 640


def _row(count, codes=(0x7f,)):
    return [(36 + i * 12, _ON_ONE_ROW, codes[i % len(codes)]) for i in range(count)]


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
@pytest.mark.parametrize("symbols", [
    pytest.param(_row(1), id="one checkbox"),
    pytest.param(_row(8, (0x7f, 0x7e)), id="eight glyphs cannot hold an identifier"),
    pytest.param(_row(40), id="one glyph repeated is a leader"),
    pytest.param([(36, 640 - i * 12, 0x7f + i % 2) for i in range(13)], id="bullets on their own rows"),
])
def test_a_symbol_on_a_readable_page_does_not_refuse_the_document(tmp_path, route, symbols):
    path = _cid_pdf(tmp_path / "symbols.pdf", mapped=_READABLE, symbols=symbols)
    out = _read(route, path, tmp_path)
    assert MASKED in out and "850.00" in out


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_a_symbol_font_with_no_letters_is_not_refused_for_that(tmp_path, route):
    """The name a font carries decides nothing: a subset holding only a checkbox
    has no readable character at all, and the page beside it reads."""
    path = _cid_pdf(tmp_path / "symbols.pdf", mapped=_READABLE, shared_name=True, symbols=_row(1))
    assert "850.00" in _read(route, path, tmp_path)


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
@pytest.mark.parametrize("symbols", [
    pytest.param(_row(9, (0x7f, 0x7e)), id="nine glyphs of two kinds"),
    pytest.param([(36 + i * 12, _ON_ONE_ROW, 0x7f + i % 2) for i in range(3)]
                 + [(90 + i * 12, _ON_ONE_ROW, 0x7f + i % 2) for i in range(6)], id="groups apart still one run"),
    pytest.param([(36 + i * 12, _ON_ONE_ROW, code) for i, code in enumerate(
        (0x7f, 0x7e, 0x7f, 0x2d, 0x7e, 0x7f, 0x2d, 0x7f, 0x7e, 0x7f, 0x7e))], id="a printed dash does not end it"),
])
def test_nine_unreadable_glyphs_on_a_readable_page_refuse(tmp_path, route, symbols):
    path = _cid_pdf(tmp_path / "digits.pdf", mapped=_READABLE, symbols=symbols)
    with pytest.raises(ValueError, match="unmapped font") as error:
        _read(route, path, tmp_path)
    assert "(cid:" not in str(error.value)


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_a_readable_figure_ends_an_unreadable_run(tmp_path, route):
    """Ten unreadable glyphs on the "Wages" row, five either side of its amount."""
    symbols = [(120 + i * 12, 680, 0x7f + i % 2) for i in range(5)] + [(340 + i * 12, 680, 0x7f + i % 2) for i in range(5)]
    path = _cid_pdf(tmp_path / "split.pdf", mapped=_READABLE, symbols=symbols)
    assert "850.00" in _read(route, path, tmp_path)


@pytest.mark.parametrize("invisible", [*INVISIBLE, *MORE_INVISIBLE])
@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_an_invisible_laced_label_masks_a_value_only_position_can_find(tmp_path, variant_font, invisible, route):
    from reportlab.pdfgen import canvas
    import pdfplumber
    path = tmp_path / "label.pdf"
    page = canvas.Canvas(str(path), pagesize=(612, 792))
    page.setFont(variant_font, 7)
    page.drawString(36, 685, "S" + invisible + "SN")
    page.setFont(variant_font, 5)
    page.drawString(570, 678, "Other")
    page.setFont(variant_font, 9)
    page.drawString(36, 667, _ssn(""))
    page.drawString(230, 667, "850.00")
    for x in (32, 216, 298):
        page.line(x, 648, x, 680)
    for y in (648, 680):
        page.line(32, y, 298, y)
    page.save()
    with pdfplumber.open(path) as document:
        text = document.pages[0].extract_text()
    assert _ssn("") in mask_ssn(text), "the fixture must need position rather than text order"
    out = _read(route, path, tmp_path)
    assert _ssn("") not in out and MASKED in out and "850.00" in out


@pytest.mark.parametrize("invisible", MORE_INVISIBLE)
def test_additional_invisibles_are_recognition_only_and_keep_source_boundaries(invisible):
    value = invisible.join(_ssn("-"))
    text = f"Café{invisible} S{invisible}SN: {value}; Wages ８５０．００; Routing {ROUTING}"
    assert mask_ssn(text) == text.replace(value, MASKED)
    for touch in (invisible + "3", "\uff13"):
        assert mask_ssn("SSN " + _ssn("-") + touch) == "SSN " + MASKED + touch
    # The older Unicode reading already masks the wide spelling. Its raw
    # source cannot rescue it if the new reading joins it to a tenth digit.
    wide, touch = _wide(_ssn("-")), invisible + "3"
    assert mask_ssn("SSN " + wide + touch) == "SSN " + MASKED + touch
    assert mask_runs(wide + touch, {_ssn("")}) == MASKED + touch
    assert (0, len(wide)) in split_spans(wide + touch), "a positional reader keeps the earlier target"
    bare = _wide(_ssn(""))
    assert (0, len(bare)) in split_spans(bare + touch), "an unmarked positional target also survives"
    label = "A" + invisible + "S\u200bSN"
    assert mask_table([[label, _ssn("")]]) == [[label, MASKED]]
    assert mask_table([[label], [_ssn("")]]) == [[label], [MASKED]]


@pytest.mark.parametrize("mark", ["\uff0e", "\uff0f"])
def test_fullwidth_punctuation_does_not_change_unrelated_figures_or_occupy_a_box(mark):
    value = _ssn(mark)
    assert mask_ssn("Reference " + value) == "Reference " + MASKED
    assert mask_ssn("SSN " + value + "\n" + _ssn("")) == "SSN " + MASKED + "\n" + MASKED
    text = "Wages ８５０．００; Date ０１／３１／２０２６; Routing " + _wide(ROUTING)
    assert mask_ssn(text) == text


def _placed_pdf(path, items):
    """Text placed exactly, in a fixed-width Type0 font: where a glyph lands
    decides which digits read as drawn over a label, so these pages keep the
    numbers their overlaps were found at."""
    chars = sorted({c for _, _, text, _ in items for c in text})
    mapping = "\n".join(f"<{ord(c):04X}> <{ord(c):04X}>" for c in chars)
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> def\n"
            "/CMapName /Test def /CMapType 2 def\n"
            "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            f"{len(chars)} beginbfchar\n{mapping}\nendbfchar\nendcmap end end").encode()
    content = b"".join(f"BT /F1 {size} Tf {x} {y} Td <{text.encode('utf-16be').hex()}> Tj ET\n".encode()
                       for x, y, text, size in items)

    def stream(data):
        return f"<< /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"

    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 7 0 R >>",
               b"<< /Type /Font /Subtype /Type0 /BaseFont /Test /Encoding /Identity-H /DescendantFonts [5 0 R] /ToUnicode 6 0 R >>",
               b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Test /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 600 /FontDescriptor 8 0 R >>",
               stream(cmap), stream(content),
               b"<< /Type /FontDescriptor /FontName /Test /Flags 32 /FontBBox [0 -200 1000 900] /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 >>"]
    data = b"%PDF-1.4\n"
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    data += b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets[1:])
    data += f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("mark", ["\u200b", "\u0332"])
@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_a_variant_label_does_not_keep_an_overlay_cleanup_removes(tmp_path, mark, route):
    """Protection decides which drawn-over digits stay on the page, and keeping
    one moves which label governs what else is there. So it reads the printed
    labels alone: the added reading may add masks, never decide what is kept."""
    drawn, beside = "000" + "55" + "6666", "000" + "77" + "8888"
    path = _placed_pdf(tmp_path / "over.pdf", [
        (100.37, 650, f"Your soc{mark}ial security number", 11), (250.94, 620, "Your social security number", 9),
        (297.52, 616.5, drawn, 9), (36, 590, "Box 1 " + beside, 9)])
    out = _read(route, path, tmp_path)
    assert beside not in out and drawn not in out


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_a_variant_label_does_not_scatter_an_overlaid_identifier_through_its_heading(tmp_path, route):
    drawn = "000" + "55" + "6666"
    path = _placed_pdf(tmp_path / "over.pdf", [
        (99.08, 650, "S\u0332S\u0332N\u0332", 9), (139.56, 650, "Your social security number", 9),
        (136.96, 650, "0 0 0 3 3 4 4 4 4", 6), (229.17, 646, drawn, 8)])
    assert drawn not in "".join(re.findall(r"[0-9]", _read(route, path, tmp_path)))


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables"])
def test_marked_comb_governed_only_by_position_masks(tmp_path, variant_font, route):
    from reportlab.pdfgen import canvas
    import pdfplumber
    path = tmp_path / "positioned.pdf"
    page = canvas.Canvas(str(path), pagesize=(612, 792))
    page.setFont(variant_font, 7)
    page.drawString(36, 685, "SSN")
    page.setFont(variant_font, 5)
    page.drawString(570, 678, "Other")
    page.setFont(variant_font, 9)
    value = _comb()
    page.drawString(36, 667, value)
    page.drawString(230, 667, "850.00")
    for x in (32, 216, 298):
        page.line(x, 648, x, 680)
    for y in (648, 680):
        page.line(32, y, 298, y)
    page.save()
    with pdfplumber.open(path) as document:
        text = document.pages[0].extract_text()
    assert value in mask_ssn(text), "this layout must require PDF position"
    out = _read(route, path, tmp_path)
    assert value not in out and MASKED in out and "850.00" in out


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words"])
def test_wrapped_pdf_value_masks_without_losing_row_alignment(tmp_path, variant_font, route):
    from reportlab.pdfgen import canvas
    path = tmp_path / "wrapped.pdf"
    page = canvas.Canvas(str(path))
    page.setFont(variant_font, 9)
    page.drawString(36, 700, "SSN: 000-")
    page.drawString(36, 684, "00-" + LAST4)
    page.drawString(36, 650, "Wages 850.00")
    page.save()
    out = _read(route, path, tmp_path)
    assert MASKED in out and "850.00" in out
    if route != "extract_pdf_text":
        layout = route == "identity_words"
        words = P.extract_pdf_words(str(path), workspace=str(tmp_path), identity_layout=layout)[0]
        assert all(word["text"] for word in words), "a consumer reads an empty word as printed text"


@pytest.mark.parametrize("value", VALUES, ids=[f"variant-{i}" for i in range(len(VALUES))])
def test_identity_metadata_keeps_only_the_last_four_and_original_bounds(tmp_path, variant_font, value):
    path = _pdf(tmp_path / "identity.pdf", [["SSN", value], ["Date", "01/31/2026"]], variant_font)
    result = P.extract_pdf_words(str(path), workspace=str(tmp_path), identity_layout=True)
    identifiers = [identifier for row in result[0] for identifier in row.get("identity_identifiers", [])]
    assert identifiers and all(identifier["text"] == MASKED for identifier in identifiers)
    assert all(identifier["x0"] > 250 and identifier["x1"] > identifier["x0"] for identifier in identifiers)


# The view is additive. Reading "2222" and an invisible character and "3" as
# 22223 must not cost what the printed text shows: an identifier with a boundary.
TOUCHED = [_ssn("-"), _ssn("."), _ssn("/"), _ssn(""), f"000 00 {LAST4}", " ".join(_ssn(""))]
TOUCHES = ["\u200b3", "\ufeff2025", "\u200d7", "\uff13", "\u0663"]


@pytest.mark.parametrize("value", TOUCHED, ids=[f"value-{i}" for i in range(len(TOUCHED))])
@pytest.mark.parametrize("touch", TOUCHES, ids=[f"touch-{i}" for i in range(len(TOUCHES))])
def test_a_character_touching_a_value_does_not_hide_it(value, touch):
    for prefix in ("SSN ", "SSN\n"):
        assert mask_ssn(prefix + value + touch) == prefix + MASKED + touch
    assert mask_table([["SSN", value + touch]]) == [["SSN", MASKED + touch]]
    assert mask_table([["SSN"], [value + touch]]) == [["SSN"], [MASKED + touch]]
    assert mask_runs(value + touch, {_ssn("")}) == MASKED + touch
    assert mask_ssn(value + touch, {_ssn("")}) == MASKED + touch


@pytest.mark.parametrize("value", [_ssn("-"), _ssn("."), _ssn("/")], ids=["hyphen", "dot", "slash"])
@pytest.mark.parametrize("touch", ["2025\u200b", "\uff13", "\u0663"], ids=["zwsp", "fullwidth", "arabic"])
def test_a_character_touching_a_delimited_value_from_before_does_not_hide_it(value, touch):
    assert mask_ssn(touch + value) == touch + MASKED


def test_a_reader_still_sees_a_value_the_view_would_join():
    bare = _ssn("")
    _, values, _, _ = identifier_spans(f"SSN {bare}\u200b5")
    assert (4, 4 + len(bare)) in values
    split = _ssn(" - ")
    assert (4, 4 + len(split)) in split_spans(f"SSN {split}\u200b5")


@pytest.mark.parametrize("value", TOUCHED, ids=[f"value-{i}" for i in range(len(TOUCHED))])
@pytest.mark.parametrize("touch", TOUCHES, ids=[f"touch-{i}" for i in range(len(TOUCHES))])
def test_a_diagnostic_redacts_a_touched_value_and_a_filename_refuses(value, touch):
    assert value not in redact(f"documents/{value}{touch}.csv")
    assert names_an_identifier(f"{value}{touch}.csv")


def test_a_position_only_run_is_found_past_a_joining_character():
    """The view reads 2222 and 5 as one group, so the run needs the printed text."""
    spaced = f"000 00 {LAST4}"
    assert mask_runs(f"Box {spaced}\u200b5", {_ssn("")}) == f"Box {MASKED}\u200b5"
    assert mask_row_runs([f"{spaced}\u200b5", "850.00"], {_ssn("")}) == [f"XXX XX {LAST4}\u200b5", "850.00"]


def test_a_label_only_the_view_reads_labels_its_cell():
    bare = _ssn("")
    assert mask_table([["S\u200bSN", bare]]) == [["S\u200bSN", MASKED]]
    assert mask_table([["S\u200bSN"], [bare]]) == [["S\u200bSN"], [MASKED]]


def test_a_known_run_in_any_digits_reads_as_its_digits():
    """A reader hands over the source's spelling, so the run must read through it."""
    wide = _wide(_ssn(""))
    assert mask_runs(wide, {wide}) == MASKED
    assert mask_runs(_ssn(""), {wide}) == MASKED
    assert mask_runs(f"Box {_ssn(' ')}", {"\u200b".join(_ssn(""))}) == f"Box {MASKED}"


def test_a_label_the_view_would_join_to_a_word_still_labels():
    bare = _ssn("")
    assert mask_ssn(f"A\u200bSSN {bare}") == f"A\u200bSSN {MASKED}"
    assert mask_table([["A\u200bSSN"], [bare]]) == [["A\u200bSSN"], [MASKED]]
    assert mask_table([["A\u200bSSN", bare]]) == [["A\u200bSSN", MASKED]]
    labels, _, _, _ = identifier_spans(f"A\u200bSSN {bare}")
    assert [(start, end) for start, end, _ in labels] == [(2, 5)]
    assert identifier_spans(f"S\u200bSN {bare}")[0] == [], "readers keep the printed text's labels"


def test_a_mask_ends_at_its_digit_and_keeps_an_invisible_character_after_it():
    """Taking it would print the next digit straight after the last four."""
    assert mask_ssn(f"SSN {_ssn('-')}\u200b") == f"SSN {MASKED}\u200b"
    assert mask_ssn(f"\u200bSSN \u200b{_ssn('-')}\u200b2025") == f"\u200bSSN \u200b{MASKED}\u200b2025"


def test_a_run_inside_a_glyph_token_reaches_no_text_past_it():
    """The printed reading's span sits inside the token the view folds to one."""
    for tail in (" Wages 850.00 and enough further words", "xx850.00 Wages"):
        assert mask_runs("(cid:12345)" + tail, {"12345"}) == "(cid:12345)" + tail


# Nine digits across a line break, each piece a figure of its own.
NOT_WRAPPED = ["SSN ending 1234\n12345 Main St", "SSN: XXXXX1234\n12345 Main St",
               f"SSN: *****{LAST4}\n94105", "SSN\n1040\n12345", "SSN\n1234\n12345",
               "Your social security number\n2025\n12345 Main St",
               "Employee's social security number 12345\n6789 Main St",
               "Recipient's TIN Wages 1000\n20000.50 Fed", "Spouse's SSN\n20250\n1040",
               "SSN\n1,100\n20\n3000", "SSN\n$100\n20\n3000", "SSN\n100\n20\n3000.50",
               "SSN\n100\n20\n3000,50", "SSN: XX123\n45\n6789", "SSN: ***123\n45\n6789",
               # Past a label's reach on its own row, a figure wraps onto the next.
               f"SSN {MASKED} Box 1 Wages 850\n00\n2025",
               "SSN and a run of words that goes on past any label's reach 100\n20\n3000",
               # Sharing a line, an unmarked break is an amount over the next row.
               "PAYER'S TIN RECIPIENT'S TIN 1 Interest income\n12-3456789 $ 850 00\n2025 Form 1099-INT",
               "Your social security number 850 00\n1234 Main St", "Recipient's TIN\n$ 850 00\n1099-INT",
               "RECIPIENT'S TIN\n1 2 3\n4 5 6\n7 8 9", "SSN\n100\n20\n3000 Main St",
               "SSN\n" + "\n".join(map(str, range(1, 11))),
               # Each piece ends its line and one line holds two of them.
               "Your social security number 850 00\n2025", "SSN\n850 00\n2025", "SSN\n850\n00 2025",
               # The ninth box shares its line.
               "SSN\n" + "\n".join(map(str, range(1, 9))) + "\n9 Main St",
               # A sentence ending in an amount before a line opening with a year.
               "Fee per ITIN: $125.50.\n2025 filing season", "SSN\n$850.25.\n1099-INT enclosed",
               "Recipient's TIN\n125.50.\n2025 Form", "SSN: 125.50.\n2025",
               "Recipient's identification number\nYour total interest was $850.25.\n2025 Form 1099-INT",
               "Recipient's TIN\nTotal $1,234.56.\n2025 Form 1099-DIV",
               # Not where a value starts: past wording, or partway along a row.
               "Employee's social security number\nWages 850\n00\n2025", "SSN Wages 850\n00\n2025",
               "SSN Dividends 250 -\n15 - 1200", "SSN ($100- 25-\n1000)",
               "Recipient's TIN\nBox 1\n" + "\n".join(map(str, range(2, 10))),
               "Recipient's TIN\nTotal 850-\n15-1200"]


@pytest.mark.parametrize("text", NOT_WRAPPED, ids=[f"figures-{i}" for i in range(len(NOT_WRAPPED))])
def test_figures_across_a_line_break_are_no_identifier(text):
    assert mask_ssn(text) == text
    assert mask_table([[text]]) == [[text]]


@pytest.mark.parametrize("value", ["1040\n12345", "12345\n6789", "1234\n12345"])
def test_figures_in_a_labels_cell_are_no_wrapped_identifier(value):
    assert mask_table([["SSN", value]]) == [["SSN", value]]
    assert mask_table([["SSN"], [value]]) == [["SSN"], [value]]


@pytest.mark.parametrize("value", [f"000\n00\n{LAST4}", f"000 -\n00 - {LAST4}", f"000\u2013\n00\u2013{LAST4}",
                                   "0 0 0 -\n0 0 -\n" + " ".join(LAST4), "\n".join(_ssn(""))])
def test_a_break_beside_a_mark_or_with_each_group_alone_masks(value):
    rows = "\n" * value.count("\n")
    assert mask_ssn("SSN: " + value) == "SSN: " + MASKED + rows
    assert mask_ssn("SSN\n" + value) == "SSN\n" + MASKED + rows


def test_a_wrapped_value_in_a_labels_cell_masks_only_from_its_start():
    assert mask_table([["SSN", _ssn("-\n")]]) == [["SSN", MASKED + "\n\n"]]
    for cell in ("Paid $850.25.\n2025 refund", "Paid 850-\n15-1200"):
        assert mask_table([["Recipient's TIN", cell]]) == [["Recipient's TIN", cell]]


def test_a_label_only_the_view_reads_takes_no_column(tmp_path, variant_font):
    """A reader that gave it the column would lose the real heading's values."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas
    values = [" ".join(("000", group, serial)) for group, serial in
              (("11", "2222"), ("33", "4444"), ("55", "6666"), ("77", "8888"))]
    path = tmp_path / "column.pdf"
    page = canvas.Canvas(str(path), pagesize=(612, 792))
    page.setFont(variant_font, 9)
    left = 100 - 12 - stringWidth("S-SN", variant_font, 9)
    for x, y, text in ((100, 740, "SSN"), (100, 728, values[0]), (left, 560, "S\u200bSN"),
                       (100, 548, values[1]), (100, 500, values[2]), (100, 470, values[3])):
        page.drawString(x, y, text)
    page.save()
    for route in ("extract_pdf_text", "extract_pdf_words", "identity_words"):
        out = _read(route, path, tmp_path)
        for value in values:
            assert value not in out and value.replace(" ", " | ") not in out and value.split()[2] in out


def test_a_digit_ending_a_row_does_not_take_a_combs_place():
    comb = " ".join(_ssn(""))
    assert mask_ssn(f"Employee's social security number Box 1\n{comb}").endswith(f"Box 1\n{MASKED}")
    assert mask_table([["SSN"], [f"Box 1\n{comb}"]])[1][0] == f"Box 1\n{MASKED}"
    for text in (f"SSN\n1\n{comb}", f"Spouse's SSN\nForm 1040 Page 2\n{comb} Jane"):
        assert set(re.findall(r"XXX-XX-[0-9X]+", mask_ssn(text))) <= {MASKED}, "no other last four"


def test_a_value_past_a_short_comb_is_still_the_labels():
    """The comb keeps no digit, so nothing stops the label's reach at it."""
    comb = " ".join(_ssn("") + "5")
    assert mask_ssn(f"Spouse's SSN: {comb} # {_ssn(' - ')}") == f"Spouse's SSN: XXX-XX-XXXX # {MASKED}"


def test_a_value_only_the_view_reads_is_a_target_and_fills_no_box():
    wide = _wide(_ssn(""))
    assert identifier_spans(wide)[1] == []
    assert split_spans(wide) == [(0, 9)]


def test_a_unicode_figure_under_a_label_leaves_the_value_on_its_row_masked(tmp_path, variant_font):
    from reportlab.pdfgen import canvas
    path = tmp_path / "under.pdf"
    page = canvas.Canvas(str(path), pagesize=(612, 792))
    page.setFont(variant_font, 9)
    for x, top, text in ((36, 100, "SSN"), (60, 100, "850.00"), (110, 100, _ssn("")), (36, 112, _wide("000" + "33" + "4444"))):
        page.drawString(x, 792 - top, text)
    page.save()
    for route in ("extract_pdf_text", "extract_pdf_words"):
        out = _read(route, path, tmp_path)
        assert _ssn("") not in out and "850.00" in out


@pytest.mark.parametrize("name", [f"5\u200b{_comb()}.csv", f"{_ssn('-' + chr(10))}\u200b5.csv",
                                  f"000-\n\uff10\uff10-{LAST4}.csv"])
def test_a_filename_refuses_a_touched_comb_or_wrapped_value(name):
    assert names_an_identifier(name)


@pytest.mark.parametrize("route", ["extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables",
                                   "extract_csv", "extract_excel"])
@pytest.mark.parametrize("touch", ["\u200b3", "\uff13"], ids=["zwsp", "fullwidth"])
def test_a_touched_value_masks_on_every_route(tmp_path, variant_font, route, touch):
    rows = [["SSN", _ssn("-") + touch], ["Wages", "850.00"]]
    if route == "extract_csv":
        path = tmp_path / "touched.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)
    elif route == "extract_excel":
        path = _workbook(tmp_path / "touched.xlsx", rows=rows)
    else:
        path = _pdf(tmp_path / "touched.pdf", rows, variant_font)
    out = _read(route, path, tmp_path)
    assert _ssn("-") not in out and MASKED in out and "850.00" in out
