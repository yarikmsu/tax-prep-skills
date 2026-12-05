from agents.lib import secure_fs
from scripts.bench_masking import ordinary_table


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
