"""Where a shipment is. Scans can arrive late and more than once."""

ORDER = ["created", "picked_up", "in_customs", "released", "delivered"]


def latest(scans: list[dict]) -> str:
    unique = {scan["id"]: scan for scan in scans}
    return max(unique.values(), key=lambda scan: (scan["time"], ORDER.index(scan["status"])))["status"]


def customs_hours(scans: list[dict]) -> float:
    times = {scan["status"]: scan["time"] for scan in scans}
    return (times["released"] - times["in_customs"]) / 3600
