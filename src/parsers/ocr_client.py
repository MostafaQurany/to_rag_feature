"""HTTP client for the optional scanned-PDF OCR service."""

import asyncio
from collections.abc import Mapping
from io import BytesIO
from typing import Any

import httpx
from pypdf import PdfReader

from src.core.config import settings

transport: httpx.AsyncBaseTransport | None = None


class OcrError(ValueError):
    """Raised when OCR service communication or validation fails."""


def _page_count(pdf: bytes) -> int:
    try:
        return len(PdfReader(BytesIO(pdf), strict=False).pages)
    except Exception as exc:
        raise OcrError("Invalid OCR PDF") from exc


def _parse_response(payload: Any, sent_pages: int) -> dict[int, str]:
    if not isinstance(payload, Mapping) or payload.get("status") != "success":
        raise OcrError("OCR service reported failure")

    lines = payload.get("lines")
    if not isinstance(lines, list):
        raise OcrError("OCR response lines are invalid")

    rows_by_page: dict[int, dict[object, list[str]]] = {page: {} for page in range(1, sent_pages + 1)}
    for line_index, line in enumerate(lines):
        if not isinstance(line, Mapping) or not isinstance(line.get("text"), str):
            raise OcrError("OCR response lines are invalid")

        page_value = line.get("page")
        if "page" not in line:
            if sent_pages != 1:
                raise OcrError("OCR line page is missing")
            page = 1
        elif type(page_value) is not int:
            raise OcrError("OCR line page is invalid")
        else:
            page = page_value
        if page < 1 or page > sent_pages:
            raise OcrError("OCR line page is invalid")

        row_value = line.get("row")
        row_key: object
        if "row" not in line:
            row_key = ("line", line_index)
        elif type(row_value) is not int:
            raise OcrError("OCR line row is invalid")
        else:
            row_key = ("row", row_value)
        rows_by_page[page].setdefault(row_key, []).append(line["text"])

    return {
        page: "\n".join(" ".join(words) for words in rows.values())
        for page, rows in rows_by_page.items()
    }


async def ocr_pdf_pages(pdf: bytes) -> dict[int, str]:
    """Send one PDF to OCR and return normalized page text keyed by sent page number."""
    if not settings.ocr_service_url:
        raise OcrError("OCR service is disabled")

    sent_pages = await asyncio.to_thread(_page_count, pdf)
    url = f"{settings.ocr_service_url.rstrip('/')}/api/ocr"
    try:
        async with httpx.AsyncClient(
            timeout=settings.ocr_timeout_s,
            follow_redirects=False,
            transport=transport,
        ) as client:
            response = await client.post(
                url,
                files={"file": ("scan.pdf", pdf, "application/pdf")},
                data={"lang": "ar"},
            )
    except httpx.TimeoutException as exc:
        raise OcrError("OCR request timed out") from exc
    except httpx.TransportError as exc:
        raise OcrError("OCR service unavailable") from exc
    except httpx.HTTPError as exc:
        raise OcrError("OCR request failed") from exc

    if response.status_code != 200:
        raise OcrError(f"OCR service returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except (ValueError, UnicodeError) as exc:
        raise OcrError("OCR response was not JSON") from exc
    return _parse_response(payload, sent_pages)
