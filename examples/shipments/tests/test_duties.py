from decimal import Decimal

import pytest

from shipments.duties import chapter, duty


@pytest.mark.parametrize("code", ["610910", "6109.10", "61091000", "6109.10.0040"])
def test_chapter(code):
    assert chapter(code) == "61"


@pytest.mark.parametrize("code", ["", "61", "6109.1x", "6109100"])
def test_bad_codes(code):
    with pytest.raises(ValueError, match="not an HS code"):
        chapter(code)


@pytest.mark.parametrize(
    ("value", "code", "country", "expected"),
    [("100", "610910", "IN", "12.00"), ("99.99", "851712", "US", "10.00"), ("80", "490199", "IN", "2.40")],
)
def test_duty(value, code, country, expected):
    assert duty(Decimal(value), code, country) == Decimal(expected)


@pytest.mark.parametrize(("country", "limit"), [("GB", 135), ("DE", 150)])
def test_small_parcels_are_duty_free(country, limit):
    assert duty(Decimal(limit), "610910", country) == 0
    assert duty(Decimal(limit) + 1, "610910", country) > 0
