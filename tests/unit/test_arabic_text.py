from src.parsers.arabic_text import normalize_pdf_text


def test_normalize_pdf_text_changes_only_lines_with_presentation_form_words() -> None:
    plain = "على إلى"
    presentation = "\ufecb\ufee0\ufef0 \ufe87\ufee0\ufef0"

    result = normalize_pdf_text(plain + "\n" + presentation)

    assert result.splitlines() == [plain, plain]


def test_normalize_pdf_text_keeps_alef_maqsura_in_arabic_words() -> None:
    result = normalize_pdf_text("\ufecb\ufee0\ufef0\n\ufe87\ufee0\ufef0")

    assert result.splitlines() == ["على", "إلى"]
    assert result.splitlines()[0][-1] == "\u0649"
    assert result.splitlines()[1][-1] == "\u0649"


def test_normalize_pdf_text_maps_isolated_and_final_farsi_yeh_for_arabic_pdf_output() -> None:
    result = normalize_pdf_text("على \ufbfc إلى \ufbfd")

    assert result == "على ى إلى ى"
