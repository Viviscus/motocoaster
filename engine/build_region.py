"""Compute every window of a region and join them into one continuous route per version.

Usage: python engine/build_region.py regions/portugal/config.json work/portugal outputs/portugal
"""
import json
import math
import os
import subprocess
import sys

from shapely.geometry import LineString

sys.path.insert(0, os.path.dirname(__file__))
from region_windows import windows  # noqa: E402

HERE = os.path.dirname(__file__)
ROUTE_VARIANTS = ["standard", "coastal_paved_land", "coastal_paved_ferry", "coastal_gravel_land", "coastal_gravel_ferry"]
ALL_VARIANTS = ROUTE_VARIANTS + ["exploration"]


def simplify_keep(coords, tol, must):
    """Indices of a simplified polyline (Douglas-Peucker), always keeping the indices in `must`."""
    if len(coords) < 3:
        return list(range(len(coords)))
    sc = LineString(coords).simplify(tol, preserve_topology=False).coords
    keep, j = set(must) | {0, len(coords) - 1}, 0
    for i, c in enumerate(coords):
        if j < len(sc) and c[0] == sc[j][0] and c[1] == sc[j][1]:
            keep.add(i)
            j += 1
    return sorted(keep)


def spur_overlap(a, b, tol_m=30, max_m=5000):
    """Where route `a` ends by riding in on a spur and route `b` starts by riding back out on the same road (or its
    other carriageway), return (i, j): `a` can be cut after a[i] and continued with b[j + 1:]. None if they don't overlap."""
    from shapely.geometry import Point
    lat0 = math.radians(a[-1][1])
    to_m = lambda c: (c[0] * 111320 * math.cos(lat0), c[1] * 110540)
    tail = [to_m(c) for c in a[-400:]]
    off = len(a) - len(tail)
    if len(tail) < 2:
        return None
    line = LineString(tail)
    best, run = None, 0.0
    for j in range(1, len(b)):
        p, q = to_m(b[j - 1]), to_m(b[j])
        run += math.dist(p, q)
        if run > max_m:
            break
        pt = Point(q)
        back = line.length - line.project(pt)  # how far back along `a` from its end
        if line.distance(pt) > tol_m or back < 0.5 * run - 20:
            break
        best = (j, back)
    if best is None or best[1] < 50:
        return None
    j, _ = best
    q = to_m(b[j])
    i = min(range(len(tail) - 1), key=lambda k: math.dist(tail[k], q))
    return off + i, j


def write_gpx(path, name, coords):
    with open(path, "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Motocoaster" '
                'xmlns="http://www.topografix.com/GPX/1/1">\n'
                f'  <metadata><name>{name}</name><copyright author="OpenStreetMap contributors">'
                '<license>https://opendatacommons.org/licenses/odbl/</license></copyright></metadata>\n'
                f'  <trk><name>{name}</name><trkseg>\n')
        for lon, lat in coords:
            f.write(f'      <trkpt lat="{lat:.5f}" lon="{lon:.5f}"/>\n')
        f.write("  </trkseg></trk>\n</gpx>\n")


def src_name(src, wcfg):
    return wcfg["start"]["name"]


def window_config(cfg, work_dir, wid):
    w = json.load(open(os.path.join(work_dir, wid, "window.json")))
    return {"id": f"{cfg['id']}-{wid}", "name": f"{w['start']['name']} to {w['end']['name']}",
            "bbox": w["bbox"], "start": w["start"], "end": w["end"], "via": w.get("via", []),
            "projected_crs": cfg["projected_crs"], "island": cfg.get("island", False),
            # ferry_required on a window's first anchor: no road goes round there, so every version takes the ferry
            "ferry_required": bool(w["start"].get("ferry_required")),
            "ferry_exclude": cfg.get("ferry_exclude", [])}


def compute_window(cfg, work_dir, wid):
    wout = os.path.join(work_dir, wid, "out")
    os.makedirs(wout, exist_ok=True)
    wcfg = window_config(cfg, work_dir, wid)
    wcfg_path = os.path.join(wout, "config.json")
    json.dump(wcfg, open(wcfg_path, "w"), indent=1, ensure_ascii=False)
    print(f"== window {wid}: {wcfg['name']}", flush=True)
    r = subprocess.run([sys.executable, os.path.join(HERE, "build_route.py"), wcfg_path,
                        os.path.join(work_dir, wid), wout, "--light"])
    ok = r.returncode == 0 and os.path.exists(os.path.join(wout, "lines.json"))
    open(os.path.join(wout, "STATUS"), "w").write("ok" if ok else "failed")
    print(f"{'ok' if ok else '!! failed'}: window {wid}", flush=True)
    return ok


def main():
    mode = sys.argv[1]
    if mode == "window":  # build_region.py window <cfg> <work_dir> <wid>
        cfg = json.load(open(sys.argv[2]))
        sys.exit(0 if compute_window(cfg, sys.argv[3], sys.argv[4]) else 1)
    if mode == "all":  # build_region.py all <cfg> <work_dir> <out_dir>: compute every window, then join
        cfg = json.load(open(sys.argv[2]))
        for wid in by_number(d for d in os.listdir(sys.argv[3]) if os.path.exists(os.path.join(sys.argv[3], d, "window.json"))):
            compute_window(cfg, sys.argv[3], wid)
    join(*sys.argv[2:5])


def by_number(names):
    """Window ids in route order: "9" before "10", and "100" after "99" (plain sorting put 100-110 after 10)."""
    return sorted(names, key=lambda d: (0, int(d), "") if d.isdigit() else (1, 0, d))


def join(cfg_path, work_dir, out_dir):
    cfg = json.load(open(cfg_path))
    os.makedirs(out_dir, exist_ok=True)
    done = []
    for wid in by_number(os.listdir(work_dir)):
        st = os.path.join(work_dir, wid, "out", "STATUS")
        if os.path.exists(st) and open(st).read() == "ok":
            done.append((wid, json.load(open(os.path.join(work_dir, wid, "out", "config.json"))),
                         os.path.join(work_dir, wid, "out")))

    # ---- join
    lines = {v: {"coords": [], "km": [], "h": [], "ferry_ends": [], "unpaved_km": [], "stops": []} for v in ROUTE_VARIANTS}
    feats, base, agg, inland, failed = [], [], {v: None for v in ALL_VARIANTS}, [], []
    shore_feats = []
    expected = {w["id"] for w in windows(cfg)}
    failed = by_number(expected - {d[0] for d in done})
    for wid, wcfg, wout in done:
        wl = json.load(open(os.path.join(wout, "lines.json")))
        wm = json.load(open(os.path.join(wout, "metrics.json")))
        for v in ROUTE_VARIANTS:
            src = wl.get(v) or wl.get(wm[v].get("same_as", ""))
            L = lines[v]
            off_km = L["km"][-1] if L["km"] else 0
            off_h = L["h"][-1] if L["h"] else 0
            off_f = L["ferry_ends"][-1] if L["ferry_ends"] else 0
            off_u = L["unpaved_km"][-1] if L["unpaved_km"] else 0
            skip = 1 if L["coords"] else 0
            # where two windows meet at an anchor on a spur, the first rides in and the second rides back out on
            # the same road: cut that out-and-back so the route turns where the roads part
            n = spur_overlap(L["coords"], src["coords"]) if L["coords"] else None
            if n:
                c, n = n  # L ends in at L[c] ... and src rides back out to src[n] on the same road
                cut = c + 1
                trimmed_km = L["km"][-1] - L["km"][cut - 1]
                # towns on the cut-off spur stay stops: reached from the turning point, off the route
                for st in L["stops"]:
                    if st["idx"] >= cut:
                        back = L["coords"][cut - 1:st["idx"] + 1]
                        st.update(conn=st["conn"] + back[::-1][1:], conn_m=round(st["conn_m"] + 1000 * (L["km"][st["idx"]] - L["km"][cut - 1])),
                                  idx=cut - 1)
                for st in src["stops"]:
                    if st["idx"] < n:
                        st.update(conn=st["conn"] + src["coords"][st["idx"]:n + 1][1:],
                                  conn_m=round(st["conn_m"] + 1000 * (src["km"][n] - src["km"][st["idx"]])), idx=n)
                for k in ("coords", "km", "h", "ferry_ends", "unpaved_km"):
                    del L[k][cut:]
                print(f"window {wid}: removed {2 * trimmed_km:.1f} km out and back at {src_name(src, wcfg)}", flush=True)
                off_km, off_h = L["km"][-1] - src["km"][n], L["h"][-1] - src["h"][n]
                off_f, off_u = L["ferry_ends"][-1] - src["ferry_ends"][n], L["unpaved_km"][-1] - src.get("unpaved_km", src["km"])[n]
                skip = n + 1
            base_idx = len(L["coords"]) - skip
            names = {st["name"] for st in L["stops"]}
            for st in src["stops"]:
                if st["name"] in names or st["idx"] < skip - 1:
                    continue
                st = dict(st, idx=st["idx"] + base_idx, window=wid)
                L["stops"].append(st)
            L["coords"] += src["coords"][skip:]
            L["km"] += [round(x + off_km, 3) for x in src["km"][skip:]]
            L["h"] += [round(x + off_h, 3) for x in src["h"][skip:]]
            L["ferry_ends"] += [x + off_f for x in src["ferry_ends"][skip:]]
            L["unpaved_km"] += [round(x + off_u, 3) for x in src.get("unpaved_km", [0] * len(src["km"]))[skip:]]
        for v in ALL_VARIANTS:
            m = wm[v]
            a = agg[v] or {"length_km": 0, "riding_time_h": 0, "km_unpaved": 0, "ferry_crossings": 0,
                           "km_by_access_status": {}, "_pts": 0, "_w500": 0, "_w1k": 0, "same_all": True}
            a["length_km"] += m["length_km"]
            a["riding_time_h"] += m["riding_time_h"]
            a["km_unpaved"] += m["km_unpaved"]
            a["ferry_crossings"] += m.get("ferry_crossings", 0)
            for k, x in m["km_by_access_status"].items():
                a["km_by_access_status"][k] = a["km_by_access_status"].get(k, 0) + x
            n = m["shoreline_coverage"]["shore_points"]
            a["_pts"] += n
            a["_w500"] += m["shoreline_coverage"]["within_500m"] * n
            a["_w1k"] += m["shoreline_coverage"]["within_1km"] * n
            a["same_all"] = a["same_all"] and "same_as" in m
            agg[v] = a
        for st in wm["coastal_gravel_land"]["inland_stretches"]:
            inland.append(dict(st, window=wcfg["name"]))
        bm = json.load(open(os.path.join(wout, "basemap.geojson")))
        base += bm["features"]
        rg = json.load(open(os.path.join(wout, "routes.geojson")))
        shore_feats += [f for f in rg["features"] if f["properties"]["variant"] == "shoreline"]

    metrics = {}
    for v, a in agg.items():
        if not a:
            continue
        pts = a["_pts"] or 1
        m = {"variant": v, "length_km": round(a["length_km"], 1), "riding_time_h": round(a["riding_time_h"], 2),
             "average_speed_kmh": round(a["length_km"] / a["riding_time_h"], 1) if a["riding_time_h"] else 0,
             "shoreline_coverage": {"within_500m": round(a["_w500"] / pts, 3), "within_1km": round(a["_w1k"] / pts, 3),
                                    "shore_points": a["_pts"]},
             "km_unpaved": round(a["km_unpaved"], 1), "ferry_crossings": a["ferry_crossings"],
             "km_by_access_status": {k: round(x, 1) for k, x in a["km_by_access_status"].items()}}
        if v.endswith("_ferry") and a["same_all"]:
            m["same_as"] = v.replace("_ferry", "_land")
        if v in lines:
            m["stops"] = len(lines[v]["stops"])
        metrics[v] = m
    inland.sort(key=lambda s: -s["km"])
    metrics["coastal_gravel_land"]["inland_stretches"] = [
        dict(km=s["km"], max_distance_m=s["max_distance_m"], roads=[s["window"]] + s["roads"][:4]) for s in inland if s["km"] >= 3][:20]
    metrics["settings"] = {"shore_sample_spacing_m": 100}
    metrics["windows"] = {"total": len(expected), "computed": len(done), "failed": failed}

    # ---- outputs: full GPX, simplified lines for the map
    for f in os.listdir(out_dir):
        if f.endswith(".gpx"):
            os.remove(os.path.join(out_dir, f))
    slim = {}
    for v, L in lines.items():
        if not L["coords"]:
            continue
        if v.startswith("coastal_") and "same_as" not in metrics[v]:
            label = f"{'paved' if 'paved' in v else 'gravel allowed'}, {'with ferries' if 'ferry' in v else 'no ferries'}"
            write_gpx(os.path.join(out_dir, f"{v}.gpx"), f"Motocoaster {cfg['name']} ({label})", L["coords"])
        keep = simplify_keep(L["coords"], 0.00005, [st["idx"] for st in L["stops"]])  # about 5 m
        remap = {i: k for k, i in enumerate(keep)}
        slim[v] = {"coords": [L["coords"][i] for i in keep], "km": [L["km"][i] for i in keep],
                   "h": [L["h"][i] for i in keep], "ferry_ends": [L["ferry_ends"][i] for i in keep],
                   "unpaved_km": [L["unpaved_km"][i] for i in keep],
                   "stops": [dict(st, idx=remap[st["idx"]],
                                  conn=[list(c) for c in LineString(st["conn"]).simplify(0.00005).coords]
                                  if len(st["conn"]) > 1 else st["conn"])
                             for st in L["stops"]]}
        if "same_as" not in metrics[v]:
            feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": slim[v]["coords"]},
                          "properties": {"variant": v, "name": cfg["name"], "highway": "route", "status": "public",
                                         "reason": "", "meters": round(L["km"][-1] * 1000), "distance_to_shore_m": ""}})
    for f in shore_feats:
        c = LineString(f["geometry"]["coordinates"]).simplify(0.0003).coords
        feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": [list(x) for x in c]},
                      "properties": {"variant": "shoreline"}})
    json.dump(slim, open(os.path.join(out_dir, "lines.json"), "w"), separators=(",", ":"))
    json.dump({"type": "FeatureCollection", "features": feats}, open(os.path.join(out_dir, "routes.geojson"), "w"),
              separators=(",", ":"))
    json.dump({"type": "FeatureCollection", "features": base}, open(os.path.join(out_dir, "basemap.geojson"), "w"),
              separators=(",", ":"))
    a, z = cfg["anchors"][0], cfg["anchors"][-1]
    lats = [x["lat"] for x in cfg["anchors"]]
    lons = [x["lon"] for x in cfg["anchors"]]
    page_cfg = {"id": cfg["id"], "name": cfg["name"], "start": a, "end": z, "projected_crs": cfg["projected_crs"],
                "bbox": {"south": min(lats) - 0.4, "north": max(lats) + 0.4, "west": min(lons) - 0.6, "east": max(lons) + 0.6}}
    json.dump(page_cfg, open(os.path.join(out_dir, "page_config.json"), "w"), ensure_ascii=False, indent=1)
    metrics["benchmark"] = page_cfg
    json.dump(metrics, open(os.path.join(out_dir, "metrics.json"), "w"), indent=1, ensure_ascii=False)
    for v, m in metrics.items():
        if isinstance(m, dict) and "length_km" in m:
            print(f"{v:22s} {m['length_km']:7.1f} km {m['riding_time_h']:6.1f} h  1km {m['shoreline_coverage']['within_1km']:.0%}"
                  f"  ferries {m['ferry_crossings']}  stops {m.get('stops', '-')}" + ("  (same)" if "same_as" in m else ""))
    print("windows failed:", failed)


if __name__ == "__main__":
    main()
