"""Write a self-contained interactive map page for one benchmark or region.

Usage: python engine/make_map.py benchmarks/portugal-01/config.json outputs/portugal-01
"""
import json
import os
import sys

TEMPLATE = os.path.join(os.path.dirname(__file__), "map_template.html")


def main():
    config_path, out_dir = sys.argv[1:3]
    config = json.load(open(config_path))
    payload = {
        "config": config,
        "metrics": json.load(open(os.path.join(out_dir, "metrics.json"))),
        "routes": json.load(open(os.path.join(out_dir, "routes.geojson"))),
        "basemap": json.load(open(os.path.join(out_dir, "basemap.geojson"))),
        "lines": json.load(open(os.path.join(out_dir, "lines.json"))),
    }
    data = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    html = open(TEMPLATE).read().replace("__DATA__", data).replace("__TITLE__", config["name"])
    with open(os.path.join(out_dir, "map.html"), "w") as f:
        f.write(html)
    print(f"wrote {out_dir}/map.html ({len(html) // 1024} KB)")


if __name__ == "__main__":
    main()
