"""Self-pair exclusion tests: when origins_file == destinations_file,
a point must never serve, attract, or count itself — in any flow or
accessibility analysis. Exclusion is unconditional (no setting).

Toy: straight street 0..400 (4 edges), P at x=50 w=10, Q at x=350
w=10, both layers = the same file, decay off.

  flow (either engine): if self-trips were included, each origin
  Huff-splits 50/50 with itself and only ~10 trips cross the middle
  edges; with exclusion, all 20 cross.
  use_nearest_destination: nearest must be the OTHER point (not self
  at d=0) -> 20 crossing.
  accessibility: reach at radius 1000 must be 10 (the other point's
  weight), not 20; KNN/gravity likewise exclude self.
  identity rule: two DIFFERENT files with identical content are NOT
  treated as the same layer (identity = same file path).

Run:  python tests/test_self_exclusion.py
"""

import os
import shutil
import sys
import tempfile

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from urban_network_analysis import UNA  # noqa: E402

CRS = "EPSG:3857"


def build_toy(folder):
    edges = [LineString([(x, 0), (x + 100, 0)]) for x in range(0, 400, 100)]
    gpd.GeoDataFrame({"eid": range(4)}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    pts = gpd.GeoDataFrame({"name": ["P", "Q"], "w": [10.0, 10.0]},
                           geometry=[Point(50, 5), Point(350, 5)], crs=CRS)
    pts.to_file(os.path.join(folder, "pts.geojson"), driver="GeoJSON")
    shutil.copy(os.path.join(folder, "pts.geojson"),
                os.path.join(folder, "pts_copy.geojson"))


def base(folder, **over):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "pts.geojson"
    s.destinations_file = "pts.geojson"
    s.origin_weight_column = "w"
    s.destination_weight_column = "w"
    s.search_radius = 1000
    s.flow_decay = False
    s.flow_origin_weights = True
    s.flow_destination_weights = True
    s.use_nearest_destination = False
    s.output_geojson = False; s.output_csv = False; s.output_feather = False
    for k, v in over.items():
        setattr(s, k, v)
    return una


def test_flow_engines(folder):
    for engine in ("aggregate_flow", "k_alternatives"):
        una = base(folder, flow_engine=engine)
        una.RunFlow()
        ef = np.asarray(una.flow.edge_flow, float)
        # all 20 trips must cross the middle edges
        assert abs(ef[1] - 20.0) < 1e-6, (engine, ef)
        assert abs(ef[2] - 20.0) < 1e-6, (engine, ef)
        print(f"ok  flow self-exclusion ({engine}): middle edges carry 20")


def test_nearest_destination(folder):
    una = base(folder, flow_engine="aggregate_flow",
               use_nearest_destination=True, flow_destination_weights=False)
    una.RunFlow()
    ef = np.asarray(una.flow.edge_flow, float)
    assert abs(ef[1] - 20.0) < 1e-6, ef   # nearest = the OTHER point
    print("ok  use_nearest_destination: nearest is the other point, not self")


def test_accessibility(folder):
    una = base(folder)
    una.RunAccessibility()
    acc = una.accessibility
    reach = np.asarray(acc.reach, float)
    grav = np.asarray(acc.gravity_exponential, float)
    assert abs(reach[0] - 10.0) < 1e-6, reach   # other point only, not 20
    assert abs(reach[1] - 10.0) < 1e-6, reach
    # gravity: only the other point at d=300, beta default 0.001 ->
    # 10 * exp(-0.3) = 7.408
    assert abs(grav[0] - 10.0 * np.exp(-0.3)) < 1e-3, grav
    print("ok  accessibility: reach=10 (not 20), gravity excludes self")


def test_identity_is_file_path(folder):
    # identical CONTENT in a different FILE: not the same layer ->
    # self-pairs legitimately included (two distinct datasets may
    # contain coincident points).
    una = base(folder, flow_engine="aggregate_flow",
               destinations_file="pts_copy.geojson")
    una.RunFlow()
    ef = np.asarray(una.flow.edge_flow, float)
    assert abs(ef[1] - 10.0) < 1e-6, ef   # 50/50 Huff with coincident twin
    print("ok  identity rule: different file (same content) is a different layer")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_flow_engines(folder)
        test_nearest_destination(folder)
        test_accessibility(folder)
        test_identity_is_file_path(folder)
    print("ALL SELF-EXCLUSION TESTS PASSED")
