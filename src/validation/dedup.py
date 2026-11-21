"""Entity Reconciliation, Matching & Deduplication Engine."""

import hashlib
import json
from typing import Any
from pydantic import BaseModel, Field


class ReconciliationDiff(BaseModel):
    row_index: int
    external_key: str
    action: str  # NEW, UNCHANGED, UPDATE, POTENTIAL_DUPLICATE
    existing_entity_id: str | None = None
    changed_fields: dict[str, dict[str, Any]] = Field(default_factory=dict)  # {field: {old: ..., new: ...}}
    requires_human_review: bool = False


class EntityDeduplicator:
    def compute_composite_key(self, row: dict[str, Any], key_fields: list[str]) -> str:
        """Generate deterministic hash from candidate primary key fields."""
        key_parts = [str(row.get(f) or "").strip().lower() for f in key_fields]
        composite_raw = "|".join(key_parts)
        return hashlib.sha256(composite_raw.encode("utf-8")).hexdigest()

    def reconcile_batch(
        self,
        incoming_rows: list[dict[str, Any]],
        key_fields: list[str],
        existing_entities: dict[str, dict[str, Any]],  # {external_key: attributes_dict}
    ) -> list[ReconciliationDiff]:
        """Classify each row as NEW, UNCHANGED, or UPDATE without silent destructive overwrites."""
        results: list[ReconciliationDiff] = []

        for idx, row in enumerate(incoming_rows, start=1):
            comp_key = self.compute_composite_key(row, key_fields)

            if comp_key not in existing_entities:
                results.append(
                    ReconciliationDiff(
                        row_index=idx,
                        external_key=comp_key,
                        action="NEW",
                        requires_human_review=False,
                    )
                )
            else:
                existing_attrs = existing_entities[comp_key]
                diffs: dict[str, dict[str, Any]] = {}

                for k, new_v in row.items():
                    if k.startswith("_"):
                        continue
                    old_v = existing_attrs.get(k)
                    # Convert to string for stable comparison
                    if str(old_v) != str(new_v):
                        diffs[k] = {"old": old_v, "new": new_v}

                if not diffs:
                    results.append(
                        ReconciliationDiff(
                            row_index=idx,
                            external_key=comp_key,
                            action="UNCHANGED",
                            requires_human_review=False,
                        )
                    )
                else:
                    results.append(
                        ReconciliationDiff(
                            row_index=idx,
                            external_key=comp_key,
                            action="UPDATE",
                            changed_fields=diffs,
                            requires_human_review=True,  # Human review required for changing financial data
                        )
                    )

        return results


entity_deduplicator = EntityDeduplicator()
