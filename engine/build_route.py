"""Build coast-first motorcycle routes for one benchmark.

Usage: python engine/build_route.py benchmarks/portugal-01/config.json data/portugal-01 outputs/portugal-01

Variants
  standard     conventional fastest route (comparison only)
  coastal_<surface>_<ferry>
               public roads + confirmed open tracks, as close to the sea as possible
               surface: gravel (unpaved allowed) | paved (unpaved only where nothing else connects)
               ferry:   land (never a ferry) | ferry (short car ferries allowed where they beat a detour)
  exploration  coastal, but also using tracks with unconfirmed motorcycle access (internal only)

Data (c) OpenStreetMap contributors, ODbL.
"""
import csv
import gzip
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
    "coast_flat_m": 400,            # everything this close to the sea counts as equally close (no chasing single streets)
    "coast_penalty_cap_m": 60000,          # effectively no cap: further from the sea is always worse
    "shore_sample_spacing_m": 100,
    "pull_coast_m": 400,            # second pass: overland roads (not town streets) this close to the sea count as "by the sea"
    "pull_inlet_max_m": 1500,       # ... unless the road is this far from the open coast (inside an inlet)
    "pull_gap_m": 1500,             # ... and are worth a look where the route passes further away than this
    "pull_rejoin_m": 6000,          # the detour leaves and rejoins the route this far before and after
    "pull_max_extra_m": 15000,      # longest detour taken in
    "pull_min_share": 0.6,          # at least this share of the extra distance must be new road by the sea
    "pull_loop_min_share": 0.6,     # ... and this share for a loop that leaves and rejoins the route at the same point
    "pull_candidates": 30,          # places tried per round
    "pull_max_per_window": 8,
    "ferry_max_km": 35,             # longer ferry routes are voyages along the coast, not crossings
    "prune_inland_m": 4000,
    "big_graph_edges": 500000,      # above this, also service roads, tracks and unclassified roads ...
    "prune_inland_big_m": 4000,     # ... further inland than this are left out         # town streets, driveways and parking aisles further from the sea are left out
    "dewiggle_m": 2000,             # clean-up: a detour off a road and back onto it within this distance is ridden straight
    "town_detour_max_m": 10000,     # clean-up: a detour off a main road through town streets and back onto it ...
    "town_detour_share": 0.6,       # ... that is at least this share town streets ...
    "seafront_m": 150,              # ... and not mostly a seafront (this close to the waterline) is ridden on the main road
    "doubled_tol_m": 40,            # two stretches of the route this close together count as the same road ridden twice
    "reuse_penalty": 30,            # riding a road a second time (out and back to a waypoint) costs this much more
    "via_snap_max_m": 2000,         # a waypoint further than this from a paved public road is skipped
    "paved_only_unpaved_penalty": 1000,  # paved version: unpaved only if there is no paved way through
    "ferry_fixed_cost": 30000,           # per crossing, in coast-cost metres: a ferry must save a real detour
    "ferry_cost_per_m": 3.0,
    "ferry_wait_h": 0.5,                 # added to travel time per crossing
    "ferry_link_max_m": 1000,            # connect a ferry end to the nearest road within this distance
    "ferry_terminal_radius_m": 150,      # ...and to every road node this close to a ferry stop
}

PUBLISHED = {"public", "confirmed"}
VARIANTS = [
    dict(name="standard", mode="standard", surface="gravel", ferry=False, allowed=PUBLISHED),
    dict(name="coastal_paved_land", mode="coastal", surface="paved", ferry=False, allowed=PUBLISHED),
    dict(name="coastal_paved_ferry", mode="coastal", surface="paved", ferry=True, allowed=PUBLISHED),
    dict(name="coastal_gravel_land", mode="coastal", surface="gravel", ferry=False, allowed=PUBLISHED),
    dict(name="coastal_gravel_ferry", mode="coastal", surface="gravel", ferry=True, allowed=PUBLISHED),
    dict(name="exploration", mode="coastal", surface="gravel", ferry=False, allowed=PUBLISHED | {"unverified"}),
]

ROAD_TYPES = {
    "motorway", "trunk", "primary", "secondary", "tertiary",
    "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link",
    "unclassified", "residential", "living_street", "service", "track", "road",
}
SPEED_KMH = {
    "motorway": 110, "trunk": 90, "primary": 75, "secondary": 65, "tertiary": 55,
    "unclassified": 45, "residential": 30, "living_street": 10, "service": 20,
    "track": 15, "road": 35, "ferry": 15, "ferry_link": 10,
}
INLAND_PRUNE = {"residential", "living_street"}  # plain service roads and tracks stay: some lead to the coast
SINGLE_TRACK_KMH = 45  # single-track roads with passing places (much of the Highlands, Ireland, Wales)


def maxspeed_kmh(v):
    """A posted limit in km/h ("50", "30 mph"), or None for none or a word ("national", "walk")."""
    v = (v or "").strip().lower()
    try:
        return float(v[:-3]) * 1.609 if v.endswith("mph") else float(v)
    except ValueError:
        return None


def edge_speed(e):
    """Riding speed on a road, km/h: by road class, slower on gravel, on single-track roads and under a lower limit."""
    speed = SPEED_KMH.get(e["cls"], 30) * (0.6 if e["unpaved"] else 1.0)
    t = e.get("tags") or {}
    if t.get("passing_places") == "yes" or (t.get("lanes") == "1" and t.get("oneway") not in {"yes", "1", "-1"}):
        speed = min(speed, SINGLE_TRACK_KMH)
    limit = maxspeed_kmh(t.get("maxspeed"))
    if limit:
        speed = min(speed, limit)
    return speed


# smaller roads are preferred: multiplier on cost
CLASS_FACTOR = {
    # closeness to the sea comes first; road size only decides between roads at a similar distance
    "motorway": 3.0, "trunk": 1.6, "primary": 1.3, "secondary": 1.2, "tertiary": 1.1,
    # streets inside towns and estates cost more, so the route takes the through road (seafront or main road)
    "unclassified": 1.0, "residential": 2.5, "living_street": 3.0, "service": 2.5,
    "track": 1.0, "road": 1.0, "ferry_link": 1.0,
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


def build_shoreline(coast_ways, bbox_poly, proj, bridge_ways=(), island_point=None, water_areas=()):
    """The shoreline the route keeps close to. Water behind a road bridge (the inner part of a ria or an
    estuary) does not count as sea: where a road crosses an inlet, the route takes the bridge instead of
    riding around the whole inlet."""
    lines = []
    for w in coast_ways:
        pts = [proj.xy(g["lon"], g["lat"]) for g in w["geometry"]]
        if len(pts) >= 2:
            lines.append(LineString(pts))
    # node the full coastline with the bbox boundary so both share exact intersection points
    faces = polygonize(unary_union(lines + [bbox_poly.boundary]))
    frame = bbox_poly.buffer(1)
    shapely.prepare(frame)
    polys = [f for f in faces if frame.contains(f)]
    sea_votes = np.zeros(len(polys))
    land_votes = np.zeros(len(polys))
    # vote with the original OSM way directions (unary_union may reverse lines): a point 5 m to the right of
    # each sampled segment is on the sea side, 5 m to the left on the land side (one bulk query for all points)
    sea_pts, land_pts = [], []
    for line in lines:
        coords = np.asarray(line.coords)
        step = max(1, len(coords) // 40)
        for i in range(0, len(coords) - 1, step):
            (x1, y1), (x2, y2) = coords[i], coords[i + 1]
            dx, dy = x2 - x1, y2 - y1
            n = math.hypot(dx, dy)
            if n < 1:
                continue
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            rx, ry = dy / n * 5, -dx / n * 5  # right-hand normal: sea side in OSM
            sea_pts.append((mx + rx, my + ry))
            land_pts.append((mx - rx, my - ry))
    for pts, votes in ((sea_pts, sea_votes), (land_pts, land_votes)):
        if not pts:
            continue
        xy = np.array(pts)
        pt_tree = shapely.STRtree(shapely.points(xy))
        for k, poly in enumerate(polys):
            cand = pt_tree.query(poly)  # points inside the face's bounding box
            if len(cand):
                shapely.prepare(poly)  # big faces (a fjord coast) are tested fast once prepared
                votes[k] += int(shapely.contains_xy(poly, xy[cand, 0], xy[cand, 1]).sum())
    sea_parts = [p for p, s, l in zip(polys, sea_votes, land_votes) if s > l]
    sea = unary_union(sea_parts) if sea_parts else Polygon()
    if sea.is_empty or sea.area > 0.98 * bbox_poly.area:
        # coastline does not cut the area in two (e.g. cut off at a national border):
        # use the mapped coastline itself, without bridging river mouths
        print("  note: incomplete coastline in this area, using raw coastline as shoreline", flush=True)
        raw_shore = linemerge(unary_union(lines).intersection(bbox_poly))
        if isinstance(raw_shore, MultiLineString):
            raw_shore = max(raw_shore.geoms, key=lambda g: g.length)
        return Polygon(), Polygon(), raw_shore
    if water_areas:
        # estuaries, lagoons and tidal flats mapped as water, not as sea (the coastline stops at their mouth):
        # where they meet the sea they count as sea; narrow rivers drop out again below (estuary_width_m)
        polys = []
        for a in water_areas:
            try:
                p = Polygon([proj.xy(x, y) for x, y in a["outer"]], [[proj.xy(x, y) for x, y in r] for r in a["inner"] if len(r) >= 4])
                polys.append(p if p.is_valid else p.buffer(0))
            except (ValueError, shapely.errors.GEOSException):
                continue
        water = unary_union(polys).intersection(bbox_poly) if polys else Polygon()
        comps = list(water.geoms) if hasattr(water, "geoms") else [water]
        near = sea.buffer(30, quad_segs=2)
        tidal = [c for c in comps if not c.is_empty and c.intersects(near)]
        if tidal:
            added = sum(c.area for c in tidal)
            sea = unary_union([sea] + tidal)
            print(f"  {added / 1e6:.0f} km² of estuaries and tidal water count as sea", flush=True)
    w = SETTINGS["estuary_width_m"] / 2
    opened = sea.buffer(-w).buffer(w)
    if bridge_ways:
        cuts = [LineString([proj.xy(g["lon"], g["lat"]) for g in b["geometry"]]) for b in bridge_ways
                if len(b.get("geometry", [])) >= 2]
        cuts = [c for c in cuts if c.intersection(opened).length > 50]
        if cuts:
            before = opened.geoms if hasattr(opened, "geoms") else [opened]
            cut = opened.difference(unary_union(cuts).buffer(3, quad_segs=2))  # the water, cut at every bridge
            pieces = list(cut.geoms) if hasattr(cut, "geoms") else [cut]
            # of each body of water, keep the part on the sea side of every bridge (the largest)
            kept = []
            knife = unary_union(cuts).buffer(3, quad_segs=2)
            shapely.prepare(knife)
            piece_tree = shapely.STRtree(pieces)
            for part in before:
                if not knife.intersects(part):
                    kept.append(part)  # no bridge crosses this body of water: it stays as it is
                    continue
                grown = part.buffer(1, quad_segs=1)
                shapely.prepare(grown)
                inside = [pieces[i] for i in piece_tree.query(grown) if grown.contains(pieces[i].representative_point())]
                if inside:
                    kept.append(max(inside, key=lambda q: q.area).buffer(3).intersection(part))
            dropped = opened.area - sum(k.area for k in kept)
            if dropped > 1e6:
                print(f"  {dropped / 1e6:.0f} km² of water behind road bridges does not count as sea", flush=True)
            opened = unary_union(kept)
    parts = opened.geoms if hasattr(opened, "geoms") else [opened]
    # drop islands (holes) and small enclosed water bodies; on an island region, keep the island being ridden around
    def keep(p):
        holes = [r for r in p.interiors if island_point is not None and Polygon(r).buffer(2000).contains(island_point)]
        return Polygon(p.exterior, holes)
    gen_sea = unary_union([keep(p) for p in parts if p.area > 1e6])
    edge_zone = bbox_poly.exterior.buffer(w + 5)
    shore = gen_sea.boundary.difference(edge_zone)
    shore = linemerge(shore) if not isinstance(shore, LineString) else shore
    if isinstance(shore, MultiLineString):
        shore = max(shore.geoms, key=lambda g: g.length)
    return sea, gen_sea, shore


def nearest_distance(points, line):
    """Distance from each point to a (multi)line, via a spatial index of its segments.
    Same result as shapely.distance(points, line), but fast for long, intricate lines."""
    parts = line.geoms if hasattr(line, "geoms") else [line]
    segs = []
    for part in parts:
        c = np.asarray(part.coords)
        if len(c) >= 2:
            segs.append(np.stack([c[:-1], c[1:]], axis=1))
    segs = shapely.linestrings(np.concatenate(segs))
    tree = shapely.STRtree(segs)
    idx, dist = tree.query_nearest(points, return_distance=True, all_matches=False)
    out = np.full(len(points), np.inf)
    out[idx[0]] = dist
    return out


# ---------------------------------------------------------------- graph
def ferry_allowed(tags):
    """A ferry is used only if it explicitly carries motor vehicles."""
    for key in ("motorcycle", "motor_vehicle", "motorcar", "vehicle"):
        if key in tags:
            return tags[key] in ALLOWING
    return False


def build_graph(ways, barrier_nodes, proj, shore, ferry_ways=()):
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
    # ferries carrying motor vehicles. Ferry nodes get their own ids (negative), so the only way on or off
    # a ferry is a boarding link: at every stop the ferry shares with the road network, and from each
    # end of the line to the nearest road. Each boarding and leaving costs half of the fixed ferry cost.
    road_set = set(node_xy)
    road_nodes = list(node_xy)
    road_xy = np.array([node_xy[n] for n in road_nodes]) if road_nodes else np.zeros((0, 2))

    def link(fn, rn, xy_f, xy_r, w):
        edges.append(dict(u=fn, v=rn, way=w["id"], tags={"name": "Ferry terminal"}, cls="ferry_link",
                          status="public", reason="boarding a ferry", unpaved=False, dir=0,
                          length=max(math.dist(xy_f, xy_r), 1.0),
                          mid=((xy_f[0] + xy_r[0]) / 2, (xy_f[1] + xy_r[1]) / 2)))

    for w in ferry_ways:
        tags = w.get("tags", {})
        ok = ferry_allowed(tags)
        nodes, geom = w["nodes"], w["geometry"]
        pts = [proj.xy(g["lon"], g["lat"]) for g in geom]
        links = 0
        if ok:
            for i in range(len(nodes) - 1):
                length = math.dist(pts[i], pts[i + 1])
                if length <= 0:
                    continue
                node_xy[-nodes[i]], node_xy[-nodes[i + 1]] = pts[i], pts[i + 1]
                edges.append(dict(u=-nodes[i], v=-nodes[i + 1], way=w["id"], tags=tags, cls="ferry", status="public",
                                  reason="ferry carrying motor vehicles", unpaved=False, dir=0, length=length,
                                  mid=((pts[i][0] + pts[i + 1][0]) / 2, (pts[i][1] + pts[i + 1][1]) / 2)))
            for i, n in enumerate(nodes):
                is_end = i in (0, len(nodes) - 1)
                if not (is_end or n in road_set) or not len(road_xy):
                    continue
                # terminals often have separate entry and exit lanes: link to every road node close by
                d = np.hypot(road_xy[:, 0] - pts[i][0], road_xy[:, 1] - pts[i][1])
                near = [int(k) for k in np.argsort(d)[:12] if d[k] <= SETTINGS["ferry_terminal_radius_m"]]
                if not near and is_end and d.min() <= SETTINGS["ferry_link_max_m"]:
                    near = [int(d.argmin())]
                for k in near:
                    link(-n, road_nodes[k], pts[i], road_xy[k], w)
                    links += 1
        print(f"  ferry {tags.get('name', w['id'])}: {'motor vehicles' if ok else 'not for motor vehicles'}"
              f"{f', {links} boarding points' if ok else ''}", flush=True)
    # barriers
    blocked = {n["id"] for n in barrier_nodes
               if n.get("tags", {}).get("barrier") in BARRIER_BLOCKING and access_value(n["tags"]) not in ALLOWING}
    unclear = {n["id"] for n in barrier_nodes
               if n.get("tags", {}).get("barrier") in BARRIER_UNCLEAR and access_value(n["tags"]) not in ALLOWING}
    mids = shapely.points(np.array([e["mid"] for e in edges]))
    dists = nearest_distance(mids, shore)
    big = len(edges) > SETTINGS["big_graph_edges"]
    if big:
        print(f"  large window ({len(edges)} road pieces): small roads more than {SETTINGS['prune_inland_big_m'] // 1000} km inland are left out", flush=True)
    for e, d in zip(edges, dists):
        if e["u"] in blocked or e["v"] in blocked:
            continue
        if d > SETTINGS["prune_inland_m"] and (e["cls"] in INLAND_PRUNE or (e.get("tags") or {}).get("service")):
            continue  # town streets, driveways and parking aisles far inland: never part of a coastal route
        if big and d > SETTINGS["prune_inland_big_m"] and e["cls"] in {"service", "track", "unclassified"}:
            continue  # very large windows (fjords): small roads well inland are left out too, to fit in memory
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


def edge_cost(spec, used=None):
    """Cost function for one route version. `used`: road edges ridden on an earlier leg of the same window;
    riding them again costs reuse_penalty times more, so the route comes back on another road where one exists."""
    s = SETTINGS
    allowed = spec["allowed"]
    used = used or set()

    def cost(u, v, e):
        c = base(u, v, e)
        if c is not None and (u, v) in used:
            c *= s["reuse_penalty"]
        return c

    def base(u, v, e):
        if e["status"] not in allowed:
            return None
        if e["cls"] in {"ferry", "ferry_link"}:
            if not spec["ferry"]:
                return None
            if e["cls"] == "ferry_link":
                return e["length"] + s["ferry_fixed_cost"] / 2
            return e["length"] * s["ferry_cost_per_m"]
        speed = edge_speed(e)
        if spec["mode"] == "standard":
            return e["length"] / speed
        d = max(0.0, min(e["coast_d"], s["coast_penalty_cap_m"]) - s["coast_flat_m"])
        c = e["length"] * CLASS_FACTOR.get(e["cls"], 1.0) * (1 + (d / s["coast_scale_m"]) ** 2)
        if spec["surface"] == "paved" and e["unpaved"]:
            c *= s["paved_only_unpaved_penalty"]
        return c
    return cost


def route_via(G, spec, stops):
    """Route through `stops` in order. Each leg avoids roads already ridden on another leg where it can.
    Legs are routed first to last and last to first, and the cheaper result is kept: otherwise an early leg
    can take the one road a later leg needs (out to a cape on the coast road, back on the coast road too)."""
    legs = list(zip(stops, stops[1:]))
    best = None
    for order in (range(len(legs)), reversed(range(len(legs)))):
        used, found, total = set(), {}, 0.0
        for k in order:
            w = edge_cost(spec, used)
            leg = nx.shortest_path(G, *legs[k], weight=w)
            total += sum(w(p, q, G[p][q]) for p, q in zip(leg, leg[1:]))
            used |= {(p, q) for p, q in zip(leg, leg[1:])} | {(q, p) for p, q in zip(leg, leg[1:])}
            found[k] = leg
        if best is None or total < best[0]:
            best = (total, found)
        if len(legs) == 1:
            break
    path = [stops[0]]
    for k in range(len(legs)):
        path += best[1][k][1:]
    return path


def doubled_length(G, seg):
    """Length of `seg` that runs along another part of the same stretch (the same road, or the other carriageway
    of it, ridden in and back out). Measured on the map, not by road id, so parallel one-way lanes count too."""
    from scipy.spatial import cKDTree
    if len(seg) < 3:
        return 0.0
    mids = np.array([G[p][q]["mid"] for p, q in zip(seg, seg[1:])])
    lens = np.array([G[p][q]["length"] for p, q in zip(seg, seg[1:])])
    cum = np.cumsum(lens) - lens / 2
    tree = cKDTree(mids)
    out = 0.0
    for k, nb in enumerate(tree.query_ball_point(mids, SETTINGS["doubled_tol_m"])):
        if any(abs(cum[j] - cum[k]) > 300 for j in nb):
            out += lens[k]
    return out


def pull_to_coast(G, spec, path, protected, proj, own_shore, raw_shore=None):
    """Second pass along a finished route: find public roads right by the sea that the route passes far
    from (a headland, a seaside estate) and take them in where that is worth it: the detour must be mostly
    new road by the sea, and it must come back on another road, not the same one (no out-and-back)."""
    s = SETTINGS
    allowed = spec["allowed"]
    town = {"residential", "living_street", "service"}
    ok_edge = lambda e: e["status"] in allowed and e["cls"] not in {"ferry", "ferry_link"} | town and not (
        spec["surface"] == "paved" and e["unpaved"])
    # "by the sea" is measured to the real waterline here (coves and small bays included), as long as the
    # road is not deep inside an inlet behind a bridge
    if raw_shore is not None and not raw_shore.is_empty and "coast_raw" not in next(iter(G.edges(data=True)))[2]:
        es = [e for _, _, e in G.edges(data=True)]
        raw = nearest_distance(shapely.points(np.array([e["mid"] for e in es])), raw_shore)
        for e, d in zip(es, raw):
            e["coast_raw"] = float(d) if e["coast_d"] <= s["pull_inlet_max_m"] else 1e9
    by_sea = lambda e: e.get("coast_raw", e["coast_d"]) <= s["pull_coast_m"]
    near_sea = {}
    for u, v, e in G.edges(data=True):
        if ok_edge(e) and by_sea(e):
            for n in (u, v):
                near_sea[n] = min(near_sea.get(n, 1e9), e["coast_d"])
    if not near_sea:
        return path, 0
    # only this window's own stretch of coast (the next window covers the rest)
    ids = list(near_sea)
    own = nearest_distance(shapely.points(np.array([G.nodes[n]["xy"] for n in ids])), own_shore)
    near_sea = {n: near_sea[n] for n, d in zip(ids, own) if d <= s["pull_coast_m"] + 200}
    from scipy.spatial import cKDTree
    added = 0
    for _ in range(s["pull_max_per_window"]):
        xy = np.array([G.nodes[n]["xy"] for n in path])
        tree = cKDTree(xy)
        cand = [n for n in near_sea if n not in protected]
        if not cand:
            break
        cxy = np.array([G.nodes[n]["xy"] for n in cand])
        d, idx = tree.query(cxy)
        far = [(-d[k], cand[k], int(idx[k]))
               for k in np.nonzero((d > s["pull_gap_m"]) & (d < 0.75 * s["pull_rejoin_m"]))[0]]
        if not far:
            break
        far.sort()  # the stretches the route misses by the most first
        tried, best = [], None
        for _, c, i in far:
            cx, cy = G.nodes[c]["xy"]
            if any(np.hypot(cx - tx, cy - ty) < 400 for tx, ty in tried):
                continue
            tried.append((cx, cy))
            if len(tried) > s["pull_candidates"]:
                break
            # rejoin the route a little, or a few km, before and after the closest point
            km = np.r_[0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
            for rj in (0, 2000, 4000, s["pull_rejoin_m"]):
                if rj == 0:
                    a = b = i  # a loop out and back to the same point of the route, on two different roads
                else:
                    a = int(np.searchsorted(km, km[i] - rj))
                    b = min(len(path) - 1, int(np.searchsorted(km, km[i] + rj)))
                    a = max(0, min(a, i - 1))
                    if b <= i:
                        continue
                if any(n in protected for n in path[a + 1:b]):
                    continue  # never cut out a waypoint
                rest = set(zip(path[:a + 1], path[1:a + 1])) | set(zip(path[b:], path[b + 1:]))
                used = rest | {(q, p) for p, q in rest}
                try:
                    leg1 = nx.shortest_path(G, path[a], c, weight=edge_cost(spec, used))
                    used1 = used | set(zip(leg1, leg1[1:])) | set(zip(leg1[1:], leg1))
                    leg2 = nx.shortest_path(G, c, path[b], weight=edge_cost(spec, used1))
                except nx.NetworkXNoPath:
                    continue
                new = leg1 + leg2[1:]
                def stats(seg):
                    L = C = R = 0.0
                    seen = set()
                    for p, q in zip(seg, seg[1:]):
                        e = G[p][q]
                        L += e["length"]
                        if by_sea(e) and e["cls"] not in town:
                            C += e["length"]
                        if (q, p) in seen or (p, q) in seen:
                            R += e["length"]
                        seen.add((p, q))
                    return L, C, R
                L0, C0, _ = stats(path[a:b + 1])
                L1, C1, R1 = stats(new)
                # in and back out on the same road (or its other carriageway) is not a detour worth taking
                R1 = max(R1, doubled_length(G, new))
                extra, gain = L1 - L0, C1 - C0
                if os.environ.get("PULL_DEBUG"):
                    print("   try", [round(v, 4) for v in proj.lonlat(*G.nodes[c]["xy"])][::-1], f"extra {extra:.0f} gain {gain:.0f} reuse {R1:.0f}")
                # a loop that comes back to the very point it left must go round a headland: mostly by the sea
                share = s["pull_loop_min_share"] if a == b else s["pull_min_share"]
                if extra > s["pull_max_extra_m"] or R1 > max(300, 0.15 * extra) or gain < share * extra:
                    continue
                if best is None or gain - extra > best[0]:
                    best = (gain - extra, a, b, new, extra, gain)
        if best is None:
            break
        _, a, b, new, extra, gain = best
        path = path[:a] + new + path[b + 1:]
        protected = protected | set(new[1:-1])  # a later detour must not cut this one out again
        added += 1
        print(f"  {spec['name']}: took in a stretch by the sea near {proj.lonlat(*G.nodes[new[len(new) // 2]]['xy'])[::-1]}"
              f" (+{extra / 1000:.1f} km, {gain / 1000:.1f} km more by the sea)", flush=True)
    return path, added


def dewiggle(G, spec, path, protected):
    """Clean-up: where the route leaves a road and comes back to the same road within about 2 km, without
    getting noticeably closer to the sea on the way, ride the road instead."""
    s = SETTINGS
    road = lambda p, q: (lambda t: t.get("ref") or t.get("name") or G[p][q]["way"])(G[p][q]["tags"])
    xy = np.array([G.nodes[n]["xy"] for n in path])
    km = np.r_[0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
    out, i, cut = [path[0]], 0, 0
    while i < len(path) - 1:
        r = road(path[i], path[i + 1])
        k, left = i + 1, False
        while k < len(path) - 1 and km[k] - km[i] <= s["dewiggle_m"]:
            same = road(path[k], path[k + 1]) == r
            if not same:
                left = True
            elif left:
                break
            k += 1
        if left and k < len(path) - 1 and km[k] - km[i] <= s["dewiggle_m"] and not any(n in protected for n in path[i + 1:k]):
            try:
                short = nx.shortest_path(G, path[i], path[k], weight=lambda u, v, e: e["length"] if e["status"] in spec["allowed"]
                                         and e["cls"] not in {"ferry", "ferry_link"} and not (spec["surface"] == "paved" and e["unpaved"]) else None)
            except nx.NetworkXNoPath:
                short = None
            if short and len(short) > 1:
                L_short = sum(G[p][q]["length"] for p, q in zip(short, short[1:]))
                d_short = min(G[p][q]["coast_d"] for p, q in zip(short, short[1:]))
                d_det = min(G[path[j]][path[j + 1]]["coast_d"] for j in range(i, k))
                if L_short <= 0.8 * (km[k] - km[i]) and d_det >= d_short - 150:
                    out += short[1:]
                    cut += 1
                    i = k
                    continue
        out.append(path[i + 1])
        i += 1
    if cut:
        print(f"  {spec['name']}: smoothed {cut} short detours off the road", flush=True)
    return out


MAIN_ROADS = {"trunk", "primary", "secondary", "tertiary"}
TOWN_STREETS = {"residential", "living_street", "service"}


def through_road(G, spec, path, protected):
    """Clean-up: where the route leaves a main road for the streets of a town or an estate and comes back to the
    same main road, ride the main road, unless the streets are mostly a seafront. Riders explore towns themselves."""
    s = SETTINGS
    key = lambda e: e["tags"].get("ref") or e["tags"].get("name") or e["way"]
    edges = [G[p][q] for p, q in zip(path, path[1:])]
    km = np.r_[0, np.cumsum([e["length"] for e in edges])]
    ok = lambda e: (e["status"] in spec["allowed"] and e["cls"] not in {"ferry", "ferry_link"}
                    and not (spec["surface"] == "paved" and e["unpaved"]))
    out, i, cut = [path[0]], 0, 0
    while i < len(edges):
        e = edges[i]
        if e["cls"] in MAIN_ROADS and i + 1 < len(edges) and key(edges[i + 1]) != key(e):
            r, k = key(e), i + 1
            while k < len(edges) and km[k] - km[i + 1] <= s["town_detour_max_m"] and key(edges[k]) != r:
                k += 1
            a, b = i + 1, k  # the route leaves the main road at path[a] and is back on it at path[b]
            if k < len(edges) and key(edges[k]) == r and not any(n in protected for n in path[a + 1:b]):
                det = edges[a:b]
                L = sum(d["length"] for d in det)
                town = sum(d["length"] for d in det if d["cls"] in TOWN_STREETS)
                front = sum(d["length"] for d in det if d.get("coast_raw", d["coast_d"]) <= s["seafront_m"])
                if L > 0 and town >= s["town_detour_share"] * L and front < 0.5 * L:
                    try:
                        alt = nx.shortest_path(G, path[a], path[b], weight=lambda u, v, d: d["length"]
                                               if ok(d) and key(d) == r else None)
                    except nx.NetworkXNoPath:
                        alt = None
                    if alt and len(alt) > 1 and sum(G[p][q]["length"] for p, q in zip(alt, alt[1:])) <= L:
                        out += [path[a]] + alt[1:]
                        cut += 1
                        i = b
                        continue
        out.append(path[i + 1])
        i += 1
    if cut:
        print(f"  {spec['name']}: rode the main road instead of town streets in {cut} places", flush=True)
    return out


def main_network(G, min_nodes=200):
    """Nodes you can both reach and leave, in road networks big enough to snap to
    (avoids isolated fragments and one-way dead ends)."""
    D = nx.DiGraph((u, v) for u, v, e in G.edges(data=True)
                   if e["status"] in PUBLISHED and e["cls"] not in {"ferry", "ferry_link"})
    return set().union(*[c for c in nx.strongly_connected_components(D) if len(c) >= min_nodes])


def nearest_node(G, xy, allowed_status, candidates=None):
    best, best_d = None, float("inf")
    for u, v, e in G.edges(data=True):
        if e["status"] not in allowed_status or e["cls"] in {"ferry", "ferry_link"}:
            continue
        for n in (u, v):
            if candidates is not None and n not in candidates:
                continue
            d = math.dist(G.nodes[n]["xy"], xy)
            if d < best_d:
                best, best_d = n, d
    return best, best_d


# ---------------------------------------------------------------- stops (towns along the route)
STOP_PLACES = {"city", "town", "village"}      # always a stop
HAMLET_SERVICES_RADIUS_M = 500                   # hamlets count only with a bed AND food this close
SLEEP = {"hotel", "guest_house", "hostel", "motel", "apartment", "chalet", "camp_site", "caravan_site"}
EAT = {"restaurant", "cafe", "fast_food", "bar", "pub"}
STOP_MAX_CONNECTOR_M = 3000


def select_places(elements, proj):
    """Towns and villages, plus hamlets with somewhere to sleep and somewhere to eat nearby."""
    def pt(e):
        c = e.get("center", e)
        return proj.xy(c["lon"], c["lat"]) if "lon" in c else None
    sleep = [pt(e) for e in elements if e.get("tags", {}).get("tourism") in SLEEP]
    eat = [pt(e) for e in elements if e.get("tags", {}).get("amenity") in EAT]
    sleep = np.array([p for p in sleep if p]) if sleep else np.zeros((0, 2))
    eat = np.array([p for p in eat if p]) if eat else np.zeros((0, 2))

    def near(arr, xy):
        return len(arr) and bool((np.hypot(arr[:, 0] - xy[0], arr[:, 1] - xy[1]) <= HAMLET_SERVICES_RADIUS_M).any())
    out = []
    for e in elements:
        if e["type"] != "node":
            continue
        place = e.get("tags", {}).get("place")
        if place in STOP_PLACES:
            out.append(e)
        elif place == "hamlet":
            xy = proj.xy(e["lon"], e["lat"])
            if near(sleep, xy) and near(eat, xy):
                out.append(e)
    return out


def route_line(G, path, proj):
    """Route as one polyline with cumulative km, hours and ferry crossings at each vertex."""
    coords, km, h, fer, unp = [], [0.0], [0.0], [0], [0.0]
    for a, b in zip(path, path[1:]):
        e = G[a][b]
        speed = edge_speed(e)
        dh = e["length"] / 1000 / speed + (SETTINGS["ferry_wait_h"] / 2 if e["cls"] == "ferry_link" else 0)
        km.append(km[-1] + e["length"] / 1000)
        h.append(h[-1] + dh)
        fer.append(fer[-1] + (1 if e["cls"] == "ferry_link" else 0))
        unp.append(unp[-1] + (e["length"] / 1000 if e["unpaved"] else 0))
    for n in path:
        lon, lat = proj.lonlat(*G.nodes[n]["xy"])
        coords.append([round(lon, 5), round(lat, 5)])
    return {"coords": coords, "km": [round(x, 3) for x in km], "h": [round(x, 3) for x in h],
            "ferry_ends": fer, "unpaved_km": [round(x, 3) for x in unp]}


def town_reach(G, places, proj, snap_nodes):
    """For each town: shortest road distances (up to STOP_MAX_CONNECTOR_M) from its centre."""
    W = nx.Graph()
    for u, v, e in G.edges(data=True):
        if e["status"] in PUBLISHED and e["cls"] not in {"ferry", "ferry_link"}:
            W.add_edge(u, v, length=e["length"])
    snap = [n for n in snap_nodes if n in W]
    xy = np.array([G.nodes[n]["xy"] for n in snap])
    out = []
    for pl in places:
        p = proj.xy(pl["lon"], pl["lat"])
        d = np.hypot(xy[:, 0] - p[0], xy[:, 1] - p[1])
        k = int(d.argmin())
        if d[k] > 1500:
            continue
        dist, paths = nx.single_source_dijkstra(W, snap[k], cutoff=STOP_MAX_CONNECTOR_M, weight="length")
        out.append(dict(name=pl["tags"].get("name"), place=pl["tags"]["place"], dist=dist, paths=paths))
    return out


def find_stops(G, path, reach, proj):
    pos = {}
    for i, n in enumerate(path):
        pos.setdefault(n, i)
    stops = []
    for r in reach:
        if not r["name"]:
            continue
        cands = [(d, n) for n, d in r["dist"].items() if n in pos]
        if not cands:
            continue
        d, n = min(cands)
        conn = [[round(c, 5) for c in proj.lonlat(*G.nodes[m]["xy"])] for m in r["paths"][n]]
        stops.append(dict(name=r["name"], place=r["place"], idx=pos[n], conn_m=round(d), conn=conn))
    best = {}
    for st in stops:  # one entry per name, the closest connection wins
        if st["name"] not in best or st["conn_m"] < best[st["name"]]["conn_m"]:
            best[st["name"]] = st
    return sorted(best.values(), key=lambda st: st["idx"])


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
    crossings = sum(1 for e in edges if e["cls"] == "ferry_link") // 2
    hours = sum(e["length"] / 1000 / edge_speed(e) for e in edges)
    hours += crossings * SETTINGS["ferry_wait_h"]
    d_shore = nearest_distance(shore_pts, line)
    by_class, by_status = {}, {}
    for e in edges:
        by_class[e["cls"]] = by_class.get(e["cls"], 0) + e["length"] / 1000
        by_status[e["status"]] = by_status.get(e["status"], 0) + e["length"] / 1000
    land = [e for e in edges if e["cls"] not in {"ferry", "ferry_link"}]
    land_total = sum(e["length"] for e in land) or 1
    within = lambda m: sum(e["length"] for e in land if e["coast_d"] <= m) / land_total
    # inland stretches: continuous runs more than 1 km from the shore
    inland, run = [], None
    for e in land:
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
            "mean_distance_m": round(sum(e["coast_d"] * e["length"] for e in land) / land_total),
        },
        "km_by_road_class": {k: round(v, 2) for k, v in sorted(by_class.items(), key=lambda kv: -kv[1])},
        "km_by_access_status": {k: round(v, 2) for k, v in by_status.items()},
        "ferry_crossings": crossings,
        "km_ferry": round(sum(e["length"] for e in edges if e["cls"] == "ferry") / 1000, 2),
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
                         t.get("ref", ""), t.get("highway") or g["cls"], t.get("surface", ""), g["unpaved"], t.get("smoothness", ""), g["status"],
                         g["reason"], round(g["length"]), f"{lat1:.6f}", f"{lon1:.6f}", f"{lat2:.6f}",
                         f"{lon2:.6f}", round(g["mean_d"])])


def features(groups, variant):
    out = []
    for g in groups:
        t = g["tags"]
        out.append({"type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": [[round(x, 6), round(y, 6)] for x, y in g["lonlat"]]},
                    "properties": {"variant": variant, "osm_way": g["way"], "name": t.get("name") or t.get("ref") or "",
                                   "highway": t.get("highway") or g["cls"], "surface": t.get("surface", ""),
                                   "unpaved": g["unpaved"], "smoothness": t.get("smoothness", ""), "status": g["status"], "reason": g["reason"],
                                   "meters": round(g["length"]), "distance_to_shore_m": round(g["mean_d"])}})
    return out


def write_basemap(path, sea, ways, proj, light=False):
    """Sea polygon and every road, grouped by kind, for drawing a map without tiles."""
    def ll(geom):
        return shapely.transform(geom, lambda a: np.array([proj.lonlat(x, y) for x, y in a]))
    feats = []
    sea_s = sea.simplify(150 if light else 15)
    if not sea_s.is_empty:
        sea_ll = shapely.transform(ll(sea_s), lambda a: np.round(a, 5))  # rounding only, no topology operations
        feats.append({"type": "Feature", "geometry": json.loads(shapely.to_geojson(sea_ll)),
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
        if light and cls not in {"motorway", "trunk", "primary"}:
            continue
        kind = ("main" if cls in {"motorway", "trunk", "primary", "secondary", "tertiary"} else
                "track_" + status if cls == "track" else "minor_" + ("closed" if status == "prohibited" else "open"))
        line = LineString([(g["lon"], g["lat"]) for g in w["geometry"]]).simplify(0.0008 if light else 0.00005)
        groups.setdefault(kind, []).append([[round(x, 5), round(y, 5)] for x, y in line.coords])
    for kind, lines in groups.items():
        feats.append({"type": "Feature", "geometry": {"type": "MultiLineString", "coordinates": lines},
                      "properties": {"kind": kind}})
    json.dump({"type": "FeatureCollection", "features": feats}, open(path, "w"), separators=(",", ":"))


# ---------------------------------------------------------------- main
def main():
    config_path, data_dir, out_dir = sys.argv[1:4]
    light = "--light" in sys.argv  # region windows: small basemap (sea + main roads), no exploration audit
    config = json.load(open(config_path))
    if config.get("ferry_required"):
        # a stretch no road goes round (Tysfjord): the versions without ferries take the ferry here too
        for v in VARIANTS:
            v["ferry"] = True
        print("this stretch has no road around: every version takes the ferry", flush=True)
    proj = Proj(config["projected_crs"])
    gz = os.path.join(data_dir, "osm.json.gz")
    raw = json.load(gzip.open(gz, "rt")) if os.path.exists(gz) else json.load(open(os.path.join(data_dir, "osm.json")))
    ways = [e for e in raw["elements"] if e["type"] == "way" and "geometry" in e]
    barrier_nodes = [e for e in raw["elements"] if e["type"] == "node" and "barrier" in e.get("tags", {})]
    coast_ways = [w for w in ways if w.get("tags", {}).get("natural") == "coastline"]

    b = config["bbox"]
    ring = [(b["west"], b["south"]), (b["east"], b["south"]), (b["east"], b["north"]), (b["west"], b["north"])]
    dense = []
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        for k in range(50):
            dense.append(proj.xy(x1 + (x2 - x1) * k / 50, y1 + (y2 - y1) * k / 50))
    bbox_poly = Polygon(dense)

    import time
    t0 = time.time()
    tick = lambda label: print(f"  [{time.time() - t0:6.1f} s] {label}", flush=True)
    tick(f"loaded {len(ways)} ways")
    bridge_ways = [w for w in ways if w.get("tags", {}).get("bridge", "no") != "no" and "highway" in w["tags"]
                   and classify(w["tags"])[0] in ("public", "confirmed")]
    island_point = Point(proj.xy(config["start"]["lon"], config["start"]["lat"])) if config.get("island") else None
    water_areas = [e for e in raw["elements"] if e["type"] == "water"]
    sea, gen_sea, shore_full = build_shoreline(coast_ways, bbox_poly, proj, bridge_ways, island_point, water_areas)
    raw_shore = sea.boundary.difference(bbox_poly.exterior.buffer(SETTINGS["estuary_width_m"] + 5)) if not sea.is_empty else None
    tick("shoreline")
    # a window starts and ends where the route passes its anchor towns ("road"), else at the town itself
    at = lambda p: p.get("road", p)
    start_xy = proj.xy(at(config["start"])["lon"], at(config["start"])["lat"])
    end_xy = proj.xy(at(config["end"])["lon"], at(config["end"])["lat"])
    s0, s1 = sorted([shore_full.project(Point(start_xy)), shore_full.project(Point(end_xy))])
    shore = substring(shore_full, s0, s1) if s1 - s0 > 1000 else shore_full
    spacing = SETTINGS["shore_sample_spacing_m"]
    shore_pts = shapely.points([shore.interpolate(d).coords[0] for d in np.arange(0, shore.length, spacing)])

    ferry_ways = [w for w in ways if w.get("tags", {}).get("route") == "ferry"]
    # ferry_exclude: boxes [west, south, east, north] of islands the route should not ride over by ferry
    # (a ferry out to an island and another back is a detour, not a crossing)
    boxes = config.get("ferry_exclude", [])
    inside = lambda g: any(w_ <= g["lon"] <= e_ and s_ <= g["lat"] <= n_ for w_, s_, e_, n_ in boxes)
    ferry_ways = [w for w in ferry_ways if not any(inside(g) for g in w["geometry"])]
    # long sea routes (coastal express and island lines of 50 km or more) are voyages, not crossings
    def length_km(w):
        g = w["geometry"]
        return sum(math.hypot((b["lon"] - a["lon"]) * 111.32 * math.cos(math.radians(a["lat"])), (b["lat"] - a["lat"]) * 110.57)
                   for a, b in zip(g, g[1:]))
    ferry_ways = [w for w in ferry_ways if length_km(w) <= SETTINGS["ferry_max_km"]]
    G = build_graph(ways, barrier_nodes, proj, shore_full, ferry_ways)
    tick(f"graph {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")
    os.makedirs(out_dir, exist_ok=True)
    all_features, all_metrics = [], {}
    for f in os.listdir(out_dir):
        if f.endswith(".gpx") or f.startswith("audit_"):
            os.remove(os.path.join(out_dir, f))
    paths = {}
    snap_nodes = main_network(G)
    places = select_places(raw["elements"], proj)
    reach = town_reach(G, places, proj, snap_nodes)
    tick(f"{len(reach)} possible stops")
    # waypoints the route must visit, in order (extreme points of the coast, towns on a peninsula)
    paved_nodes = {n for u, v, e in G.edges(data=True) if e["status"] == "public" and not e["unpaved"]
                   and e["cls"] not in {"ferry", "ferry_link"} for n in (u, v)} & snap_nodes
    via_nodes = []
    for w in config.get("via", []):
        n, d = nearest_node(G, proj.xy(w["lon"], w["lat"]), {"public"}, paved_nodes)
        if n is None or d > SETTINGS["via_snap_max_m"]:
            print(f"  skipped waypoint {w['name']}: {d:.0f} m from a paved public road", flush=True)
            continue
        via_nodes.append((n, w))
        tick(f"waypoint {w['name']} ({d:.0f} m from the road)")
    lines = {}
    for spec in VARIANTS:
        variant = spec["name"]
        a, da = nearest_node(G, start_xy, spec["allowed"] - {"unverified"}, snap_nodes)
        z, dz = nearest_node(G, end_xy, spec["allowed"] - {"unverified"}, snap_nodes)
        try:
            path = route_via(G, spec, [a] + [n for n, _ in via_nodes] + [z])
        except nx.NetworkXNoPath:
            # a waypoint this variant cannot reach (a cape only reached on a road it may not use): leave it out
            w0 = edge_cost(spec, set())

            def reachable(n):
                try:
                    nx.shortest_path_length(G, a, n, weight=w0)
                    nx.shortest_path_length(G, n, z, weight=w0)
                    return True
                except nx.NetworkXNoPath:
                    return False
            if not reachable(z) and "unverified" not in spec["allowed"]:
                # the only road on is one the map does not confirm as open to traffic (Grense Jakobselv,
                # some Norwegian fjord roads): use it there, rather than a ferry
                trial = dict(spec, allowed=spec["allowed"] | {"unverified"})
                w0 = edge_cost(trial, set())
                if reachable(z):
                    print(f"  {variant}: only unconfirmed roads lead on: uses them on this stretch", flush=True)
                    spec = trial
                else:
                    w0 = edge_cost(spec, set())
            if not spec["ferry"] and not reachable(z):
                # no road round within this stretch's map area (a fjord whose road round lies further inland):
                # this version takes the ferry here, and says so
                print(f"  {variant}: no road round within reach: takes the ferry on this stretch", flush=True)
                spec = dict(spec, ferry=True)
                w0 = edge_cost(spec, set())
                if not reachable(z):
                    spec = dict(spec, allowed=spec["allowed"] | {"unverified"})
                    w0 = edge_cost(spec, set())
            for n, w in via_nodes:
                if not reachable(n):
                    print(f"  {variant}: skipped waypoint {w['name']}: no road to it in this variant", flush=True)
            path = route_via(G, spec, [a] + [n for n, w in via_nodes if reachable(n)] + [z])
        if spec["mode"] == "coastal" and variant != "exploration":
            path, _ = pull_to_coast(G, spec, path, {a, z} | {n for n, _ in via_nodes}, proj, shore, raw_shore)
            path = through_road(G, spec, path, {a, z} | {n for n, _ in via_nodes})
            path = dewiggle(G, spec, path, {a, z} | {n for n, _ in via_nodes})
        tick(f"route {variant}")
        groups = group_by_way(path_edges(G, path), G, path, proj)
        m = metrics(G, path, groups, shore_pts, variant)
        m["snap_distance_m"] = {"start": round(da), "end": round(dz)}
        m["spec"] = {k: (sorted(v) if isinstance(v, set) else v) for k, v in spec.items()}
        twin = variant.replace("_ferry", "_land")
        if spec["ferry"] and paths.get(twin) == path:
            m["same_as"] = twin
        paths[variant] = path
        all_metrics[variant] = m
        if "same_as" not in m:
            all_features += features(groups, variant)
            if variant != "exploration":
                lines[variant] = route_line(G, path, proj)
                stops = find_stops(G, path, reach, proj)
                extreme_names = {w["name"] for n, w in via_nodes if w.get("extreme")}
                stops = [st for st in stops if st["name"] not in extreme_names]
                for n, w in via_nodes:
                    if w.get("extreme") and n in path:
                        stops.append(dict(name=w["name"], place="extreme", note=w.get("note", ""), idx=path.index(n),
                                          conn_m=0, conn=[[round(c, 5) for c in proj.lonlat(*G.nodes[n]["xy"])]]))
                lines[variant]["stops"] = sorted(stops, key=lambda st: st["idx"])
                m["stops"] = len(lines[variant]["stops"])
        write_audit(os.path.join(out_dir, f"audit_{variant}.csv"), groups)
        if variant.startswith("coastal_"):
            label = f"{'paved' if spec['surface'] == 'paved' else 'gravel allowed'}, {'with ferries' if spec['ferry'] else 'no ferries'}"
            write_gpx(os.path.join(out_dir, f"{variant}.gpx"), f"Motocoaster {config['name']} ({label})", groups)
        print(f"{variant:22s} {m['length_km']:6.1f} km  {m['riding_time_h']:4.1f} h  "
              f"coverage 500m {m['shoreline_coverage']['within_500m']:.0%}  1km {m['shoreline_coverage']['within_1km']:.0%}  "
              f"unpaved {m['km_unpaved']:.1f} km  ferries {m['ferry_crossings']}  "
              f"unverified {m['km_by_access_status'].get('unverified', 0):.1f} km" + (f"  = {m['same_as']}" if "same_as" in m else ""))

    shore_ll = [[round(c, 6) for c in proj.lonlat(x, y)] for x, y in shore.coords]
    all_features.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": shore_ll},
                         "properties": {"variant": "shoreline"}})
    json.dump({"type": "FeatureCollection", "features": all_features},
              open(os.path.join(out_dir, "routes.geojson"), "w"), separators=(",", ":"))
    write_basemap(os.path.join(out_dir, "basemap.geojson"), sea, ways, proj, light)
    json.dump(lines, open(os.path.join(out_dir, "lines.json"), "w"), separators=(",", ":"))
    all_metrics["settings"] = SETTINGS
    all_metrics["benchmark"] = {k: config.get(k) for k in ("id", "name", "start", "end", "reference")}
    json.dump(all_metrics, open(os.path.join(out_dir, "metrics.json"), "w"), indent=2)


if __name__ == "__main__":
    main()
