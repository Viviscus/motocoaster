"""Download roads and coastline for one benchmark area from the Overpass API.

Usage: python engine/fetch_osm.py benchmarks/portugal-01/config.json data/portugal-01

Writes <out_dir>/osm.json (raw Overpass JSON, ways with node ids, geometry and tags).
Data (c) OpenStreetMap contributors, ODbL.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]


def build_query(b):
    bbox = f"{b['south']},{b['west']},{b['north']},{b['east']}"
    return f"""
[out:json][timeout:300];
(
  way["highway"]({bbox});
  way["natural"="coastline"]({bbox});
  way["route"="ferry"]({bbox});
);
out body geom;
node["barrier"]({bbox});
out body;
node["place"~"^(city|town|village|hamlet)$"]({bbox});
out body;
nwr["tourism"~"^(hotel|guest_house|hostel|motel|apartment|chalet|camp_site|caravan_site)$"]({bbox});
out center tags;
nwr["amenity"~"^(restaurant|cafe|fast_food|bar|pub)$"]({bbox});
out center tags;
"""


def main():
    config_path, out_dir = sys.argv[1], sys.argv[2]
    with open(config_path) as f:
        config = json.load(f)
    query = build_query(config["bbox"])
    data = urllib.parse.urlencode({"data": query}).encode()
    last_error = None
    for attempt in range(6):
        for url in ENDPOINTS:
            try:
                print(f"Querying {url} (attempt {attempt + 1})", flush=True)
                req = urllib.request.Request(url, data=data, headers={"User-Agent": "motocoaster/0.1"})
                with urllib.request.urlopen(req, timeout=360) as resp:
                    payload = json.loads(resp.read())
                ways = [e for e in payload.get("elements", []) if e["type"] == "way"]
                if not ways:
                    raise RuntimeError("empty result")
                os.makedirs(out_dir, exist_ok=True)
                if config.get("gzip"):
                    import gzip
                    with gzip.open(os.path.join(out_dir, "osm.json.gz"), "wt") as f:
                        json.dump(payload, f, separators=(",", ":"))
                else:
                    with open(os.path.join(out_dir, "osm.json"), "w") as f:
                        json.dump(payload, f, separators=(",", ":"))
                n_coast = sum(1 for w in ways if w.get("tags", {}).get("natural") == "coastline")
                print(f"Saved {len(ways)} ways ({n_coast} coastline) to {out_dir}/osm.json")
                return
            except Exception as exc:  # try next endpoint
                last_error = exc
                print(f"  failed: {exc}", flush=True)
        time.sleep(60)
    raise SystemExit(f"All Overpass endpoints failed: {last_error}")


if __name__ == "__main__":
    main()
