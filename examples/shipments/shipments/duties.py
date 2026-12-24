"""Import duties for a parcel. The rates are made up."""

from decimal import ROUND_HALF_UP, Decimal

DUTY_FREE = {"IN": Decimal(0), "US": Decimal(0), "GB": Decimal(135), "DE": Decimal(150)}
RATES = {"61": Decimal("0.12"), "85": Decimal("0.10"), "95": Decimal("0.05")}


def chapter(hs_code: str) -> str:
    digits = hs_code.replace(".", "")
    if not digits.isdigit() or len(digits) not in (6, 8, 10):
        raise ValueError(f"{hs_code!r} is not an HS code")
    return digits[:2]


def duty(value: Decimal, hs_code: str, country: str) -> Decimal:
    if value <= DUTY_FREE[country]:
        return Decimal("0.00")
    rate = RATES.get(chapter(hs_code), Decimal("0.03"))
    return (value * rate).quantize(Decimal("0.01"), ROUND_HALF_UP)
