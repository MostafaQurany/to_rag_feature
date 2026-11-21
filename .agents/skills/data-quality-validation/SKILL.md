---
name: data-quality-validation
description: Run deterministic business rules and AI anomaly diagnostics to detect invalid, missing, or contradictory data.
---

# Data Quality & Validation Skill

## Purpose
Produce an actionable Data Quality Report before committing staging data into PostgreSQL.

## Validation Routine
1. **Structural Checks**: Missing required fields, invalid date formats, non-numeric strings in numeric columns.
2. **Business Rule Checks**: Negative loan amounts, future start dates, invalid national IDs or phone numbers.
3. **Consistency Checks**: Cross-verify summary row sums against calculated row totals.
4. **AI Diagnostics**: Highlight suspicious name spellings and near-duplicate records.
5. **Output**:
```json
{
  "total_records": 1000,
  "valid_records": 920,
  "flagged_for_review": 55,
  "rejected_records": 25,
  "issues": [
    {
      "row_index": 42,
      "field": "phone",
      "error": "Invalid international phone number format",
      "severity": "CRITICAL"
    }
  ]
}
```
