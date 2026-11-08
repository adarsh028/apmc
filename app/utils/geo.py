"""Geospatial helpers."""
import math


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    if None in (lat1, lng1, lat2, lng2):
        return 0.0
    r = 6371.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = p2 - p1
    dl = math.radians(float(lng2) - float(lng1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _to_xy(lat, lng, lat0):
    # equirectangular projection in km, good enough for corridor checks
    x = math.radians(float(lng)) * 6371.0 * math.cos(math.radians(lat0))
    y = math.radians(float(lat)) * 6371.0
    return x, y


def point_segment_distance_km(p, a, b) -> float:
    """Distance from point p to segment a-b; each is (lat, lng)."""
    lat0 = (a[0] + b[0] + p[0]) / 3
    px, py = _to_xy(p[0], p[1], lat0)
    ax, ay = _to_xy(a[0], a[1], lat0)
    bx, by = _to_xy(b[0], b[1], lat0)
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(px - cx, py - cy)


def distance_from_route_km(point, route) -> float:
    """Minimum distance from point to a polyline route [(lat,lng), ...]."""
    if not route:
        return 0.0
    if len(route) == 1:
        return haversine_km(point[0], point[1], route[0][0], route[0][1])
    return min(point_segment_distance_km(point, route[i], route[i + 1]) for i in range(len(route) - 1))


def route_length_km(route) -> float:
    return sum(haversine_km(*route[i], *route[i + 1]) for i in range(len(route) - 1))


def interpolate_route(route, steps: int):
    """Evenly spaced points along a polyline (used by the trip simulator)."""
    if len(route) < 2:
        return list(route)
    total = route_length_km(route)
    if total == 0:
        return [route[0]] * steps
    out = []
    for i in range(steps + 1):
        target = total * i / steps
        acc = 0.0
        for j in range(len(route) - 1):
            seg = haversine_km(*route[j], *route[j + 1])
            if acc + seg >= target or j == len(route) - 2:
                t = 0 if seg == 0 else (target - acc) / seg
                t = max(0.0, min(1.0, t))
                lat = route[j][0] + (route[j + 1][0] - route[j][0]) * t
                lng = route[j][1] + (route[j + 1][1] - route[j][1]) * t
                out.append((round(lat, 6), round(lng, 6)))
                break
            acc += seg
    return out
