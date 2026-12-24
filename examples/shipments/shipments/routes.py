"""The quickest way for a shipment through ports and warehouses."""

import heapq

DAYS = {
    ("HYD", "BOM"): 1, ("BOM", "DXB"): 3, ("DXB", "LHR"): 1, ("BOM", "RTM"): 19, ("RTM", "LHR"): 2,
    ("LHR", "JFK"): 1, ("BOM", "JFK"): 27,
}  # fmt: skip


def quickest(start: str, end: str, closed: frozenset[str] = frozenset()) -> tuple[int, list[str]]:
    queue = [(0, [start])]
    seen = set()
    while queue:
        days, path = heapq.heappop(queue)
        here = path[-1]
        if here == end:
            return days, path
        if here in seen:
            continue
        seen.add(here)
        for (a, b), leg in DAYS.items():
            if a == here and b not in closed:
                heapq.heappush(queue, (days + leg, [*path, b]))
    raise LookupError(f"no route from {start} to {end}")
