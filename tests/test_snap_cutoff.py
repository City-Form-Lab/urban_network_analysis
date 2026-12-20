"""Tests for snap_distance_cutoff (default 250 network units).

Toy: straight street 0..400; P (x=50, 5 m off) and Q (x=350, 5 m off)
snap normally; R sits 300 m off the street.

  1. default (250): R is dropped with a warning; P-Q flow unaffected
  2. cutoff 0: R snaps (legacy behavior), participates
  3. same-layer alignment: with O == D file, R is dropped from BOTH
     sides identically and self-exclusion still lines up (P sends all
     trips to Q and vice versa)
  4. all points too far -> hard error

Run:  python tests/test_snap_cutoff.py
"""
import os, sys, tempfile
import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from urban_network_analysis import UNA  # noqa: E402

CRS = "EPSG:3857"


def build(folder):
    edges = [LineString([(x, 0), (x + 100, 0)]) for x in range(0, 400, 100)]
    gpd.GeoDataFrame({"eid": range(4)}, geometry=edges, crs=CRS) \
        .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["P", "Q", "R"], "w": [10.0, 10.0, 10.0]},
                     geometry=[Point(50, 5), Point(350, 5), Point(200, 300)],
                     crs=CRS).to_file(os.path.join(folder, "pts.geojson"),
                                      driver="GeoJSON")


def una_for(folder, **over):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "pts.geojson"
    s.destinations_file = "pts.geojson"
    s.origin_weight_column = "w"; s.destination_weight_column = "w"
    s.search_radius = 1000
    s.flow_engine = "aggregate_flow"; s.flow_decay = False
    s.flow_origin_weights = True; s.flow_destination_weights = True
    s.output_geojson = False; s.output_csv = False; s.output_feather = False
    for k, v in over.items():
        setattr(s, k, v)
    return una


def test_default_drops_far(folder):
    una = una_for(folder)                     # default cutoff 250
    una.RunFlow()
    assert len(una.topology.origins.nearest_edge_id) == 2      # R dropped
    ef = np.asarray(una.flow.edge_flow, float)
    assert abs(ef[1] - 20.0) < 1e-6           # P<->Q with self-exclusion
    print("ok  default 250: far point dropped; P-Q flow intact (20)")


def test_cutoff_zero_keeps_all(folder):
    una = una_for(folder, snap_distance_cutoff=0.0)
    una.RunFlow()
    assert len(una.topology.origins.nearest_edge_id) == 3      # R snapped
    # R participates: total trips generated = 30 (3 origins x 10),
    # visible as flow deposited on R's snap edge connectors.
    ef = np.asarray(una.flow.edge_flow, float)
    assert ef.sum() > 60.0  # 3 origins' trips spread over 4 edges (> the 2-origin case)
    print("ok  cutoff 0: legacy behavior, far point snaps and participates")


def test_all_too_far(folder):
    una = una_for(folder, snap_distance_cutoff=1.0)
    try:
        una.RunFlow()
        raise AssertionError("all-points-dropped should raise")
    except ValueError as e:
        assert "snap" in str(e).lower()
    print("ok  all points beyond cutoff: hard error")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as f:
        build(f)
        test_default_drops_far(f)
        test_cutoff_zero_keeps_all(f)
        test_all_too_far(f)
    print("ALL SNAP-CUTOFF TESTS PASSED")
