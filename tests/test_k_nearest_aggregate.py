"""flow_k_nearest_destinations in the AggregateFlow engine.

Toy: straight street 0..500 (5 edges), one origin O at x=50 (w=12),
three destinations A (x=150), B (x=250), C (x=450), decay off, equal
destination weights.

Equivalence principle under test: capping to the k nearest must give
EXACTLY the same result as running uncapped against a destination
layer that contains only those k destinations.

  no cap        -> C is served (flow on the last edge).
  k_nearest = 2 -> identical to uncapped run on an A+B-only layer;
                   edges past B carry zero.
  k = 2 with 'closest' decay -> same equivalence; origin total
                   unchanged (nearest always survives the cap).
  parity        -> k_alternatives honors the same cap.
  alias         -> deprecated flow_max_destinations_per_origin works.

Run:  python tests/test_k_nearest_aggregate.py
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


def build_toy(folder):
    edges = [LineString([(x, 0), (x + 100, 0)]) for x in range(0, 500, 100)]
    gpd.GeoDataFrame({"eid": range(5)}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["O"], "w": [12.0]},
                     geometry=[Point(50, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "o.geojson"), driver="GeoJSON")
    dests = gpd.GeoDataFrame(
        {"name": ["A", "B", "C"], "w": [1.0, 1.0, 1.0]},
        geometry=[Point(150, 5), Point(250, 5), Point(450, 5)], crs=CRS)
    dests.to_file(os.path.join(folder, "d.geojson"), driver="GeoJSON")
    dests.iloc[:2].to_file(os.path.join(folder, "d_ab.geojson"),
                           driver="GeoJSON")


def run_ef(folder, **over):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "o.geojson"
    s.destinations_file = "d.geojson"
    s.origin_weight_column = "w"
    s.destination_weight_column = "w"
    s.search_radius = 1000
    s.flow_decay = False
    s.flow_origin_weights = True
    s.flow_destination_weights = True
    s.flow_engine = "aggregate_flow"
    s.output_geojson = False; s.output_csv = False; s.output_feather = False
    for k, v in over.items():
        setattr(s, k, v)
    una.RunFlow()
    return np.asarray(una.flow.edge_flow, float)


def test_no_cap(folder):
    ef = run_ef(folder)
    assert ef[4] > 1e-9, ef          # C is served
    print(f"ok  no cap: C served (edge 4 flow = {ef[4]:.3f})")


def test_cap_two_equivalence(folder):
    ef_cap = run_ef(folder, flow_k_nearest_destinations=2)
    ef_ab  = run_ef(folder, destinations_file="d_ab.geojson")
    assert np.allclose(ef_cap, ef_ab, atol=1e-9), (ef_cap, ef_ab)
    assert abs(ef_cap[3]) < 1e-9 and abs(ef_cap[4]) < 1e-9, ef_cap
    print("ok  k=2 == uncapped A+B-only layer; edges past B carry zero")


def test_cap_closest_decay(folder):
    kw = dict(flow_decay=True, flow_decay_method="closest",
              flow_decay_curve="exponential", gravity_beta=0.001)
    ef_cap = run_ef(folder, flow_k_nearest_destinations=2, **kw)
    ef_ab  = run_ef(folder, destinations_file="d_ab.geojson", **kw)
    ef_all = run_ef(folder, **kw)
    assert np.allclose(ef_cap, ef_ab, atol=1e-9), (ef_cap, ef_ab)
    # 'closest' total outflow is set by the nearest destination, which
    # always survives the cap -> total network flow redistributes but
    # the origin's output (first edge) is unchanged.
    assert abs(ef_cap[0] - ef_all[0]) < 1e-9, (ef_cap, ef_all)
    print("ok  k=2 + closest decay: equivalence holds, origin total unchanged")


def test_parity_k_alternatives(folder):
    ef_cap = run_ef(folder, flow_engine="k_alternatives",
                    flow_k_nearest_destinations=2)
    ef_ab  = run_ef(folder, flow_engine="k_alternatives",
                    destinations_file="d_ab.geojson")
    assert np.allclose(ef_cap, ef_ab, atol=1e-9), (ef_cap, ef_ab)
    assert abs(ef_cap[4]) < 1e-9, ef_cap
    print("ok  parity: k_alternatives honors the same cap identically")


def test_turn_aware_driver(folder):
    # the turn-aware pipeline is a separate driver with its own
    # _compute_trip_volumes call site — same equivalence must hold.
    kw = dict(turns=True)
    ef_cap = run_ef(folder, flow_k_nearest_destinations=2, **kw)
    ef_ab  = run_ef(folder, destinations_file="d_ab.geojson", **kw)
    assert np.allclose(ef_cap, ef_ab, atol=1e-9), (ef_cap, ef_ab)
    assert abs(ef_cap[4]) < 1e-9, ef_cap
    print("ok  turn-aware driver honors the cap (equivalence holds)")


def test_deprecated_alias(folder):
    ef = run_ef(folder, flow_max_destinations_per_origin=2)
    assert abs(ef[4]) < 1e-9, ef
    print("ok  deprecated alias flow_max_destinations_per_origin honored")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_no_cap(folder)
        test_cap_two_equivalence(folder)
        test_cap_closest_decay(folder)
        test_parity_k_alternatives(folder)
        test_turn_aware_driver(folder)
        test_deprecated_alias(folder)
    print("ALL AGGREGATE K-NEAREST TESTS PASSED")
