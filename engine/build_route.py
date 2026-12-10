"""Build coast-first motorcycle routes for one benchmark.

Usage: python engine/build_route.py benchmarks/portugal-01/config.json data/portugal-01 outputs/portugal-01

Variants
  standard     conventional fastest route (comparison only)
  coastal      public roads + confirmed open tracks, as close to the sea as possible (gravel allowed)
  coastal_paved  like coastal, but avoids unpaved roads (used only where no paved connection exists)
  exploration  coastal, but also using tracks with unconfirmed motorcycle access (internal only)

Data (c) OpenStreetMap contributors, ODbL.
"""
import csv
import json
import math
import os
import sys

import networkx as nx
import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.ops import linemerge, polygonize, substring, unary_union

# ---------------------------------------------------------------- settings
SETTINGS = {
    "estuary_width_m": 400,         # inlets narrower than this are bridged by the generalized shoreline
    "coast_scale_m": 150,           # distance at which the coast penalty doubles
    "coast_penalty_cap_m": 4000,
    "shore_sample_spacing_m": 100,
    "paved_only_unpaved_penalty": 1000,  # paved version: unpaved only if there is no paved way through
}

ROAD_TYPES = {
    "motorway", "trunk", "primary", "secondary", "tertiary",
    "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link",
    "unclassified", "residential", "living_street", "service", "track", "road",
}
SPEED_KMH = {
    "motorway": 110, "trunk": 90, "primary": 75, "secondary": 65, "tertiary": 55,
    "unclassified": 45, "residential": 30, "living_street": 10, "service": 20,
    "track": 15, "road": 35,
}
# smaller roads are preferred: multiplier on cost
CLASS_FACTOR = {
    "motorway": 6.0, "trunk": 3.0, "primary": 2.0, "secondary": 1.5, "tertiary": 1.2,
    "unclassified": 1.0, "residential": 1.0, "living_street": 1.2, "service": 1.0,
    "track": 1.0, "road": 1.0,
}
RESTRICTIVE = {"no", "private", "agricultural", "forestry", "delivery", "permit",
               "military", "emergency", "official", "use_sidepath"}
UNCLEAR = {"customers", "discouraged", "unknown"}
ALLOWING = {"yes", "designated", "permissive", "destination", "public"}
UNPAVED = {"unpaved", "gravel", "fine_gravel", "compacted", "dirt", "earth", "ground",
           "sand", "grass", "mud", "pebblestone", "rock", "woodchips", "shells"}
SERVICE_EXCLUDED = {"driveway", "parking_aisle", "drive-through", "emergency_access", "slipway"}
BARRIER_BLOCKING = {"bollard", "block", "jersey_barrier", "kissing_gate", "stile", "turnstile",
                    "full-height_turnstile", "cycle_barrier", "log", "fence", "wall", "ditch",
                    "debris", "height_restrictor"}
BARRIER_UNCLEAR = {"gate", "lift_gate", "swing_gate", "chain", "sliding_gate", "barrier_board"}

STATUS_ORDER = {"public": 0, "confirmed": 1, "unverified": 2}


def base_class(highway):
    return highway[:-5] if highway.endswith("_link") else highway


def access_value(tags):
    for key in ("motorcycle", "motor_vehicle", "vehicle", "access"):
        if key in tags:
            return tags[key].split(";")[0].strip()
    return None


def classify(tags):
    """Return (status, reason). status: public | confirmed | unverified | prohibited | excluded"""
    hw = tags.get("highway")
    if hw not in ROAD_TYPES:
        return "excluded", "not a road for motor vehicles"
    if tags.get("area") == "yes":
        return "excluded", "area"
    val = access_value(tags)
    if val in RESTRICTIVE:
        return "prohibited", f"access={val}"
    if hw == "service" and tags.get("service") in SERVICE_EXCLUDED and val not in ALLOWING:
        return "excluded", f"service={tags.get('service')}"
    if hw == "track":
        if val in ALLOWING:
            return "confirmed", f"track, access={val}"
        return "unverified", "track without motor vehicle access tag"
    if val in UNCLEAR:
        return "unverified", f"access={val}"
    return "public", "public road"


def is_unpaved(tags):
    s = tags.get("surface")
    if s:
        return s.split(";")[0] in UNPAVED
    if tags.get("tracktype") in {"grade2", "grade3", "grade4", "grade5"}:
        return True
    return tags.get("highway") == "track"


def oneway_dir(tags):
    ow = tags.get("oneway:motorcycle", tags.get("oneway"))
    if ow in {"yes", "1", "true"} or (ow is None and tags.get("junction") in {"roundabout", "circular"}):
        return 1
    if ow == "-1":
        return -1
    return 0


# ---------------------------------------------------------------- geometry
class Proj:
    def __init__(self, crs):
        self.fwd = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
        self.inv = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)

    def xy(self, lon, lat):
        return self.fwd.transform(lon, lat)

    def lonlat(self, x, y):
        return self.inv.transform(x, y)


def build_shoreline(coast_ways, bbox_poly, proj):
    lines = []
    for w in coast_ways:
        pts = [proj.xy(g["lon"], g["lat"]) for g in w["geometry"]]
        if len(pts) >= 2:
            lines.append(LineString(pts))
    # node the full coastline with the bbox boundary so both share exact intersection points
    faces = polygonize(unary_union(lines + [bbox_poly.boundary]))
    polys = [f for f in faces if bbox_poly.buffer(1).contains(f)]
    tree = shapely.STRtree(polys)
    sea_votes = np.zeros(len(polys))
    land_votes = np.zeros(len(polys))
    # vote with the original OSM way directions (unary_union may reverse lines)
    for line in lines:
        coords = np.asarray(line.coords)
        step = max(1, len(coords) // 200)
        for i in range(0, len(coords) - 1, step):
            (x1, y1), (x2, y2) = coords[i], coords[i + 1]
            dx, dy = x2 - x1, y2 - y1
            n = math.hypot(dx, dy)
            if n < 1:
                continue
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            rx, ry = dy / n * 5, -dx / n * 5  # right-hand normal: sea side in OSM
            for (px, py), votes in (((mx + rx, my + ry), sea_votes), ((mx - rx, my - ry), land_votes)):
                for idx in tree.query(Point(px, py), predicate="within"):
                    votes[idx] += 1
    sea_parts = [p for p, s, l in zip(polys, sea_votes, land_votes) if s > l]
    sea = unary_union(sea_parts)
    w = SETTINGS["estuary_width_m"] / 2
    opened = sea.buffer(-w).buffer(w)
    parts = opened.geoms if hasattr(opened, "geoms") else [opened]
    # drop islands (holes) and small enclosed water bodies
    gen_sea = unary_union([Polygon(p.exterior) for p in parts if p.area > 1e6])
    edge_zone = bbox_poly.exterior.buffer(w + 5)
    shore = gen_sea.boundary.difference(edge_zone)
    shore = linemerge(shore) if not isinstance(shore, LineString) else shore
    if isinstance(shore, MultiLineString):
        shore = max(shore.geoms, key=lambda g: g.length)
    return sea, gen_sea, shore


# ---------------------------------------------------------------- graph
def build_graph(ways, barrier_nodes, proj, shore):
    G = nx.DiGraph()
    node_xy = {}
    edges = []
    for w in ways:
        tags = w.get("tags", {})
        if "highway" not in tags:
            continue
        status, reason = classify(tags)
        if status in {"excluded", "prohibited"}:
            continue
        hw = tags["highway"]
        cls = base_class(hw)
        unpaved = is_unpaved(tags)
        direction = oneway_dir(tags)
        nodes = w["nodes"]
        geom = w["geometry"]
        for i in range(len(nodes) - 1):
            a, b = nodes[i], nodes[i + 1]
            pa = proj.xy(geom[i]["lon"], geom[i]["lat"])
            pb = proj.xy(geom[i + 1]["lon"], geom[i + 1]["lat"])
            node_xy[a], node_xy[b] = pa, pb
            length = math.dist(pa, pb)
            if length <= 0:
                continue
            edges.append(dict(u=a, v=b, way=w["id"], tags=tags, cls=cls, status=status, reason=reason,
                              unpaved=unpaved, dir=direction, length=length,
                              mid=((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)))
    # barriers
    blocked = {n["id"] for n in barrier_nodes
               if n.get("tags", {}).get("barrier") in BARRIER_BLOCKING and access_value(n["tags"]) not in ALLOWING}
    unclear = {n["id"] for n in barrier_nodes
               if n.get("tags", {}).get("barrier") in BARRIER_UNCLEAR and access_value(n["tags"]) not in ALLOWING}
    mids = shapely.points(np.array([e["mid"] for e in edges]))
    dists = shapely.distance(mids, shore)
    for e, d in zip(edges, dists):
        if e["u"] in blocked or e["v"] in blocked:
            continue
        if (e["u"] in unclear or e["v"] in unclear) and e["status"] == "public":
            e = dict(e, status="unverified", reason="gate or chain on this road")
        e["coast_d"] = float(d)
        pairs = [(e["u"], e["v"])] if e["dir"] == 1 else [(e["v"], e["u"])] if e["dir"] == -1 else [(e["u"], e["v"]), (e["v"], e["u"])]
        for u, v in pairs:
            if G.has_edge(u, v) and G[u][v]["length"] <= e["length"]:
                continue
            G.add_edge(u, v, **e)
    nx.set_node_attributes(G, {n: node_xy[n] for n in G.nodes if n in node_xy}, "xy")
    return G


def edge_cost(variant):
    s = SETTINGS
    allowed = {"standard": {"public", "confirmed"}, "coastal": {"public", "confirmed"},
               "coastal_paved": {"public", "confirmed"},
               "exploration": {"public", "confirmed", "unverified"}}[variant]

    def cost(u, v, e):
        if e["status"] not in allowed:
            return None
        speed = SPEED_KMH.get(e["cls"], 30) * (0.6 if e["unpaved"] else 1.0)
        if variant == "standard":
            return e["length"] / speed
        d = min(e["coast_d"], s["coast_penalty_cap_m"])
        c = e["length"] * CLASS_FACTOR.get(e["cls"], 1.0) * (1 + (d / s["coast_scale_m"]) ** 2)
        if variant == "coastal_paved" and e["unpaved"]:
            c *= s["paved_only_unpaved_penalty"]
        return c
    return cost


def nearest_node(G, xy, allowed_status):
    best, best_d = None, float("inf")
    for u, v, e in G.edges(data=True):
        if e["status"] not in allowed_status:
            continue
        for n in (u, v):
            d = math.dist(G.nodes[n]["xy"], xy)
            if d < best_d:
                best, best_d = n, d
    return best, best_d


# ---------------------------------------------------------------- outputs
def path_edges(G, path):
    return [G[a][b] for a, b in zip(path, path[1:])]


def group_by_way(edges, G, path, proj):
    groups = []
    for i, e in enumerate(edges):
        a, b = path[i], path[i + 1]
        if groups and groups[-1]["way"] == e["way"]:
            g = groups[-1]
            g["coords"].append(G.nodes[b]["xy"])
            g["length"] += e["length"]
            g["dsum"] += e["coast_d"] * e["length"]
        else:
            groups.append(dict(way=e["way"], tags=e["tags"], cls=e["cls"], status=e["status"], reason=e["reason"],
                               unpaved=e["unpaved"], coords=[G.nodes[a]["xy"], G.nodes[b]["xy"]],
                               length=e["length"], dsum=e["coast_d"] * e["length"]))
    for g in groups:
        g["lonlat"] = [proj.lonlat(x, y) for x, y in g["coords"]]
        g["mean_d"] = g["dsum"] / g["length"]
    return groups


def metrics(G, path, groups, shore_pts, variant):
    edges = path_edges(G, path)
    line = LineString([G.nodes[n]["xy"] for n in path])
    total = sum(e["length"] for e in edges)
    hours = sum(e["length"] / 1000 / (SPEED_KMH.get(e["cls"], 30) * (0.6 if e["unpaved"] else 1)) for e in edges)
    d_shore = shapely.distance(shore_pts, line)
    by_class, by_status = {}, {}
    for e in edges:
        by_class[e["cls"]] = by_class.get(e["cls"], 0) + e["length"] / 1000
        by_status[e["status"]] = by_status.get(e["status"], 0) + e["length"] / 1000
    within = lambda m: sum(e["length"] for e in edges if e["coast_d"] <= m) / total
    # inland stretches: continuous runs more than 1 km from the shore
    inland, run = [], None
    for e in edges:
        if e["coast_d"] > 1000:
            run = run or dict(km=0, max_d=0, names=set())
            run["km"] += e["length"] / 1000
            run["max_d"] = max(run["max_d"], e["coast_d"])
            if e["tags"].get("name") or e["tags"].get("ref"):
                run["names"].add(e["tags"].get("ref") or e["tags"].get("name"))
        elif run:
            inland.append(run)
            run = None
    if run:
        inland.append(run)
    return {
        "variant": variant,
        "length_km": round(total / 1000, 1),
        "riding_time_h": round(hours, 2),
        "average_speed_kmh": round(total / 1000 / hours, 1),
        "shoreline_coverage": {
            "within_500m": round(float((d_shore <= 500).mean()), 3),
            "within_1km": round(float((d_shore <= 1000).mean()), 3),
            "median_gap_m": round(float(np.median(d_shore))),
            "shore_points": int(len(d_shore)),
        },
        "route_near_sea": {
            "share_within_100m": round(within(100), 3),
            "share_within_500m": round(within(500), 3),
            "share_within_1km": round(within(1000), 3),
            "mean_distance_m": round(sum(e["coast_d"] * e["length"] for e in edges) / total),
        },
        "km_by_road_class": {k: round(v, 2) for k, v in sorted(by_class.items(), key=lambda kv: -kv[1])},
        "km_by_access_status": {k: round(v, 2) for k, v in by_status.items()},
        "km_unpaved": round(sum(e["length"] for e in edges if e["unpaved"]) / 1000, 2),
        "km_surface_unknown": round(sum(e["length"] for e in edges if "surface" not in e["tags"] and "tracktype" not in e["tags"]) / 1000, 2),
        "inland_stretches": [dict(km=round(r["km"], 1), max_distance_m=round(r["max_d"]), roads=sorted(r["names"]))
                             for r in inland if r["km"] >= 0.5],
        "osm_ways": len({g["way"] for g in groups}),
    }


def write_gpx(path, name, groups):
    pts = []
    for g in groups:
        for i, (lon, lat) in enumerate(g["lonlat"]):
            if pts and i == 0:
                continue
            pts.append(f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}"/>')
    with open(path, "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<gpx version="1.1" creator="Motocoaster" xmlns="http://www.topografix.com/GPX/1/1">\n'
                f'  <metadata><name>{name}</name><copyright author="OpenStreetMap contributors">'
                '<license>https://opendatacommons.org/licenses/odbl/</license></copyright></metadata>\n'
                f'  <trk><name>{name}</name><trkseg>\n' + "\n".join(pts) + "\n  </trkseg></trk>\n</gpx>\n")


def write_audit(path, groups):
    with open(path, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["sequence", "osm_way", "osm_link", "name", "ref", "highway", "surface", "unpaved",
                     "smoothness", "access_status", "access_reason", "meters", "from_lat", "from_lon", "to_lat", "to_lon",
                     "mean_distance_to_shore_m"])
        for i, g in enumerate(groups, 1):
            t = g["tags"]
            (lon1, lat1), (lon2, lat2) = g["lonlat"][0], g["lonlat"][-1]
            wr.writerow([i, g["way"], f"https://www.openstreetmap.org/way/{g['way']}", t.get("name", ""),
                         t.get("ref", ""), t.get("highway"), t.get("surface", ""), g["unpaved"], t.get("smoothness", ""), g["status"],
                         g["reason"], round(g["length"]), f"{lat1:.6f}", f"{lon1:.6f}", f"{lat2:.6f}",
                         f"{lon2:.6f}", round(g["mean_d"])])


def features(groups, variant):
    out = []
    for g in groups:
        t = g["tags"]
        out.append({"type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": [[round(x, 6), round(y, 6)] for x, y in g["lonlat"]]},
                    "properties": {"variant": variant, "osm_way": g["way"], "name": t.get("name") or t.get("ref") or "",
                                   "highway": t.get("highway"), "surface": t.get("surface", ""),
                                   "unpaved": g["unpaved"], "smoothness": t.get("smoothness", ""), "status": g["status"], "reason": g["reason"],
                                   "meters": round(g["length"]), "distance_to_shore_m": round(g["mean_d"])}})
    return out


def write_basemap(path, sea, ways, proj):
    """Sea polygon and every road, grouped by kind, for drawing a map without tiles."""
    def ll(geom):
        return shapely.transform(geom, lambda a: np.array([proj.lonlat(x, y) for x, y in a]))
    feats = []
    sea_ll = ll(sea.simplify(15))
    feats.append({"type": "Feature", "geometry": json.loads(shapely.to_geojson(shapely.set_precision(sea_ll, 1e-5))),
                  "properties": {"kind": "sea"}})
    groups = {}
    for w in ways:
        tags = w.get("tags", {})
        if "highway" not in tags:
            continue
        status, _ = classify(tags)
        if status == "excluded":
            continue
        cls = base_class(tags["highway"])
        kind = ("main" if cls in {"motorway", "trunk", "primary", "secondary", "tertiary"} else
                "track_" + status if cls == "track" else "minor_" + ("closed" if status == "prohibited" else "open"))
        line = LineString([(g["lon"], g["lat"]) for g in w["geometry"]]).simplify(0.00005)
        groups.setdefault(kind, []).append([[round(x, 5), round(y, 5)] for x, y in line.coords])
    for kind, lines in groups.items():
        feats.append({"type": "Feature", "geometry": {"type": "MultiLineString", "coordinates": lines},
                      "properties": {"kind": kind}})
    json.dump({"type": "FeatureCollection", "features": feats}, open(path, "w"), separators=(",", ":"))


# ---------------------------------------------------------------- main
def main():
    config_path, data_dir, out_dir = sys.argv[1:4]
    config = json.load(open(config_path))
    proj = Proj(config["projected_crs"])
    raw = json.load(open(os.path.join(data_dir, "osm.json")))
    ways = [e for e in raw["elements"] if e["type"] == "way"]
    barrier_nodes = [e for e in raw["elements"] if e["type"] == "node" and "barrier" in e.get("tags", {})]
    coast_ways = [w for w in ways if w.get("tags", {}).get("natural") == "coastline"]

    b = config["bbox"]
    ring = [(b["west"], b["south"]), (b["east"], b["south"]), (b["east"], b["north"]), (b["west"], b["north"])]
    dense = []
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        for k in range(50):
            dense.append(proj.xy(x1 + (x2 - x1) * k / 50, y1 + (y2 - y1) * k / 50))
    bbox_poly = Polygon(dense)

    sea, gen_sea, shore_full = build_shoreline(coast_ways, bbox_poly, proj)
    start_xy = proj.xy(config["start"]["lon"], config["start"]["lat"])
    end_xy = proj.xy(config["end"]["lon"], config["end"]["lat"])
    s0, s1 = sorted([shore_full.project(Point(start_xy)), shore_full.project(Point(end_xy))])
    shore = substring(shore_full, s0, s1)
    spacing = SETTINGS["shore_sample_spacing_m"]
    shore_pts = shapely.points([shore.interpolate(d).coords[0] for d in np.arange(0, shore.length, spacing)])

    G = build_graph(ways, barrier_nodes, proj, shore_full)
    os.makedirs(out_dir, exist_ok=True)
    all_features, all_metrics = [], {}
    for variant in ("standard", "coastal", "coastal_paved", "exploration"):
        allowed = {"public", "confirmed", "unverified"} if variant == "exploration" else {"public", "confirmed"}
        a, da = nearest_node(G, start_xy, allowed)
        z, dz = nearest_node(G, end_xy, allowed)
        path = nx.shortest_path(G, a, z, weight=edge_cost(variant))
        groups = group_by_way(path_edges(G, path), G, path, proj)
        m = metrics(G, path, groups, shore_pts, variant)
        m["snap_distance_m"] = {"start": round(da), "end": round(dz)}
        all_metrics[variant] = m
        all_features += features(groups, variant)
        write_audit(os.path.join(out_dir, f"audit_{variant}.csv"), groups)
        if variant == "coastal":
            write_gpx(os.path.join(out_dir, "coastal_gravel.gpx"), f"Motocoaster {config['name']} (gravel allowed)", groups)
        if variant == "coastal_paved":
            write_gpx(os.path.join(out_dir, "coastal_paved.gpx"), f"Motocoaster {config['name']} (paved)", groups)
        print(f"{variant:14s} {m['length_km']:6.1f} km  {m['riding_time_h']:4.1f} h  "
              f"coverage 500m {m['shoreline_coverage']['within_500m']:.0%}  1km {m['shoreline_coverage']['within_1km']:.0%}  "
              f"unpaved {m['km_unpaved']:.1f} km  unverified {m['km_by_access_status'].get('unverified', 0):.1f} km")

    shore_ll = [[round(c, 6) for c in proj.lonlat(x, y)] for x, y in shore.coords]
    all_features.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": shore_ll},
                         "properties": {"variant": "shoreline"}})
    json.dump({"type": "FeatureCollection", "features": all_features},
              open(os.path.join(out_dir, "routes.geojson"), "w"), separators=(",", ":"))
    write_basemap(os.path.join(out_dir, "basemap.geojson"), sea, ways, proj)
    all_metrics["settings"] = SETTINGS
    all_metrics["benchmark"] = {k: config[k] for k in ("id", "name", "start", "end", "reference")}
    json.dump(all_metrics, open(os.path.join(out_dir, "metrics.json"), "w"), indent=2)


if __name__ == "__main__":
    main()
