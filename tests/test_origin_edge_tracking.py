"""Hand-verifiable tests for origin-edge tracking
(flow_track_origin_edges, aggregate_flow engine) and the network UID
column in flow output (network_uid_column).

Toy world (EPSG:3857 meters) — one straight street, two origins, one
destination:

    x=0 ──── edge0 ──── 400 ───────── edge1 ───────── 1000 ── edge2 ── 1100
        A(50,5)                 B(550,5)                       D(1050,5)
        weight 100              weight 300                     weight 1

With no decay every origin sends its full weight to D, so the per-origin
flow on each edge is known by inspection:

    origin  edge  flow
    A (0)   0     100        A walks edge0, edge1, edge2
    A (0)   1     100
    A (0)   2     100
    B (1)   1     300        B starts on edge1 and never touches edge0
    B (1)   2     300

Summed over origins this is the ordinary edge flow (100 / 400 / 400).

Run:  python tests/test_origin_edge_tracking.py
"""

import os
import sys
import tempfile

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from urban_network_analysis import UNA  # noqa: E402

CRS = "EPSG:3857"
FULL = [(0, 0, 100.0), (0, 1, 100.0), (0, 2, 100.0), (1, 1, 300.0), (1, 2, 300.0)]


def build_toy(folder: str) -> None:
    edges = [
        LineString([(0, 0), (400, 0)]),        # 0: A's stretch
        LineString([(400, 0), (1000, 0)]),     # 1: shared stretch
        LineString([(1000, 0), (1100, 0)]),    # 2: D-side approach
    ]
    gpd.GeoDataFrame({"guid": ["e-a", "e-b", "e-c"], "counted": [0, 1, 0]},
                     geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["A", "B"], "weight": [100.0, 300.0]},
                     geometry=[Point(50, 5), Point(550, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "origins.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["D"], "weight": [1.0]},
                     geometry=[Point(1050, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "dest.geojson"), driver="GeoJSON")


def fresh_una(folder: str) -> UNA:
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder       = folder
    s.network_file      = "net.geojson"
    s.origins_file      = "origins.geojson"
    s.destinations_file = "dest.geojson"
    s.origin_weight_column = "weight"
    s.search_radius     = 2000
    s.flow_engine       = "aggregate_flow"
    s.flow_decay        = False
    s.flow_origin_weights = True
    s.flow_destination_weights = False
    s.use_nearest_destination = False
    s.output_geojson = False
    s.output_csv     = False
    s.output_feather = False
    s.output_wStamp  = False
    s.output_folder  = os.path.join(folder, "Results")
    return una


def table(una):
    t = una.flow.origin_edge_flow
    return [(int(o), int(e), float(f))
            for o, e, f in zip(t["origin_idx"], t["edge_id"], t["flow"])]


def same(got, want, tol=1e-6):
    assert len(got) == len(want), f"expected {want}, got {got}"
    for (o1, e1, f1), (o2, e2, f2) in zip(got, want):
        assert (o1, e1) == (o2, e2) and abs(f1 - f2) <= tol, \
            f"expected {want}, got {got}"


def test_validation():
    una = UNA(verbosity=0)
    una.settings.flow_engine = "k_alternatives"
    una.settings.flow_track_origin_edges = "all"
    try:
        una.settings.Validation()
        raise AssertionError("tracking with k_alternatives should fail validation")
    except ValueError:
        pass
    print("ok  validation: tracking requires aggregate_flow")


def test_off_by_default(folder):
    una = fresh_una(folder)
    una.RunFlow()
    assert una.flow.origin_edge_flow is None
    print("ok  off by default: no origin-edge table")


def test_all_edges(folder):
    for turns in (False, True):
        una = fresh_una(folder)
        una.settings.turns = turns
        una.settings.flow_track_origin_edges = "all"
        una.RunFlow()
        same(table(una), FULL)
        # The table adds up to the ordinary edge flow.
        ef = np.asarray(una.flow.edge_flow, dtype=float)
        per_edge = una.flow.origin_edge_flow.groupby("edge_id")["flow"].sum()
        for e in range(3):
            assert abs(per_edge[e] - ef[e]) < 1e-6
        print(f"ok  'all': 5 rows, sums match edge flow (turns={turns})")


def test_column_selection(folder):
    una = fresh_una(folder)
    una.settings.flow_track_origin_edges = "counted"
    una.RunFlow()
    same(table(una), [r for r in FULL if r[1] == 1])
    print("ok  network column: only edge1 tracked")


def test_id_selection(folder):
    una = fresh_una(folder)
    una.settings.flow_track_origin_edges = [0, 2]
    una.RunFlow()
    same(table(una), [r for r in FULL if r[1] in (0, 2)])
    print("ok  edge-id list: edges 0 and 2 tracked")


def test_missing_column(folder):
    una = fresh_una(folder)
    una.settings.flow_track_origin_edges = "no_such_column"
    try:
        una.RunFlow()
        raise AssertionError("unknown tracking column should raise")
    except ValueError:
        pass
    print("ok  unknown column raises")


def test_export_with_uids(folder):
    una = fresh_una(folder)
    s = una.settings
    s.flow_track_origin_edges = "all"
    s.network_uid_column = "guid"
    s.origin_uid_column  = "name"
    s.output_csv = True
    una.RunFlow()
    out = una.flow.last_output_folder
    files = os.listdir(out)
    tracked = [f for f in files if f.endswith("_origin_edge_flow.csv")]
    assert tracked, f"origin-edge export missing, got {files}"
    t = pd.read_csv(os.path.join(out, tracked[0]))
    assert list(t.columns) == ["origin_idx", "origin_uid", "edge_id", "guid", "flow"], \
        f"unexpected columns {list(t.columns)}"
    assert list(t["origin_uid"]) == ["A", "A", "A", "B", "B"]
    assert list(t["guid"]) == ["e-a", "e-b", "e-c", "e-b", "e-c"]
    assert abs(t["flow"].sum() - 900.0) < 1e-6
    # network_uid_column is also carried into the main flow export.
    main = [f for f in files if f.endswith(".csv") and f not in tracked]
    assert main, f"flow export missing, got {files}"
    m = pd.read_csv(os.path.join(out, main[0]))
    assert list(m["guid"]) == ["e-a", "e-b", "e-c"]
    print("ok  export: origin_uid + network uid columns, flow sums to 900")


def test_with_access_elasticity(folder):
    # Tracked flows carry the same "auto" reference as the edge flows
    # (values from tests/test_access_elasticity.py).
    una = fresh_una(folder)
    s = una.settings
    s.flow_decay = True
    s.flow_decay_method = "gravity_power"
    s.gravity_beta = 0.002
    s.flow_access_elasticity = 0.5
    s.flow_track_origin_edges = "all"
    una.RunFlow()
    same(table(una), [(0, 0, 66.100), (0, 1, 66.100), (0, 2, 66.100),
                      (1, 1, 326.944), (1, 2, 326.944)], tol=0.01)
    print("ok  with access elasticity: 66.10 / 326.94 per origin")


if __name__ == "__main__":
    test_validation()
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_off_by_default(folder)
        test_all_edges(folder)
        test_column_selection(folder)
        test_id_selection(folder)
        test_missing_column(folder)
        test_export_with_uids(folder)
        test_with_access_elasticity(folder)
    print("ALL ORIGIN-EDGE-TRACKING TESTS PASSED")
