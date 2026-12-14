"""Column types are decided by the validator on a spread sample, tolerant of a few bad cells."""

from src.parsers.excel_streamer import ExcelStreamParser
from src.schemas.inference import infer_type_report
from src.schemas.registry import SchemaFieldDTO
from src.validation.deterministic import deterministic_validator


def test_numbers_with_a_few_typos_stay_numeric_and_say_so() -> None:
    values = ["1,500", "٢٠٠", "300.5"] + ["10"] * 50 + ["n/a"]
    data_type, _, scale, note = infer_type_report(values)
    assert data_type == "NUMERIC" and scale == 4
    assert note and note.startswith("1 of 54")


def test_mixed_column_is_text_with_a_note() -> None:
    assert infer_type_report(["a", "b", "1", "2", "3"])[::3] == ("STRING", "mixed values (3 of 5 look like integer): kept as text")


def test_leading_zero_codes_stay_text() -> None:
    assert infer_type_report(["007", "010", "100"])[0] == "STRING"


def test_zero_one_is_integer_not_boolean() -> None:
    assert infer_type_report(["0", "1", "1", "0"])[0] == "INTEGER"


def test_excel_dates_are_dates() -> None:
    assert infer_type_report(["2026-01-01T00:00:00", "2026-02-03"])[0] == "DATE"


def test_one_impossible_iso_date_keeps_date_type_and_flags_row() -> None:
    values = ["2026-01-01"] * 10 + ["2026-02-31"]
    data_type, _, _, note = infer_type_report(values)
    assert data_type == "DATE"
    assert note == "1 of 11 sampled values are not valid date: those rows will be flagged"


def test_date_proposal_uses_60_percent_valid_threshold() -> None:
    values = ["2026-01-01"] * 6 + ["2026-02-31"] * 4
    data_type, _, _, note = infer_type_report(values)
    assert data_type == "DATE"
    assert note == "4 of 10 sampled values are not valid date: those rows will be flagged"


def test_one_impossible_day_first_date_with_supported_separators_counts_as_impossible() -> None:
    for impossible in ("31/02/2026", "31.02.2026", "31-02-2026"):
        values = ["2026-01-01"] * 10 + [impossible]
        data_type, _, _, note = infer_type_report(values)
        assert data_type == "DATE"
        assert note == "1 of 11 sampled values are not valid date: those rows will be flagged"


def test_free_text_mixed_with_dates_keeps_current_string_result() -> None:
    values = ["2026-01-01"] * 9 + ["N/A", "soon"]
    data_type, _, _, note = infer_type_report(values)
    assert data_type == "STRING"
    assert note == "mixed values (9 of 11 look like date): kept as text"


def test_validator_accepts_excel_datetime_and_flags_a_real_time() -> None:
    field = SchemaFieldDTO(field_name="d", data_type="DATE")
    assert deterministic_validator.validate_field(1, field, "2026-01-10T00:00:00") == ("2026-01-10", [])
    value, errors = deterministic_validator.validate_field(1, field, "2026-01-10T13:45:00")
    assert value == "2026-01-10" and [e.severity for e in errors] == ["WARNING"]


def test_parser_writes_midnight_datetimes_as_dates() -> None:
    import datetime

    parser = ExcelStreamParser()
    assert parser._normalize_cell_value(datetime.datetime(2026, 1, 10)) == "2026-01-10"
    assert parser._normalize_cell_value(datetime.datetime(2026, 1, 10, 9, 30)) == "2026-01-10T09:30:00"
