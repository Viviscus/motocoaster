"""Cut a country PBF into one small JSON file per window between consecutive anchors.

Usage: python engine/extract_windows.py regions/portugal/config.json <folder with the .osm.pbf files> work/portugal
Output: work/portugal/<NN>/osm.json.gz in the same format as fetch_osm.py (Overpass JSON).
Needs osmium-tool (CLI) and the osmium Python package.
"""
import gzip
import json
import os
import subprocess
import sys
import time

import math

import numpy as np
import osmium
from scipy.spatial import cKDTree

sys.path.insert(0, os.path.dirname(__file__))
from build_route import EAT, SLEEP, classify, is_unpaved  # noqa: E402
from region_windows import DIRECTIONS, km, windows  # noqa: E402

PLACES = {"city", "town", "village", "hamlet"}


NAMING_PLACES = {"city", "town", "village", "hamlet", "isolated_dwelling", "locality", "farm"}


class Extremes(osmium.SimpleHandler):
    """Coastline ways, paved public road nodes and named capes, lighthouses and places, inside one bbox."""

    def __init__(self, bbox):
        super().__init__()
        self.bbox = bbox
        self.coast, self.road, self.named = [], [], []

    def inside(self, lat, lon):
        b = self.bbox
        return b["south"] <= lat <= b["north"] and b["west"] <= lon <= b["east"]

    def node(self, n):
        t = n.tags
        # places: settlements and named localities only, not squares, quarters or neighbourhoods inside a town
        if "name" in t and (t.get("natural") == "cape" or t.get("man_made") == "lighthouse" or t.get("place") in NAMING_PLACES):
            if n.location.valid() and self.inside(n.location.lat, n.location.lon):
                kind = 0 if t.get("natural") == "cape" else 1 if t.get("man_made") == "lighthouse" else 2
                self.named.append((kind, n.location.lat, n.location.lon, t["name"]))

    def way(self, w):
        t = dict(w.tags)
        try:
            pts = [(nd.lat, nd.lon) for nd in w.nodes]
        except osmium.InvalidLocationError:
            return
        if t.get("natural") == "coastline":
            self.coast.append((w.nodes[0].ref, w.nodes[-1].ref, pts))
        elif "highway" in t and classify(t)[0] == "public" and not is_unpaved(t):
            self.road += [p for p in pts if self.inside(*p)]


def find_extremes(cfg, pbf, work):
    """The region's extreme points on the mainland coast, as waypoints: for each of eight directions, the
    paved public road point within 1 km of the sea that lies furthest that way. Points near the start or
    end of the region, or near each other, are merged."""
    wins = windows(cfg)
    area = {"south": min(w["bbox"]["south"] for w in wins), "north": max(w["bbox"]["north"] for w in wins),
            "west": min(w["bbox"]["west"] for w in wins), "east": max(w["bbox"]["east"] for w in wins)}
    f = os.path.join(work, "_extremes.pbf")
    subprocess.run(["osmium", "tags-filter", pbf, "w/natural=coastline", "w/highway", "n/natural=cape",
                    "n/man_made=lighthouse", "n/place", "-o", f, "--overwrite"], check=True)
    h = Extremes(area)
    h.apply_file(f, locations=True)
    os.remove(f)
    # the mainland coast: coastline chains that do not close on themselves (closed rings are islands)
    ends = {}
    for k, (s, e, _) in enumerate(h.coast):
        ends.setdefault(s, []).append(k)
        ends.setdefault(e, []).append(k)
    parent = list(range(len(h.coast)))

    def root(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    for ks in ends.values():
        for k in ks[1:]:
            parent[root(k)] = root(ks[0])
    open_comp = {root(ks[0]) for n, ks in ends.items() if len(ks) == 1}
    if cfg.get("island"):
        # an island region: its coast is the closed ring nearest the first anchor
        a0 = cfg["anchors"][0]
        near = min(range(len(h.coast)), key=lambda k: min(km(a0, {"lat": la, "lon": lo}) for la, lo in h.coast[k][2][::10] or h.coast[k][2][:1]))
        open_comp = {root(near)}
    for k0 in cfg.get("extreme_mainland_rings", []):
        # a closed ring that is mainland all the same (Vendsyssel-Thy, north of the Limfjord): give a point on it
        near = min(range(len(h.coast)), key=lambda k: min(km(k0, {"lat": la, "lon": lo}) for la, lo in h.coast[k][2][::10] or h.coast[k][2][:1]))
        open_comp.add(root(near))
    lat0 = math.radians((area["south"] + area["north"]) / 2)
    kx, ky = 111320 * math.cos(lat0), 110540

    def xy(pts):
        a = np.array(pts, dtype=float).reshape(-1, 2)
        return np.c_[a[:, 1] * kx, a[:, 0] * ky]
    coast = []
    for k, (_, _, pts) in enumerate(h.coast):
        if root(k) not in open_comp:
            continue
        c = xy(pts)
        for p, q in zip(c, c[1:]):  # densify to about 50 m
            n = max(1, int(np.hypot(*(q - p)) // 50))
            coast += [p + (q - p) * t / n for t in range(n)]
    coast = np.array(coast)
    road = xy(h.road)
    near = cKDTree(coast).query(road, distance_upper_bound=1000)[0] < 1000
    road, road_ll = road[near], np.array(h.road)[near]
    # extreme_exclude: boxes [west, south, east, north] of islands whose coast the window cut open, so that it
    # looks like mainland coast (Mull, the German Wadden islands): their roads are never extreme points
    for w_, s_, e_, n_ in cfg.get("extreme_exclude", []):
        keep = ~((road_ll[:, 1] >= w_) & (road_ll[:, 1] <= e_) & (road_ll[:, 0] >= s_) & (road_ll[:, 0] <= n_))
        road, road_ll = road[keep], road_ll[keep]
    print(f"extreme points: {len(h.coast)} coastline ways, {near.sum()} road points within 1 km of the sea", flush=True)
    a, z = cfg["anchors"][0], cfg["anchors"][-1]
    found = []
    allowed = cfg.get("extreme_directions", list(DIRECTIONS))  # a country split into several coasts: only its own extremes
    for name, (dx, dy) in DIRECTIONS.items():
        if name not in allowed:
            continue
        i = int(np.argmax(road @ np.array([dx, dy]) / math.hypot(dx, dy)))
        pt = {"lat": round(float(road_ll[i][0]), 6), "lon": round(float(road_ll[i][1]), 6)}
        if not cfg.get("island") and min(km(pt, a), km(pt, z)) < 10:
            continue  # on a coast, the ends are the borders; an island round trip has no ends
        same = next((x for x in found if km(x, pt) < 10), None)  # two capes close together: one waypoint
        if same:
            same["dirs"].append(name)
        else:
            found.append(dict(pt, dirs=[name]))
    country = cfg.get("country_name", cfg["name"].split(":")[0])
    for x in found:
        # a cape riders know ("Cabo ...", "Cap ...") before a nearby headland with a local name ("Punta ...")
        big = lambda kind, nm: 0 if kind == 0 and nm.split()[0].lower() in ("cabo", "cap", "cape", "capo", "kap", "kapp") else 1
        named = sorted((big(kind, nm), kind, km(x, {"lat": la, "lon": lo}), nm) for kind, la, lo, nm in h.named)
        named = [(kind, d, nm) for _, kind, d, nm in named]
        named = [(kind, d, nm) for kind, d, nm in named if d < (2 if kind < 2 else 3)]
        dirs = x.pop("dirs")
        label = " and ".join(d + "most" for d in dirs)
        scope = cfg.get("extreme_scope", f"mainland {country}")
        x["note"] = f"{label[0].upper() + label[1:]} point of {scope} you can ride to"
        if named:
            x["name"] = named[0][2]
        else:  # nothing named at the point itself: name it after the nearest place
            near = sorted((km(x, {"lat": la, "lon": lo}), nm) for kind, la, lo, nm in h.named if kind == 2)
            x["name"] = f"{label[0].upper() + label[1:]} point" + (f" near {near[0][1]}" if near and near[0][0] < 15 else "")
        x["extreme"] = dirs[0]
        print(f"  {x['name']}: {x['note']} ({x['lat']}, {x['lon']})", flush=True)
    return found


TIDAL_WATER = {"river", "estuary", "lagoon", "tidal", "bay"}
TIDAL_WETLAND = {"tidalflat", "saltmarsh", "mangrove"}


def is_tidal_water(t):
    """Water areas that can be part of the sea where they meet it: estuaries, lagoons, tidal flats.
    Lakes and ponds are not."""
    if t.get("tidal") == "yes":
        return True
    if t.get("natural") == "water":
        return t.get("water") in TIDAL_WATER
    if t.get("natural") == "wetland":
        return t.get("wetland") in TIDAL_WETLAND
    return t.get("natural") == "bay"


class Collect(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.el = []

    def area(self, a):
        t = dict(a.tags)
        if not is_tidal_water(t):
            return
        try:
            for outer in a.outer_rings():
                ring = [[round(n.lon, 6), round(n.lat, 6)] for n in outer]
                holes = [[[round(n.lon, 6), round(n.lat, 6)] for n in inner] for inner in a.inner_rings(outer)]
                if len(ring) >= 4:
                    self.el.append({"type": "water", "id": a.id, "outer": ring, "inner": holes,
                                    "tags": {k: t[k] for k in ("natural", "water", "wetland", "tidal") if k in t}})
        except (osmium.InvalidLocationError, RuntimeError):
            return

    def node(self, n):
        t = dict(n.tags)
        if not t or not n.location.valid():
            return
        if "barrier" in t or t.get("place") in PLACES or t.get("tourism") in SLEEP or t.get("amenity") in EAT:
            self.el.append({"type": "node", "id": n.id, "lat": round(n.location.lat, 7),
                            "lon": round(n.location.lon, 7), "tags": t})

    def way(self, w):
        t = dict(w.tags)
        keep_line = "highway" in t or t.get("natural") == "coastline" or t.get("route") == "ferry"
        poi = t.get("tourism") in SLEEP or t.get("amenity") in EAT
        if not (keep_line or poi):
            return
        try:
            geom = [{"lat": round(nd.lat, 7), "lon": round(nd.lon, 7)} for nd in w.nodes]
        except osmium.InvalidLocationError:
            return
        if not geom:
            return
        if keep_line:
            self.el.append({"type": "way", "id": w.id, "nodes": [nd.ref for nd in w.nodes], "geometry": geom, "tags": t})
        else:
            c = {"lat": sum(g["lat"] for g in geom) / len(geom), "lon": sum(g["lon"] for g in geom) / len(geom)}
            self.el.append({"type": "way", "id": w.id, "center": c, "tags": t})


def region_pbf(cfg, pbf_dir, out_dir):
    """Cut the region (all windows, with some room) out of the country file and any neighbouring country files,
    and merge them: windows across a border then have both countries' roads and coastline."""
    from shapely.geometry import box, mapping
    from shapely.ops import unary_union
    files = [os.path.join(pbf_dir, os.path.basename(u)) for u in [cfg["pbf_url"]] + cfg.get("extra_pbf_urls", [])]
    area = unary_union([box(w["bbox"]["west"] - .1, w["bbox"]["south"] - .1, w["bbox"]["east"] + .1, w["bbox"]["north"] + .1)
                        for w in windows(cfg)])
    poly = os.path.join(out_dir, "_region.geojson")
    json.dump({"type": "Feature", "properties": {}, "geometry": mapping(area)}, open(poly, "w"))
    cuts = []
    for k, f in enumerate(files):
        cut = os.path.join(out_dir, f"_region{k}.pbf")
        subprocess.run(["osmium", "extract", "-p", poly, "-s", "complete_ways", f, "-o", cut, "--overwrite"], check=True)
        cuts.append(cut)
        print(f"cut the region out of {os.path.basename(f)}", flush=True)
    out = os.path.join(out_dir, "_region.pbf")
    if len(cuts) == 1:
        os.replace(cuts[0], out)
    else:
        # country files are cut on different days: an object can be in two of them in different versions.
        # Merge them as a history file and keep, of each object, only the newest version.
        hist = os.path.join(out_dir, "_region.osh.pbf")
        subprocess.run(["osmium", "merge", "--with-history", *cuts, "-o", hist, "--overwrite"], check=True)
        for c in cuts:
            os.remove(c)
        subprocess.run(["osmium", "time-filter", hist, "-o", out, "--overwrite"], check=True)
        os.remove(hist)
        print("merged the country files (newest version of each object)", flush=True)
    os.remove(poly)
    return out


def main():
    cfg_path, pbf_dir, out_dir = sys.argv[1:4]
    cfg = json.load(open(cfg_path))
    os.makedirs(out_dir, exist_ok=True)
    pbf = region_pbf(cfg, pbf_dir, out_dir)
    extremes = find_extremes(cfg, pbf, out_dir) if cfg.get("extreme_points", True) else []
    json.dump(extremes, open(os.path.join(out_dir, "extremes.json"), "w"), ensure_ascii=False, indent=1)
    wins = [(w["id"], w["start"], w["end"], w["bbox"], w["via"]) for w in windows(cfg, extremes)]
    cut_dir = os.path.join(out_dir, "_cut")
    os.makedirs(cut_dir, exist_ok=True)
    # a few windows per pass over the country file: each extract keeps its own node-id set in memory
    batch = int(os.environ.get("EXTRACT_BATCH", "2"))
    t0 = time.time()
    for k in range(0, len(wins), batch):
        group = wins[k:k + batch]
        ext = {"directory": cut_dir, "extracts": [
            {"output": f"{wid}.pbf", "bbox": [b["west"], b["south"], b["east"], b["north"]]} for wid, _, _, b, _ in group]}
        json.dump(ext, open(os.path.join(cut_dir, "extracts.json"), "w"))
        subprocess.run(["osmium", "extract", "-c", os.path.join(cut_dir, "extracts.json"), "-s", "complete_ways",
                        pbf, "--overwrite"], check=True)
        print(f"cut windows {', '.join(g[0] for g in group)} ({time.time() - t0:.0f} s)", flush=True)
    for wid, p, q, b, via in wins:
        wdir = os.path.join(out_dir, wid)
        os.makedirs(wdir, exist_ok=True)
        cut, filt = os.path.join(cut_dir, f"{wid}.pbf"), os.path.join(wdir, "filtered.pbf")
        subprocess.run(["osmium", "tags-filter", cut, "w/highway", "w/natural=coastline", "w/route=ferry",
                        "n/barrier", "n/place", "nwr/tourism", "nwr/amenity", "wr/natural=water,wetland,bay", "wr/tidal=yes",
                        "-o", filt, "--overwrite"], check=True)
        h = Collect()
        h.apply_file(filt, locations=True)
        with gzip.open(os.path.join(wdir, "osm.json.gz"), "wt") as f:
            json.dump({"elements": h.el}, f, separators=(",", ":"))
        json.dump({"id": wid, "start": p, "end": q, "via": via, "bbox": b}, open(os.path.join(wdir, "window.json"), "w"))
        os.remove(cut)
        os.remove(filt)
        n_ways = sum(1 for e in h.el if e["type"] == "way" and "geometry" in e)
        print(f"window {wid} {p['name']} -> {q['name']}" + (f" via {', '.join(v['name'] for v in via)}" if via else "")
              + f": {n_ways} ways", flush=True)
    os.remove(os.path.join(cut_dir, "extracts.json"))
    os.rmdir(cut_dir)
    os.remove(pbf)


if __name__ == "__main__":
    main()
