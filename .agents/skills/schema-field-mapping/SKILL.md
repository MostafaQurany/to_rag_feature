---
name: schema-field-mapping
description: Detect document domain, infer candidate schemas, and generate high-confidence column/field mappings with AI.
---

# Schema & Field Mapping Skill

## Purpose
Bridge proprietary company column names (e.g., "Customer Full Name", "اسم العميل", "Cust_Nm") to standardized target schema definitions.

## Workflow
1. Extract sample header rows and top 5 representative data rows.
2. Retrieve available tenant schemas (e.g. `Customer`, `Contract`, `Invoice`, `Employee`).
3. Predict target schema and candidate field mappings with confidence scores (0.00 to 1.00).
4. Identify ambiguous columns (e.g. "Balance", "Date", "Status") and flag them for human review.
5. Generate mapping payload ready for user approval in Schema & Mapping Studio:
```json
{
  "file_id": "cust_123",
  "suggested_schema": "Customer",
  "mappings": [
    {
      "source_column": "Client Name",
      "target_field": "full_name",
      "confidence": 0.98,
      "reasoning": "Matches high-cardinality Arabic/English full names."
    }
  ]
}
```
