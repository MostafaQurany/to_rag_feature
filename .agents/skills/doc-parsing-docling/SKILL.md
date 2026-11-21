---
name: doc-parsing-docling
description: Extract structured tables, text, layout structures, and OCR data from PDF, DOCX, and XLSX files using Docling.
---

# Docling Document Parsing Skill

## Purpose
Convert heterogeneous files into structured intermediate representations (Docling Document JSON / Markdown tables).

## Operational Workflow
1. Identify file MIME type and binary health.
2. Initialize Docling `DocumentConverter` with OCR pipeline (RapidOCR or Tesseract) when images or scanned PDFs are detected.
3. For Spreadsheets (.xlsx):
   - Extract sheets, header rows, cell data types, and row indices.
4. For Contracts & Policies (.pdf, .docx):
   - Parse hierarchical headings, paragraphs, lists, and markdown-formatted tables.
5. Persist output JSON with original coordinates in `data/processed/{tenant_id}/{file_id}.json`.
