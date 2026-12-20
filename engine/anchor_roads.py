"""Find anchor towns that the joined route rides into and back out of, and the point where it should pass them.

Usage: python engine/anchor_roads.py regions/<region>/config.json outputs/<region> [--write]
For each boundary anchor (not the region's first or last) where the route goes in to the town and back out
(both legs within 80 m of each other where they part), sets the anchor's "road" point to where the legs part.
Windows then start and end there; the town stays a stop, reached from that point. Re-run after a rebuild:
anchors that already have a "road" point are kept.
"""
import json
import math
import sys


def main():
    cfg_path, out_dir = sys.argv[1:3]
    cfg = json.load(open(cfg_path))
    L = json.load(open(f"{out_dir}/lines.json"))["coastal_gravel_land"]
    c, km = L["coords"], L["km"]
    lat0 = math.radians(c[0][1])
    xy = [(lo * 111320 * math.cos(lat0), la * 110540) for lo, la in c]
    bounds = [i for i, a in enumerate(cfg["anchors"]) if not a.get("via")][1:-1]
    changed = 0
    for i in bounds:
        a = cfg["anchors"][i]
        if a.get("road"):
            continue
        p = (a["lon"] * 111320 * math.cos(lat0), a["lat"] * 110540)
        apex = min(range(len(xy)), key=lambda k: math.dist(xy[k], p))
        if math.dist(xy[apex], p) > 3000:
            continue
        # the widest in-and-out around the apex: a point before it and one after it, close together
        best = None
        j = apex
        while j < len(xy) - 1 and km[j] - km[apex] < 8:
            j += 1
            for k in range(apex, -1, -1):
                if km[apex] - km[k] > 8:
                    break
                if math.dist(xy[k], xy[j]) <= 80 and (best is None or km[j] - km[k] > best[2]):
                    best = (k, j, km[j] - km[k])
        if best and best[2] >= 0.3:
            k, j, length = best
            a["road"] = {"lat": round(c[k][1], 6), "lon": round(c[k][0], 6)}
            changed += 1
            print(f"{a['name']}: route passes at {a['road']['lat']}, {a['road']['lon']} instead of riding "
                  f"{length:.1f} km in and out")
    if "--write" in sys.argv and changed:
        json.dump(cfg, open(cfg_path, "w"), indent=1, ensure_ascii=False)
        open(cfg_path, "a").write("\n")


if __name__ == "__main__":
    main()
