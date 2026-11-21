# Data Quality & Validation Rules

1. **Two-Tier Validation Framework**:
   - **Tier 1 (Deterministic)**:
     - Data type validation (Integer, Float, Date, Email, Phone).
     - Required field constraints.
     - Range checks (e.g., `loan_amount > 0`).
     - Duplicate detection (exact hash and composite keys).
   - **Tier 2 (AI-Assisted Diagnostics)**:
     - Anomaly detection (outliers in distribution).
     - Ambiguous column headers (e.g., distinguishing "Outstanding Balance" from "Original Balance").
     - Fuzzy matching for duplicate entities (e.g. "Ahmed Mohamed" vs "Ahmed M.").

2. **Approval States**:
   - `PENDING_REVIEW`: Initial state after automated extraction and Tier 1 validation.
   - `NEEDS_CORRECTION`: Contains blocking validation errors.
   - `APPROVED`: User signed off on staging records; ready for production database insertion.
   - `REJECTED`: Discarded import.
