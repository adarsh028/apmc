"""GPS adapter. Real trackers/phones post points to /tracking API; the simulator replays a route."""
import random

from app.utils.geo import interpolate_route


def simulate_trip(route, steps=12, deviate_at=None, deviation_deg=0.15, jitter=0.002):
    """Yield (lat, lng) points along the route. Optionally inject a deviation at step index."""
    pts = interpolate_route(route, steps)
    for i, (lat, lng) in enumerate(pts):
        lat += random.uniform(-jitter, jitter)
        lng += random.uniform(-jitter, jitter)
        if deviate_at is not None and i == deviate_at:
            lat += deviation_deg
            lng += deviation_deg
        yield round(lat, 6), round(lng, 6)
