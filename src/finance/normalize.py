"""Deterministic normalisers for finance values, selected by a field's ``semantic_type``.

Each one returns the stored form of a value or an explicit problem. Nothing is guessed: a status spelling
that is not in the table, or a national ID whose birth date cannot exist, is reported for a person to fix,
never mapped to the closest-looking value.
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from dataclasses import dataclass

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_INVISIBLE = dict.fromkeys(map(ord, "​‌‍‎‏‪‫‬‭‮⁦⁧⁨⁩﻿ "), " ")

# Egyptian governorate codes (digits 8-9 of the national ID); 88 = born abroad
EG_GOVERNORATES = {
    "01": "Cairo", "02": "Alexandria", "03": "Port Said", "04": "Suez", "11": "Damietta", "12": "Dakahlia",
    "13": "Sharqia", "14": "Qalyubia", "15": "Kafr El Sheikh", "16": "Gharbia", "17": "Monufia",
    "18": "Beheira", "19": "Ismailia", "21": "Giza", "22": "Beni Suef", "23": "Faiyum", "24": "Minya",
    "25": "Asyut", "26": "Sohag", "27": "Qena", "28": "Aswan", "29": "Luxor", "31": "Red Sea",
    "32": "New Valley", "33": "Matrouh", "34": "North Sinai", "35": "South Sinai", "88": "Born abroad",
}

# canonical value -> spellings seen in company sheets (Arabic and English); matched after normalising
CANONICAL: dict[str, dict[str, list[str]]] = {
    "cheque_status": {
        "received": ["مستلم", "لم يستحق", "اجل", "آجل", "في الخزينة", "post dated", "postdated", "held", "received", "on hand"],
        "in_collection": ["تحت التحصيل", "مودع", "ارسل للبنك", "deposited", "in collection", "under collection", "sent to bank"],
        "cleared": ["محصل", "تم التحصيل", "مصروف", "تم الصرف", "cleared", "collected", "paid", "honored", "honoured"],
        "bounced": ["مرتد", "راجع", "مرفوض", "ارتد", "returned", "bounced", "dishonored", "dishonoured", "rejected", "unpaid"],
        "re_presented": ["اعادة تقديم", "إعادة تقديم", "معاد تقديمه", "re presented", "represented", "re-presented", "resubmitted"],
        "replaced": ["مستبدل", "تم الاستبدال", "replaced", "swapped"],
        "cancelled": ["ملغي", "ملغى", "الغاء", "cancelled", "canceled", "void", "voided"],
        "postponed": ["مؤجل", "تم التأجيل", "postponed", "deferred", "rescheduled"],
    },
    "payment_method": {
        "cash": ["نقدي", "نقدا", "نقدًا", "كاش", "خزينة", "cash"],
        "transfer": ["تحويل", "تحويل بنكي", "ايداع بنكي", "إيداع بنكي", "انستاباي", "bank transfer", "transfer", "wire", "instapay", "deposit"],
        "cheque": ["شيك", "شيكات", "cheque", "check"],
        "wallet": ["محفظة", "محفظة الكترونية", "فودافون كاش", "اورانج كاش", "wallet", "e-wallet", "vodafone cash"],
        "card": ["فيزا", "بطاقة", "كارت", "card", "visa", "credit card", "debit card"],
        "fawry": ["فوري", "fawry"],
        "direct_debit": ["خصم مباشر", "استقطاع", "direct debit", "salary deduction"],
    },
    "contract_status": {
        "active": ["ساري", "نشط", "قائم", "جاري", "active", "current", "open", "performing"],
        "closed": ["مغلق", "منتهي", "مسدد", "مسدد بالكامل", "closed", "settled", "paid off", "completed", "matured"],
        "early_settled": ["سداد مبكر", "سداد معجل", "early settlement", "early settled", "prepaid"],
        "overdue": ["متأخر", "متاخر", "overdue", "late", "past due", "delinquent"],
        "defaulted": ["متعثر", "متوقف", "defaulted", "default", "npl", "non performing"],
        "written_off": ["معدوم", "شطب", "مشطوب", "written off", "write off", "write-off"],
        "restructured": ["معاد جدولته", "اعادة جدولة", "إعادة جدولة", "مجدول", "restructured", "rescheduled"],
        "cancelled": ["ملغي", "ملغى", "cancelled", "canceled", "rejected"],
    },
    "currency": {
        "EGP": ["جنيه", "جنيه مصري", "ج.م", "جم", "ج", "egp", "le", "l.e", "l.e.", "egyptian pound"],
        "USD": ["دولار", "دولار امريكي", "دولار أمريكي", "$", "usd", "us dollar", "dollar"],
        "EUR": ["يورو", "€", "eur", "euro"],
        "SAR": ["ريال", "ريال سعودي", "sar", "saudi riyal"],
        "AED": ["درهم", "درهم اماراتي", "درهم إماراتي", "aed", "dirham"],
        "GBP": ["جنيه استرليني", "£", "gbp", "pound sterling"],
    },
}


def clean_text(value: object) -> str:
    """Invisible marks, odd spaces and Arabic/Persian digits removed; whitespace collapsed."""
    text = unicodedata.normalize("NFKC", str(value)).translate(_INVISIBLE).translate(_DIGITS)
    return " ".join(text.split())


def loose_key(value: object) -> str:
    """The form two IDs share when they differ only by separators, case, Arabic digits or leading zeros.

    CUST-001, cust 001, CUST_1 and ‏CUST001 all give "CUST1". Used only to *propose* a link that the
    reviewer sees, never to merge or overwrite.
    """
    text = clean_text(value).upper()
    text = re.sub(r"[\s\-_./\\#:]+", "", text)
    return re.sub(r"(?<!\d)0+(?=\d)", "", text)


def build_loose_index(values: set[str]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for v in values:
        index.setdefault(loose_key(v), []).append(v)
    return index


def _fold(text: str) -> str:
    text = clean_text(text).casefold()
    text = re.sub("[إأآا]", "ا", text).replace("ى", "ي").replace("ة", "ه").replace("ـ", "")
    text = re.sub(r"^ال(?=\S)", "", text)  # المرتد = مرتد
    return re.sub(r"[\s\-_./]+", " ", text).strip()


_LOOKUP: dict[str, dict[str, str]] = {
    kind: {_fold(s): canon for canon, spellings in table.items() for s in [canon, *spellings]}
    for kind, table in CANONICAL.items()
}


def canonical_value(kind: str, value: object) -> str | None:
    """Return canonical value for a known spelling, including common Arabic inflections."""
    folded = _fold(str(value))
    canon = _LOOKUP[kind].get(folded)
    if canon is not None:
        return canon
    for suffix in ("ه", "ين", "ات"):
        if folded.endswith(suffix):
            canon = _LOOKUP[kind].get(folded[: -len(suffix)])
            if canon is not None:
                return canon
    return None


@dataclass
class Checked:
    value: str | None
    problem: str | None = None
    severity: str = "CRITICAL"
    error_type: str = "INVALID_FORMAT"


def check_national_id(value: object) -> Checked:
    """Egyptian national ID: 14 digits = century, YYMMDD birth date, governorate, sequence, check digit."""
    digits = re.sub(r"[\s\-]", "", clean_text(value))
    if not re.fullmatch(r"\d{14}", digits):
        return Checked(None, f"National ID '{value}' must be 14 digits.")
    century = {"2": 1900, "3": 2000}.get(digits[0])
    if century is None:
        return Checked(None, f"National ID '{value}': first digit must be 2 (born 1900s) or 3 (born 2000s).")
    try:
        born = datetime.date(century + int(digits[1:3]), int(digits[3:5]), int(digits[5:7]))
    except ValueError:
        return Checked(None, f"National ID '{value}': digits 2-7 are not a real birth date.")
    if born > datetime.date.today():
        return Checked(None, f"National ID '{value}': birth date {born.isoformat()} is in the future.")
    if digits[7:9] not in EG_GOVERNORATES:
        return Checked(None, f"National ID '{value}': '{digits[7:9]}' is not a governorate code.")
    return Checked(digits)


def national_id_facts(digits: str) -> dict[str, str]:
    """Birth date, governorate and sex read from a valid national ID (deterministic, not guessed)."""
    century = 1900 if digits[0] == "2" else 2000
    return {
        "birth_date": datetime.date(century + int(digits[1:3]), int(digits[3:5]), int(digits[5:7])).isoformat(),
        "governorate": EG_GOVERNORATES.get(digits[7:9], ""),
        "sex": "male" if int(digits[12]) % 2 else "female",
    }


def check_mobile(value: object) -> Checked:
    """Egyptian mobile as 01XXXXXXXXX; +20 / 0020 / missing leading zero are accepted forms."""
    digits = re.sub(r"\D", "", clean_text(value))
    if digits.startswith("0020"):
        digits = "0" + digits[4:]
    elif digits.startswith("20") and len(digits) == 12:
        digits = "0" + digits[2:]
    elif len(digits) == 10 and digits.startswith("1"):
        digits = "0" + digits
    if re.fullmatch(r"01[0125]\d{8}", digits):
        return Checked(digits)
    return Checked(clean_text(value), f"'{value}' is not an Egyptian mobile number (01XXXXXXXXX).", "WARNING")


def check_canonical(kind: str, value: object) -> Checked:
    canon = _LOOKUP[kind].get(_fold(str(value)))
    if canon is not None:
        return Checked(canon)
    known = ", ".join(CANONICAL[kind])
    return Checked(
        clean_text(value),
        f"'{value}' is not a known {kind.replace('_', ' ')} (known: {known}). Correct it or add the spelling.",
        error_type="UNKNOWN_VALUE",
    )


SEMANTIC_TYPES = ("eg_national_id", "eg_mobile", *CANONICAL)


def check(semantic_type: str, value: object) -> Checked | None:
    """The normalised value and any problem, or None when the type is not one of ours."""
    if semantic_type == "eg_national_id":
        return check_national_id(value)
    if semantic_type == "eg_mobile":
        return check_mobile(value)
    if semantic_type in CANONICAL:
        return check_canonical(semantic_type, value)
    return None
