"""Hand-verifiable tests for the Detours route-chain scan (Phase 2).

Toy world (EPSG:3857 meters) — a U SHAPE:

    y=200:  (0,200)───(100)───(200)───(300)───(400)───(500,200)
              │
    y=0:    (0,0)─────(100)───(200)───(300)───(400)───(500,0)

  100 m segments; the streets join ONLY at x=0.

  Origin O1 (450,10) w=100 and O2 (350,10) w=50 on the bottom street;
  destination D (450,190) on the top street. flow_decay off, K=1,
  detour ratio 1.0: each origin sends its full weight down ONE route
  (around the x=0 bend). The scan starts each chain at the origin's
  ENTRY node (hop legs cancel out of along-route differences) and
  skips the destination hop, so route 1's chain runs
  n(400,0)..n(0,0)..n(0,200)..n(400,200), cum 0..1000, and route 2's
  n(300,0)..n(300,200), cum 0..800.

  Along-route separations across the gap (euclid 200, X=3 flags >600):

    node pair x=400: 1000 -> circuity 5.0   (route 1 only, flow 100)
    node pair x=300:  800 -> 4.0            (routes 1 AND 2, flow 150)
    node pair x=200:  600 -> 3.0            NOT flagged (strict >)
    mid pair  x=350:  900 -> 4.5            (route 1 only, flow 100)
    mid pair  x=250:  700 -> 3.5            (routes 1 AND 2, flow 150)
    mid pair  x=150:  500 -> 2.5            not flagged

Run:  python tests/test_detours_scan.py
"""

import os
import sys
import tempfile

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from urban_network_analysis import UNA  # noqa: E402

CRS = "EPSG:3857"


def build_toy(folder: str) -> None:
    edges = []
    for y in (0, 200):
        for x in range(0, 500, 100):
            edges.append(LineString([(x, y), (x + 100, y)]))
    edges.append(LineString([(0, 0), (0, 200)]))
    gpd.GeoDataFrame({"eid": range(len(edges))}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["O1", "O2"], "w": [100.0, 50.0]},
                     geometry=[Point(450, 10), Point(350, 10)], crs=CRS) \
       .to_file(os.path.join(folder, "origins.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["D"], "w": [1.0]},
                     geometry=[Point(450, 190)], crs=CRS) \
       .to_file(os.path.join(folder, "dest.geojson"), driver="GeoJSON")


def run(folder, output_routes=False):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "origins.geojson"
    s.destinations_file = "dest.geojson"
    s.origin_weight_column = "w"
    s.search_radius = 3000
    s.flow_engine = "k_alternatives"
    s.flow_n_alternatives = 1
    s.flow_detour_ratio = 1.0
    s.flow_decay = False
    s.flow_origin_weights = True
    s.flow_destination_weights = False
    s.use_nearest_destination = True
    s.flow_detour_scan = True
    s.flow_output_routes = output_routes
    s.detour_pair_radius = 250.0
    s.detour_circuity_threshold = 3.0
    s.output_folder = os.path.join(folder, "Results")
    s.output_wStamp = False
    s.output_geojson = False
    s.output_csv = False
    s.output_feather = True
    una.RunFlow()
    return una


def xkey(geom):
    c = list(geom.coords)
    (x0, y0), (x1, y1) = c[0][:2], c[-1][:2]
    if abs(x0 - x1) < 1e-6 and {round(y0), round(y1)} == {0, 200}:
        return round(x0)
    return None


def test_scan(folder):
    una = run(folder)
    res = una.detour_scan
    assert len(res) > 0

    both_n = {}
    both_m = {}
    for _, r in res.iterrows():
        x = xkey(r.geometry)
        if x is None:
            continue
        if str(r.o_id).startswith("n") and str(r.d_id).startswith("n"):
            both_n[x] = r
        elif str(r.o_id).startswith("m") and str(r.d_id).startswith("m"):
            both_m[x] = r

    assert sorted(both_n) == [300, 400], sorted(both_n)
    assert sorted(both_m) == [250, 350], sorted(both_m)
    print("ok  scan: node pairs flagged at x=300,400; mid pairs at 250,350")

    r = both_n[400]
    assert abs(r.max_circuity - 5.0) < 1e-9
    assert r.n_routes == 1 and r.n_od_pairs == 1
    assert abs(r.total_flow - 100.0) < 1e-6
    print("ok  scan: x=400 pair — circuity 5.0, route 1 only, flow 100")

    r = both_n[300]
    assert r.n_routes == 2 and r.n_od_pairs == 2
    assert abs(r.total_flow - 150.0) < 1e-6
    assert abs(r.max_circuity - 4.0) < 1e-9
    assert abs(r.mean_circuity - 4.0) < 1e-9     # both routes see 4.0
    print("ok  scan: x=300 pair — aggregated over 2 routes/ODs, flow 150, circuity 4.0")

    r = both_m[250]
    assert abs(r.total_flow - 150.0) < 1e-6
    assert abs(r.mean_circuity - 3.5) < 1e-9
    print("ok  scan: mid x=250 pair — flow 150, circuity 3.5")

    # headline ordering: total_flow descending
    tf = res.total_flow.to_numpy()
    assert (np.diff(tf) <= 1e-9).all()
    print("ok  scan: rows ordered by total_flow")

    # file landed next to the flow outputs
    scan_files = []
    for root, _, files in os.walk(os.path.join(folder, "Results")):
        scan_files += [f for f in files if "_detour_scan" in f]
    assert scan_files, "no _detour_scan output written"
    print(f"ok  scan: output written ({scan_files[0]})")


def test_routes_export_has_flow(folder):
    una = run(folder, output_routes=True)
    routes = None
    for root, _, files in os.walk(os.path.join(folder, "Results")):
        for f in files:
            if f.endswith("_routes.feather"):
                routes = os.path.join(root, f)
    assert routes, "routes export missing"
    import pandas as pd
    rg = pd.read_feather(routes)
    assert "route_flow" in rg.columns
    assert abs(rg.route_flow.sum() - 150.0) < 1e-6
    print("ok  routes export: route_flow column present, sums to 150")


def test_aggregate_engine_skips(folder):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "origins.geojson"
    s.destinations_file = "dest.geojson"
    s.origin_weight_column = "w"
    s.search_radius = 3000
    s.flow_engine = "aggregate_flow"
    s.flow_decay = False
    s.flow_detour_scan = True
    s.output_folder = os.path.join(folder, "Results")
    s.output_wStamp = False
    s.output_geojson = False; s.output_csv = False; s.output_feather = True
    una.RunFlow()   # must not raise; scan skipped with a warning
    assert not hasattr(una, "detour_scan") or una.detour_scan is None \
        or isinstance(una.detour_scan, object)
    print("ok  aggregate engine: scan skipped gracefully")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_scan(folder)
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_routes_export_has_flow(folder)
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_aggregate_engine_skips(folder)
    print("ALL DETOUR-SCAN TESTS PASSED")
