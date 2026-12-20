# Motocoaster

Motorcycle routes that follow the coastline as closely as the law allows, on the smallest public roads.

## How it works (phase 1)

1. `engine/fetch_osm.py` downloads roads and coastline for a benchmark area (run by GitHub Actions, committed to `data/`).
2. `engine/build_route.py` builds three variants and writes them to `outputs/<benchmark>/`:
   - **standard**: conventional fastest route, for comparison
   - **coastal**: public roads and confirmed open gravel roads only, as close to the sea as possible
   - **exploration**: like coastal, but also uses tracks whose motorcycle access is not confirmed (internal research only, never published)
3. Each run produces GeoJSON, GPX, a road audit CSV, metrics and an interactive map.

## Benchmarks

- `portugal-01`: Odeceixe Mar Beach to Almograve (Costa Vicentina)
- `portugal-02`: Setúbal to Comporta (ferry test: Setúbal–Tróia car ferry vs. riding around the Sado estuary)

Map data (c) OpenStreetMap contributors, ODbL.

## Running locally

```
pip install -r requirements.txt
python engine/build_route.py benchmarks/portugal-01/config.json data/portugal-01 outputs/portugal-01
python engine/make_map.py benchmarks/portugal-01/config.json outputs/portugal-01
```
Open `outputs/portugal-01/map.html` in a browser.

## Routing rules (decided)

- Dead-end roads (beach access, viewpoints) are skipped: the route never rides in and back out the same way.
- No town-street detours: where the route would leave a main road for the streets of a town or estate and come back to the same main road, it stays on the main road, unless those streets are mostly a seafront. Riders explore towns themselves.
- Where two stretches meet at a town off the coast road, the route turns where the roads part; the town stays a stop, reached from there. Anchors the route would ride into and back out of get a "road" point (engine/anchor_roads.py, run on a built region with --write): windows start and end there instead of in the town centre.
- Every section is published in four versions: paved only or gravel allowed, each with or without ferries. Ferries are used only if they explicitly carry motor vehicles and save a real detour.
- Riders choose any town or village along the route as start and end (within 3 km by road of the coastal route); hamlets count too if they have somewhere to sleep and somewhere to eat within 500 m. No fixed sections.

## Whole regions

`regions/<name>/config.json` lists anchor towns along the coast. The `Build region` workflow downloads the country map file and cuts one window per pair of neighbouring anchors in one pass (`engine/extract_windows.py`), computes all windows in parallel (`engine/build_region.py window`), then joins them into one continuous route per version (`engine/build_region.py join`). Results and per-window logs go to `outputs/<name>/` and `logs/`.

## Website

`site/` is the public website: a static page (Leaflet map, ride planner, GPX download) that reads `site/data/<region>.json`, written by `engine/build_site.py` after every region run. The `Deploy website branch` workflow copies `site/` to the `deploy` branch, which the web host pulls.
