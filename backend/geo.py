from math import radians, sin, cos, asin, sqrt

MAX_DELIVERY_KM = 12


def distance_km(lat1, lng1, lat2, lng2) -> float:
    """Straight-line distance between two points (haversine formula)."""
    r = 6371.0
    dlat = radians(lat2 - lat1)
    dlng = radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2 * r * asin(sqrt(a))


def delivery_fee_paise(km: float) -> int:
    """Rs 20 base plus Rs 8 per km, capped at Rs 100."""
    return min(2000 + round(km * 800), 10000)


def demo_travel_seconds(km: float) -> int:
    """Short on purpose, so a visitor can watch the whole trip."""
    return int(min(max(30 + km * 8, 30), 90))