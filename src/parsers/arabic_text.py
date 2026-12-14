"""Arabic text normalization for PDF extraction output."""

import unicodedata

_PRESENTATION_RANGES = ((0xFB50, 0xFDFF), (0xFE70, 0xFEFF))
_TRANSLATION = str.maketrans(
    {
        "\u06cc": "\u064a",
        "\u06be": "\u0647",
        "\u06c1": "\u0647",
        "\u06a9": "\u0643",
    }
)
_FARSI_YEH_PRESENTATION_FORMS = str.maketrans({"\ufbfc": "\u0649", "\ufbfd": "\u0649"})


def _has_presentation_form(line: str) -> bool:
    return any(start <= ord(char) <= end for char in line for start, end in _PRESENTATION_RANGES)


def normalize_pdf_text(text: str) -> str:
    """Normalize only lines that contain Arabic presentation-form characters."""
    normalized_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        if not _has_presentation_form(line):
            normalized_lines.append(line)
            continue
        line = line.translate(_FARSI_YEH_PRESENTATION_FORMS)
        normalized_lines.append(unicodedata.normalize("NFKC", line).translate(_TRANSLATION))
    return "".join(normalized_lines)
