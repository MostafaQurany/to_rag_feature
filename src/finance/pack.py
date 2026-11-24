"""Ready-made schemas for a financing company, linked by keys and references.

Installed on request (POST /schemas/packs/finance); a tenant keeps any schema it already has under the
same name. Import order follows the references: customers, then contracts (and guarantors), then the
installment schedule, payments and cheques. Rates and other terms are never filled in when a file does
not state them: they are simply optional fields.
"""

from __future__ import annotations

from decimal import Decimal

from src.schemas.registry import SchemaDefinitionDTO, SchemaFieldDTO

PACK_DESCRIPTION = "Finance pack"


def _money(name: str, required: bool = False) -> SchemaFieldDTO:
    return SchemaFieldDTO(
        field_name=name, data_type="NUMERIC", precision=18, scale=2, min_value=Decimal(0), is_required=required
    )


def _ref(name: str, schema: str, field: str, required: bool = True) -> SchemaFieldDTO:
    return SchemaFieldDTO(
        field_name=name, data_type="STRING", is_required=required, references_schema=schema, references_field=field
    )


FINANCE_SCHEMAS: list[SchemaDefinitionDTO] = [
    SchemaDefinitionDTO(
        name="FinCustomer",
        description=f"{PACK_DESCRIPTION}: borrower (person or company)",
        fields=[
            SchemaFieldDTO(field_name="customer_id", data_type="STRING", is_required=True, is_key=True),
            SchemaFieldDTO(field_name="full_name", data_type="STRING", is_required=True),
            SchemaFieldDTO(field_name="national_id", data_type="STRING", semantic_type="eg_national_id"),
            SchemaFieldDTO(field_name="mobile", data_type="STRING", semantic_type="eg_mobile"),
            SchemaFieldDTO(field_name="address", data_type="STRING"),
            SchemaFieldDTO(field_name="branch", data_type="STRING"),
        ],
    ),
    SchemaDefinitionDTO(
        name="FinContract",
        description=f"{PACK_DESCRIPTION}: loan / financing contract",
        fields=[
            SchemaFieldDTO(field_name="contract_number", data_type="STRING", is_required=True, is_key=True),
            _ref("customer_id", "FinCustomer", "customer_id"),
            _money("principal", required=True),
            SchemaFieldDTO(field_name="currency", data_type="STRING", semantic_type="currency"),
            SchemaFieldDTO(
                field_name="interest_rate", data_type="NUMERIC", precision=9, scale=6, min_value=Decimal(0)
            ),
            SchemaFieldDTO(field_name="tenor_months", data_type="INTEGER", min_value=Decimal(1)),
            SchemaFieldDTO(field_name="start_date", data_type="DATE"),
            SchemaFieldDTO(field_name="end_date", data_type="DATE"),
            SchemaFieldDTO(field_name="product", data_type="STRING"),
            SchemaFieldDTO(field_name="branch", data_type="STRING"),
            SchemaFieldDTO(field_name="officer", data_type="STRING"),
            SchemaFieldDTO(field_name="status", data_type="STRING", semantic_type="contract_status"),
        ],
    ),
    SchemaDefinitionDTO(
        name="FinGuarantor",
        description=f"{PACK_DESCRIPTION}: guarantor of a contract",
        fields=[
            SchemaFieldDTO(field_name="guarantee_id", data_type="STRING", is_required=True, is_key=True),
            _ref("contract_number", "FinContract", "contract_number"),
            SchemaFieldDTO(field_name="full_name", data_type="STRING", is_required=True),
            SchemaFieldDTO(field_name="national_id", data_type="STRING", semantic_type="eg_national_id"),
            SchemaFieldDTO(field_name="mobile", data_type="STRING", semantic_type="eg_mobile"),
            SchemaFieldDTO(field_name="relation", data_type="STRING"),
        ],
    ),
    SchemaDefinitionDTO(
        name="FinInstallment",
        description=f"{PACK_DESCRIPTION}: installment schedule line",
        fields=[
            SchemaFieldDTO(field_name="installment_id", data_type="STRING", is_required=True, is_key=True),
            _ref("contract_number", "FinContract", "contract_number"),
            SchemaFieldDTO(field_name="installment_no", data_type="INTEGER", is_required=True, min_value=Decimal(1)),
            SchemaFieldDTO(field_name="due_date", data_type="DATE", is_required=True),
            _money("principal_part"),
            _money("interest_part"),
            _money("fees_part"),
            _money("amount_due", required=True),
        ],
    ),
    SchemaDefinitionDTO(
        name="FinPayment",
        description=f"{PACK_DESCRIPTION}: payment / receipt",
        fields=[
            SchemaFieldDTO(field_name="receipt_number", data_type="STRING", is_required=True, is_key=True),
            _ref("contract_number", "FinContract", "contract_number"),
            SchemaFieldDTO(field_name="payment_date", data_type="DATE", is_required=True),
            _money("amount", required=True),
            SchemaFieldDTO(field_name="method", data_type="STRING", semantic_type="payment_method"),
            SchemaFieldDTO(field_name="installment_no", data_type="INTEGER", min_value=Decimal(1)),
            SchemaFieldDTO(field_name="cheque_number", data_type="STRING"),
        ],
    ),
    SchemaDefinitionDTO(
        name="FinCheque",
        description=f"{PACK_DESCRIPTION}: post-dated cheque",
        fields=[
            # a cheque is identified by its number at its bank: the same number at two banks is two cheques
            SchemaFieldDTO(field_name="cheque_number", data_type="STRING", is_required=True, is_key=True),
            SchemaFieldDTO(field_name="bank", data_type="STRING", is_required=True, is_key=True),
            SchemaFieldDTO(field_name="bank_branch", data_type="STRING"),
            SchemaFieldDTO(field_name="account_number", data_type="STRING"),
            _money("amount", required=True),
            SchemaFieldDTO(field_name="due_date", data_type="DATE", is_required=True),
            SchemaFieldDTO(field_name="drawer_name", data_type="STRING"),
            _ref("contract_number", "FinContract", "contract_number"),
            SchemaFieldDTO(field_name="installment_no", data_type="INTEGER", min_value=Decimal(1)),
            SchemaFieldDTO(field_name="status", data_type="STRING", is_required=True, semantic_type="cheque_status"),
        ],
    ),
]
