import pytest

from shipments.routes import quickest


@pytest.mark.parametrize(
    ("start", "end", "days"), [("HYD", "BOM", 1), ("HYD", "LHR", 5), ("HYD", "JFK", 6), ("BOM", "RTM", 19)]
)
def test_quickest(start, end, days):
    assert quickest(start, end)[0] == days


def test_goes_around_a_closed_port():
    assert quickest("HYD", "LHR", closed=frozenset({"DXB"})) == (22, ["HYD", "BOM", "RTM", "LHR"])


def test_no_route():
    with pytest.raises(LookupError):
        quickest("JFK", "HYD")
