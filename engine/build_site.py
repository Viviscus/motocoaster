"""Export a region's routes as website data.

Usage: python engine/build_site.py outputs/portugal site/data
Writes site/data/<region>.json; engine/site_index.py then rebuilds site/data/regions.json.
"""
import datetime
import json
import os
import sys

VERSIONS = ["coastal_paved_land", "coastal_paved_ferry", "coastal_gravel_land", "coastal_gravel_ferry"]


DIRS = {"lon": ("west", "east"), "lat": ("south", "north")}


def day_rides(L, stops, anchors, hours):
    """Suggested day rides: the route cut into days of about `hours` riding, each ending in a town or city
    (somewhere to sleep). Titled by the stretches of coast (anchor areas) they cover."""
    h, coords = L["h"], L["coords"]
    total = h[-1]
    n = max(1, round(total / hours))
    # days end in places riders know: the region's anchor towns and cities; other towns only if none fits
    known = {a["name"] for a in anchors} | {a["name"] + " (finish)" for a in anchors}
    pref = [k for k, st in enumerate(stops) if st["name"] in known or st["place"] == "city"]
    towns = [k for k, st in enumerate(stops) if st["place"] in ("town", "city")]
    at = lambda k: h[stops[k]["idx"]]
    first = next((k for k in pref if at(k) < 0.5), 0)
    last = next((k for k in reversed(pref) if total - at(k) < 0.5), len(stops) - 1)
    cuts = [first]
    for d in range(1, n):
        mark = total * d / n
        for group in (pref, towns):
            cand = [k for k in group if k > cuts[-1] and abs(at(k) - mark) < hours * 0.25 and at(last) - at(k) > hours * 0.5]
            if cand:
                cuts.append(min(cand, key=lambda k: abs(at(k) - mark)))
                break
    cuts.append(last)
    # which stretch of coast each route point is on: from an anchor to the next
    def nearest(a):
        return min(range(0, len(coords), 5), key=lambda i: (coords[i][0] - a["lon"]) ** 2 + (coords[i][1] - a["lat"]) ** 2)
    marks = sorted((nearest(a), a["area"]) for a in anchors if a.get("area"))
    def area_at(i):
        cur = marks[0][1] if marks else ""
        for j, ar in marks:
            if j <= i:
                cur = ar
        return cur
    rides = []
    for a, z in zip(cuts, cuts[1:]):
        i1, i2 = stops[a]["idx"], stops[z]["idx"]
        share = {}
        for i in range(i1, i2):
            ar = area_at(i)
            share[ar] = share.get(ar, 0) + L["km"][i + 1] - L["km"][i]
        span = L["km"][i2] - L["km"][i1] or 1
        areas = [ar for ar in dict.fromkeys(area_at(i) for i in range(i1, i2 + 1)) if share.get(ar, 0) > 0.15 * span]
        title = areas[0] if len(areas) == 1 else f"{areas[0]} to {areas[-1]}" if areas else stops[a]["name"]
        rides.append({"title": title, "a": a, "z": z,
                      "via": [st["name"] for st in stops[a + 1:z] if st["place"] == "extreme"],
                      "mid": coords[(i1 + i2) // 2]})
    # the same title on several days in a row: tell them apart by where they lie (Algarve east, Algarve west)
    k = 0
    while k < len(rides):
        j = k
        while j + 1 < len(rides) and rides[j + 1]["title"] == rides[k]["title"]:
            j += 1
        group = rides[k:j + 1]
        if len(group) > 1:
            lons = [r["mid"][0] for r in group]; lats = [r["mid"][1] for r in group]
            axis = "lon" if (max(lons) - min(lons)) * 0.8 > max(lats) - min(lats) else "lat"
            vals = lons if axis == "lon" else lats
            lo, hi = DIRS[axis]
            order = sorted(range(len(group)), key=lambda q: vals[q])
            names = [lo, hi] if len(group) == 2 else [lo, "central", hi] if len(group) == 3 else None
            for rank, q in enumerate(order):
                group[q]["title"] += f" {names[rank]}" if names else f" {rank + 1}"
        k = j + 1
    for r in rides:
        r.pop("mid")
    return rides


def main():
    out_dir, site_data = sys.argv[1:3]
    region_cfg = json.load(open(sys.argv[3])) if len(sys.argv) > 3 else {}
    lines = json.load(open(os.path.join(out_dir, "lines.json")))
    metrics = json.load(open(os.path.join(out_dir, "metrics.json")))
    cfg = json.load(open(os.path.join(out_dir, "page_config.json")))
    region = {"id": cfg["id"], "name": cfg["name"].split(":")[0], "title": cfg["name"], "bbox": cfg["bbox"],
              "island": region_cfg.get("island", False),
              "updated": datetime.date.today().isoformat(), "versions": {}}
    for v in VERSIONS:
        m = metrics[v]
        if "same_as" in m:
            region["versions"][v] = {"same_as": m["same_as"]}
            continue
        L = lines[v]
        for st in L["stops"]:
            if st["place"] == "extreme":  # map names are sometimes lower case ("sa Galera grossa")
                st["name"] = st["name"][:1].upper() + st["name"][1:]
        if region_cfg.get("island") and L["stops"] and L["stops"][-1]["idx"] < len(L["coords"]) - 1:
            # a round trip ends where it started: that town is a stop at both ends
            first = L["stops"][0]
            L["stops"].append(dict(first, name=f"{first['name']} (finish)", idx=len(L["coords"]) - 1))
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
        if region_cfg.get("anchors"):
            region["versions"][v]["days"] = day_rides(L, L["stops"], region_cfg["anchors"],
                                                      region_cfg.get("day_ride_hours", 5))
    os.makedirs(site_data, exist_ok=True)
    path = os.path.join(site_data, f"{cfg['id']}.json")
    json.dump(region, open(path, "w"), separators=(",", ":"), ensure_ascii=False)
    print(f"wrote {path} ({os.path.getsize(path) // 1024} KB)")


if __name__ == "__main__":
    main()
