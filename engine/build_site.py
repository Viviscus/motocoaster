"""Export a region's routes as website data.

Usage: python engine/build_site.py outputs/portugal site/data
Writes site/data/<region>.json and updates site/data/regions.json.
"""
import datetime
import json
import os
import sys

VERSIONS = ["coastal_paved_land", "coastal_paved_ferry", "coastal_gravel_land", "coastal_gravel_ferry"]


def main():
    out_dir, site_data = sys.argv[1:3]
    lines = json.load(open(os.path.join(out_dir, "lines.json")))
    metrics = json.load(open(os.path.join(out_dir, "metrics.json")))
    cfg = json.load(open(os.path.join(out_dir, "page_config.json")))
    region = {"id": cfg["id"], "name": cfg["name"].split(":")[0], "title": cfg["name"], "bbox": cfg["bbox"],
              "updated": datetime.date.today().isoformat(), "versions": {}}
    for v in VERSIONS:
        m = metrics[v]
        if "same_as" in m:
            region["versions"][v] = {"same_as": m["same_as"]}
            continue
        L = lines[v]
        region["versions"][v] = {
            "coords": [[round(c[0], 5), round(c[1], 5)] for c in L["coords"]],
            "km": [round(x, 2) for x in L["km"]],
            "h": [round(x, 3) for x in L["h"]],
            "ferry": L["ferry_ends"],
            "unpaved": [round(x, 2) for x in L.get("unpaved_km", [0] * len(L["km"]))],
            "stops": [dict({"name": s["name"], "place": s["place"], "i": s["idx"], "conn_m": s["conn_m"],
                            "conn": [[round(c[0], 5), round(c[1], 5)] for c in s["conn"]]},
                           **({"note": s["note"]} if s.get("note") else {})) for s in L["stops"]],
        }
    os.makedirs(site_data, exist_ok=True)
    path = os.path.join(site_data, f"{cfg['id']}.json")
    json.dump(region, open(path, "w"), separators=(",", ":"), ensure_ascii=False)
    idx_path = os.path.join(site_data, "regions.json")
    idx = json.load(open(idx_path)) if os.path.exists(idx_path) else []
    idx = [r for r in idx if r["id"] != cfg["id"]]
    gl = metrics["coastal_gravel_land"]
    idx.append({"id": cfg["id"], "name": region["name"], "file": f"{cfg['id']}.json",
                "km": round(gl["length_km"]), "stops": gl.get("stops"), "updated": region["updated"]})
    json.dump(sorted(idx, key=lambda r: r["name"]), open(idx_path, "w"), indent=1, ensure_ascii=False)
    print(f"wrote {path} ({os.path.getsize(path) // 1024} KB)")


if __name__ == "__main__":
    main()
