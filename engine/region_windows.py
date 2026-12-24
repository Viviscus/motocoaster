"""How a region is cut into windows, and which waypoints each window must visit.

A window runs from one boundary anchor to the next. Anchors marked "via": true are not boundaries but
waypoints inside the window around them (use this for towns on a peninsula, where the route comes in on
one road and leaves on another: both legs must be in the same window, or the route rides the same road
out and back). The region's extreme points (westernmost, southernmost, ...; found by extract_windows.py)
are added as waypoints to the window where they cost the smallest detour.
"""
import math

DIRECTIONS = {  # name: unit vector (east, north)
    "northern": (0, 1), "north-eastern": (1, 1), "eastern": (1, 0), "south-eastern": (1, -1),
    "southern": (0, -1), "south-western": (-1, -1), "western": (-1, 0), "north-western": (-1, 1),
}


def km(p, q):
    """Rough distance in km between two {lat, lon} points."""
    lat0 = math.radians((p["lat"] + q["lat"]) / 2)
    return math.hypot((p["lon"] - q["lon"]) * 111.32 * math.cos(lat0), (p["lat"] - q["lat"]) * 110.54)


def _bbox(points, margin, clip):
    bbox = {"south": min(p["lat"] for p in points) - margin, "north": max(p["lat"] for p in points) + margin,
            "west": min(p["lon"] for p in points) - margin, "east": max(p["lon"] for p in points) + margin}
    for k in ("north", "east"):
        if k in clip:
            bbox[k] = min(bbox[k], clip[k])
    for k in ("south", "west"):
        if k in clip:
            bbox[k] = max(bbox[k], clip[k])
    return bbox


def windows(cfg, extremes=()):
    """List of windows: dict(id, start, end, via, bbox)."""
    a = cfg["anchors"]
    bounds = [i for i, x in enumerate(a) if not x.get("via")]
    out = []
    for k, (i, j) in enumerate(zip(bounds, bounds[1:])):
        members = a[i:j + 1]
        margin = max(x.get("margin_deg", cfg["default_margin_deg"]) for x in members)
        out.append({"id": f"{k:02d}", "start": a[i], "end": a[j], "via": [dict(x) for x in a[i + 1:j]],
                    "margin": margin})
    for e in extremes:
        best = None
        for w in out:
            seq = [w["start"]] + w["via"] + [w["end"]]
            for pos in range(1, len(seq)):
                detour = km(seq[pos - 1], e) + km(e, seq[pos]) - km(seq[pos - 1], seq[pos])
                if best is None or detour < best[0]:
                    best = (detour, w, pos)
        _, w, pos = best
        w["via"].insert(pos - 1, dict(e))
    for w in out:
        roads = [x["road"] for x in (w["start"], w["end"]) if x.get("road")]
        # window_include on the window's first anchor: places the window must reach without visiting them
        # (the bridges inland of an estuary with no crossing near the sea, so the ferry version stays free)
        extra = w["start"].get("window_include", [])
        w["bbox"] = _bbox([w["start"], w["end"]] + roads + w["via"] + extra, w.pop("margin"), cfg.get("clip", {}))
    return out
