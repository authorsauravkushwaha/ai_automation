"""Deterministic, assumption-driven unit economics; no financial transactions."""

import re
from decimal import ROUND_CEILING, Decimal, InvalidOperation


def unit_economics(price: str, variable_cost: str, fixed_cost: str) -> dict:
    """Calculate contribution and break-even units for a single product and period."""
    values = []
    for raw in (price, variable_cost, fixed_cost):
        if not isinstance(raw, str) or not re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", raw):
            raise ValueError("Amounts must be non-negative numbers with at most two decimal places")
        try:
            values.append(Decimal(raw))
        except InvalidOperation as exc:
            raise ValueError("Invalid amount") from exc
    price_d, variable_d, fixed_d = values
    contribution = price_d - variable_d
    units = None
    if fixed_d == 0:
        units = 0
    elif contribution > 0:
        units = int((fixed_d / contribution).to_integral_value(rounding=ROUND_CEILING))
    note = "Same currency and period assumed; excludes costs not supplied, taxes, financing and demand uncertainty. Not a profit forecast."
    if fixed_d == 0 and contribution < 0:
        note += " Zero sales break even, but each unit sold loses money."
    return {
        "price_per_unit": str(price_d), "variable_cost_per_unit": str(variable_d),
        "fixed_cost_per_period": str(fixed_d), "contribution_per_unit": str(contribution),
        "break_even_units": units,
        "note": note,
    }
