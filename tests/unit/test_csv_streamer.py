"""Unit tests for CsvStreamParser."""

from __future__ import annotations

import random
from pathlib import Path

from src.parsers.csv_streamer import CsvStreamParser


def test_utf8_and_utf8_bom(tmp_path: Path) -> None:
    p_utf8 = tmp_path / "utf8.csv"
    p_utf8.write_text("id,name,city\n1,Alice,Cairo\n2,عمرو,Alex\n", encoding="utf-8")

    p_bom = tmp_path / "bom.csv"
    p_bom.write_bytes(b"\xef\xbb\xbf" + b"id,name\n1,Bob\n")

    parser = CsvStreamParser(batch_size=10)

    doc_u = parser.parse_sync(str(p_utf8), "f1", "utf8.csv")
    assert doc_u.metadata == {"encoding": "utf-8", "delimiter": ","}
    assert doc_u.tables[0].headers == ["id", "name", "city"]
    assert doc_u.tables[0].total_rows == 2
    assert doc_u.tables[0].rows[1]["name"] == "عمرو"
    assert doc_u.tables[0].rows[1]["_row_index"] == 3
    assert doc_u.tables[0].rows[1]["_sheet"] == "utf8.csv"

    doc_b = parser.parse_sync(str(p_bom), "f2", "bom.csv")
    assert doc_b.metadata == {"encoding": "utf-8-sig", "delimiter": ","}
    assert doc_b.tables[0].headers == ["id", "name"]
    assert "id" in doc_b.tables[0].rows[0]


def test_cp1256_arabic(tmp_path: Path) -> None:
    path = tmp_path / "arabic_win.csv"
    content = "رقم العميل,الاسم,المدينة\n101,أحمد محمد,القاهرة\n102,سارة علي,الإسكندرية\n"
    path.write_bytes(content.encode("cp1256"))

    parser = CsvStreamParser()
    doc = parser.parse_sync(str(path), "f_ar", "arabic_win.csv")
    assert doc.metadata["encoding"] == "cp1256"
    assert doc.metadata["delimiter"] == ","
    assert doc.tables[0].headers == ["رقم العميل", "الاسم", "المدينة"]
    assert doc.tables[0].total_rows == 2
    assert doc.tables[0].rows[0]["الاسم"] == "أحمد محمد"
    assert doc.tables[0].rows[1]["المدينة"] == "الإسكندرية"


def test_delimiters_semicolon_tab_and_pipe(tmp_path: Path) -> None:
    parser = CsvStreamParser()

    cases = [
        ("semi.csv", ";", "a;b;c\n1;2;3\n4;5;6\n"),
        ("tab.tsv", "\t", "a\tb\tc\n1\t2\t3\n4\t5\t6\n"),
        ("pipe.psv", "|", "a|b|c\n1|2|3\n4|5|6\n"),
    ]
    for fname, expected_delim, text in cases:
        p = tmp_path / fname
        p.write_text(text, encoding="utf-8")
        doc = parser.parse_sync(str(p), fname, fname)
        assert doc.metadata["delimiter"] == expected_delim
        assert doc.tables[0].headers == ["a", "b", "c"]
        assert doc.tables[0].total_rows == 2
        assert doc.tables[0].rows[0]["b"] == "2"


def test_quoted_fields_embedded_delimiters_newlines_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "quoted.csv"
    path.write_text(
        '\n'
        '   ,   \n'
        'id,note,amount\n'
        '1,"hello, world"," 100 "\n'
        '\n'
        '2,"line one\nline two",  \n'
        '3,"plain",\n',
        encoding="utf-8",
        newline="\n",
    )

    parser = CsvStreamParser(batch_size=2)
    batches = list(parser.stream_rows(str(path)))
    assert [len(b) for b in batches] == [2, 1]
    rows = [r for b in batches for r in b]
    assert len(rows) == 3

    assert rows[0] == {
        "_row_index": 4,
        "_sheet": "quoted.csv",
        "id": "1",
        "note": "hello, world",
        "amount": "100",
    }
    assert rows[1] == {
        "_row_index": 6,
        "_sheet": "quoted.csv",
        "id": "2",
        "note": "line one\nline two",
        "amount": None,
    }
    assert rows[2] == {
        "_row_index": 8,
        "_sheet": "quoted.csv",
        "id": "3",
        "note": "plain",
        "amount": None,
    }


def test_ragged_rows_extra_and_missing_cells(tmp_path: Path) -> None:
    path = tmp_path / "ragged.csv"
    path.write_text(
        "id,name,city\n"
        "1,Ali\n"
        "2,Mona,Giza,extra_a,  ,extra_b\n",
        encoding="utf-8",
    )

    rows = [r for batch in CsvStreamParser().stream_rows(str(path)) for r in batch]
    assert rows[0] == {
        "_row_index": 2,
        "_sheet": "ragged.csv",
        "id": "1",
        "name": "Ali",
        "city": None,
    }
    assert rows[1] == {
        "_row_index": 3,
        "_sheet": "ragged.csv",
        "id": "2",
        "name": "Mona",
        "city": "Giza",
        "col_3": "extra_a",
        "col_4": None,
        "col_5": "extra_b",
    }


def test_300k_lines_streaming_and_parse_sync(tmp_path: Path) -> None:
    path = tmp_path / "large_300k.csv"
    n_data = 300_000
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("id,name,category\n")
        for i in range(n_data):
            fh.write(f"{i},item_{i % 100},cat_{i % 7}\n")

    parser = CsvStreamParser(batch_size=10_000)
    gen = parser.stream_rows(str(path))
    first_batch = next(gen)
    assert len(first_batch) == 10_000
    assert first_batch[0]["id"] == "0"
    assert first_batch[0]["_row_index"] == 2

    batch_count = 1
    total_streamed = len(first_batch)
    for batch in gen:
        batch_count += 1
        assert 1 <= len(batch) <= 10_000
        total_streamed += len(batch)

    assert batch_count == 30
    assert total_streamed == n_data

    doc = parser.parse_sync(str(path), "big_id", "large_300k.csv")
    table = doc.tables[0]
    assert table.total_rows == n_data
    assert table.total_cols == 3
    assert len(table.rows) == 100
    assert len(table.column_samples["id"]) == 300

    # Verify exact reservoir sampling parity with random.Random(0)
    expected_sample: list[str] = []
    rng = random.Random(0)
    for idx in range(1, n_data + 1):
        val = str(idx - 1)
        if len(expected_sample) < 300:
            expected_sample.append(val)
        else:
            j = rng.randrange(idx)
            if j < 300:
                expected_sample[j] = val
    assert table.column_samples["id"] == expected_sample
