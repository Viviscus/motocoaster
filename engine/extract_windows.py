"""Cut a country PBF into one small JSON file per window between consecutive anchors.

Usage: python engine/extract_windows.py regions/portugal/config.json country.osm.pbf work/portugal
Output: work/portugal/<NN>/osm.json.gz in the same format as fetch_osm.py (Overpass JSON).
Needs osmium-tool (CLI) and the osmium Python package.
"""
import gzip
import json
import os
import subprocess
import sys
import time

import osmium

sys.path.insert(0, os.path.dirname(__file__))
from build_route import EAT, SLEEP  # noqa: E402

PLACES = {"city", "town", "village", "hamlet"}


def windows(cfg):
    a = cfg["anchors"]
    for i in range(len(a) - 1):
        p, q = a[i], a[i + 1]
        m = max(p.get("margin_deg", cfg["default_margin_deg"]), q.get("margin_deg", cfg["default_margin_deg"]))
        bbox = {"south": min(p["lat"], q["lat"]) - m, "north": max(p["lat"], q["lat"]) + m,
                "west": min(p["lon"], q["lon"]) - m, "east": max(p["lon"], q["lon"]) + m}
        clip = cfg.get("clip", {})
        for k in ("north", "east"):
            if k in clip:
                bbox[k] = min(bbox[k], clip[k])
        for k in ("south", "west"):
            if k in clip:
                bbox[k] = max(bbox[k], clip[k])
        yield f"{i:02d}", p, q, bbox


class Collect(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.el = []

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


def main():
    cfg_path, pbf, out_dir = sys.argv[1:4]
    cfg = json.load(open(cfg_path))
    os.makedirs(out_dir, exist_ok=True)
    wins = list(windows(cfg))
    cut_dir = os.path.join(out_dir, "_cut")
    os.makedirs(cut_dir, exist_ok=True)
    # a few windows per pass over the country file: each extract keeps its own node-id set in memory
    batch = int(os.environ.get("EXTRACT_BATCH", "2"))
    t0 = time.time()
    for k in range(0, len(wins), batch):
        group = wins[k:k + batch]
        ext = {"directory": cut_dir, "extracts": [
            {"output": f"{wid}.pbf", "bbox": [b["west"], b["south"], b["east"], b["north"]]} for wid, _, _, b in group]}
        json.dump(ext, open(os.path.join(cut_dir, "extracts.json"), "w"))
        subprocess.run(["osmium", "extract", "-c", os.path.join(cut_dir, "extracts.json"), "-s", "complete_ways",
                        pbf, "--overwrite"], check=True)
        print(f"cut windows {', '.join(g[0] for g in group)} ({time.time() - t0:.0f} s)", flush=True)
    for wid, p, q, b in wins:
        wdir = os.path.join(out_dir, wid)
        os.makedirs(wdir, exist_ok=True)
        cut, filt = os.path.join(cut_dir, f"{wid}.pbf"), os.path.join(wdir, "filtered.pbf")
        subprocess.run(["osmium", "tags-filter", cut, "w/highway", "w/natural=coastline", "w/route=ferry",
                        "n/barrier", "n/place", "nwr/tourism", "nwr/amenity", "-o", filt, "--overwrite"], check=True)
        h = Collect()
        h.apply_file(filt, locations=True)
        with gzip.open(os.path.join(wdir, "osm.json.gz"), "wt") as f:
            json.dump({"elements": h.el}, f, separators=(",", ":"))
        json.dump({"id": wid, "start": p, "end": q, "bbox": b}, open(os.path.join(wdir, "window.json"), "w"))
        os.remove(cut)
        os.remove(filt)
        n_ways = sum(1 for e in h.el if e["type"] == "way" and "geometry" in e)
        print(f"window {wid} {p['name']} -> {q['name']}: {n_ways} ways", flush=True)
    os.remove(os.path.join(cut_dir, "extracts.json"))
    os.rmdir(cut_dir)


if __name__ == "__main__":
    main()
