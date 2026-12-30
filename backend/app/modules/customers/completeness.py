"""Which tabs of the Customer page still miss required data. A new customer can be submitted for approval once none is left."""
from typing import Any, Callable, List

_BASIC = ("customer_name", "mobile_contact_number", "customer_category")
_ADDRESS = ("address_line1", "city", "country_id")
_PAYMENT = ("vat_registration_number", "tax_area", "accounting_group", "bank_account_name", "bank_name", "bank_account_no")


def _text(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip()


def _of(row: Any, field: str) -> Any:
    return row.get(field) if isinstance(row, dict) else getattr(row, field)


def _addresses_complete(addresses: list) -> bool:
    """A billing address is a must; every address that was added needs its line 1, city and country. Contacts are optional."""
    return any(_text(_of(a, "address_type")) == "billing" for a in addresses) and all(
        _text(_of(a, f)) for a in addresses for f in _ADDRESS
    )


def missing_tabs(get: Callable[[str], Any]) -> List[str]:
    """`get(field)` returns the customer's value; `addresses` is a list of address rows or dicts."""
    business = (_text(get("customer_type")) or "individual") == "business"
    basic = _BASIC + (("company_name",) if business else ("title",))
    complete = {
        "Basic Info": all(_text(get(f)) for f in basic),
        "Address": _addresses_complete(get("addresses") or []),
        "Payment": all(_text(get(f)) for f in _PAYMENT),
    }
    return [tab for tab, ok in complete.items() if not ok]
