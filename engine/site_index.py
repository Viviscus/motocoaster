"""Rebuild site/data/regions.json (the list of coasts on the website) from the region files next to it.

Run after every region build, also after pulling other builds' results: the list is derived, never merged.
Usage: python engine/site_index.py site/data
"""
import glob
import json
import os
import sys


def main():
    site_data = sys.argv[1]
    idx = []
    for path in sorted(glob.glob(os.path.join(site_data, "*.json"))):
        if os.path.basename(path) == "regions.json":
            continue
        r = json.load(open(path))
        vs = r["versions"]
        v = vs["coastal_gravel_land"]
        v = vs[v["same_as"]] if "same_as" in v else v
        idx.append({"id": r["id"], "name": r["name"], "file": os.path.basename(path), "km": round(v["km"][-1]),
                    "stops": len(v["stops"]), "updated": r["updated"], "island": r.get("island", False)})
    # the mainland coasts first, then the islands, each alphabetically
    idx.sort(key=lambda x: (x["island"], x["name"]))
    json.dump(idx, open(os.path.join(site_data, "regions.json"), "w"), indent=1, ensure_ascii=False)
    print(f"regions.json: {', '.join(x['name'] for x in idx)}")


if __name__ == "__main__":
    main()
