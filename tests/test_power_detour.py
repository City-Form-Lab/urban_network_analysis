"""Hand-verifiable tests for the power-law detour mode and the "auto"
logistic path-penalty midpoint (v2.8 feature branch).

Toy world (EPSG:3857 meters) — a diamond with exactly two routes:

    O(10,5) .. edge0 .. A(100,0) ── edge1 (200 m) ── B(300,0) .. edge4 .. D(390,5)
                           └─ edge2 ─ V(200,30) ─ edge3 ─┘

    direct A→B   : 200.0 m
    detour A→V→B : 2 * sqrt(100^2 + 30^2) = 208.80622 m   (excess 8.80622)
    shortest O→D : 90 + 200 + 90 = 380.0 m

Hand-computed expectations:

  budgets at d = 380:
      ratio 1.01            → 383.8   (detour route NOT admissible)
      power (3.5, 0.55)     → 380 + 3.5 * 380^0.55 = 471.824  (admissible)

  aggregate_flow weighting (via-arc superposition model: trip volume
  is spread over ALL admissible via-arcs by decay(excess), and each
  share is carried along its origin/destination legs — so route-level
  splits are a superposition, not a two-path logit):
      * "auto" (kappa=0.5) must equal a global midpoint of
        0.5 * (471.824 - 380) = 45.912 EXACTLY (plumbing identity);
      * smaller midpoint => sharper concentration on the direct route
        (monotonicity);
      * regression values (engine-derived, v2.8 branch):
        midpoint 45.912 -> direct 60.337;  midpoint 8.0 -> direct 79.358.

  k_alternatives: admission semantics only (its penalty-method
  enumerator duplicates tied paths on degenerate toys, so exact split
  values are not asserted — see branch notes).

Run:  python tests/test_power_detour.py
"""

import os
import sys
import tempfile

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from urban_network_analysis import UNA  # noqa: E402
from urban_network_analysis.Engines import AggregateFlow as AF  # noqa: E402
from urban_network_analysis.Engines import Flow as FL  # noqa: E402

CRS = "EPSG:3857"
V = (200.0, 30.0)


def build_toy(folder: str) -> None:
    edges = [
        LineString([(0, 0), (100, 0)]),        # 0: O-side approach
        LineString([(100, 0), (300, 0)]),      # 1: A-B direct (200 m)
        LineString([(100, 0), V]),             # 2: A-V (104.40307 m)
        LineString([V, (300, 0)]),             # 3: V-B (104.40307 m)
        LineString([(300, 0), (400, 0)]),      # 4: D-side approach
    ]
    gpd.GeoDataFrame({"eid": range(len(edges))}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["O"], "weight": [100.0]},
                     geometry=[Point(10, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "origin.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["D"], "weight": [1.0]},
                     geometry=[Point(390, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "dest.geojson"), driver="GeoJSON")


def fresh_una(folder: str) -> UNA:
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder       = folder
    s.network_file      = "net.geojson"
    s.origins_file      = "origin.geojson"
    s.destinations_file = "dest.geojson"
    s.origin_weight_column = "weight"
    s.search_radius     = 1000
    s.flow_decay        = False
    s.flow_origin_weights = True
    s.flow_destination_weights = False
    s.use_nearest_destination = False
    s.output_geojson = False
    s.output_csv     = False
    s.output_feather = False
    s.output_folder  = os.path.join(folder, "Results")
    return una


def run_engine(folder, engine, mode, midpoint, kappa=0.5, ratio=1.01):
    una = fresh_una(folder)
    s = una.settings
    s.flow_engine = engine
    s.flow_detour_mode = mode
    s.flow_detour_ratio = ratio
    s.flow_detour_power_gamma = 3.5
    s.flow_detour_power_alpha = 0.55
    s.flow_path_detour_penalty = "logistic"
    s.flow_route_enumeration_logistic_midpoint = midpoint
    s.flow_route_penalty_midpoint_fraction = kappa
    una.RunFlow()
    ef = np.asarray(una.flow.edge_flow, dtype=float)
    return {i: float(ef[i]) for i in range(len(ef))}


def approx(a, b, tol=0.15):
    assert abs(a - b) <= tol, f"expected {b}, got {a}"


def test_cutoff_math():
    for mod in (AF, FL):
        f = mod._cutoff_for_shortest
        # power: budget = d + gamma * d^alpha  (AF adds a ~1e-6 float margin)
        assert abs(f(380.0, "power", 1.01, 100.0, 3.5, 0.55) - 471.824) < 0.01
        assert abs(f(50.0,  "power", 1.01, 100.0, 3.5, 0.55) - 80.094) < 0.01
        assert abs(f(0.0,   "power", 1.01, 100.0, 3.5, 0.55) - 0.0)    < 0.01
        # legacy modes unchanged
        assert abs(f(380.0, "ratio",  1.05, 100.0) - 399.0) < 0.01
        assert abs(f(380.0, "buffer", 1.05, 100.0) - 480.0) < 0.01
        assert abs(f(380.0, "min",    1.05, 100.0) - 399.0) < 0.01
    print("ok  cutoff math (both engines)")


def test_validation():
    una = UNA(verbosity=0)
    una.settings.flow_detour_power_alpha = 1.5
    try:
        una.settings.Validation()
        raise AssertionError("alpha=1.5 should fail validation")
    except ValueError:
        pass
    una = UNA(verbosity=0)
    una.settings.flow_route_enumeration_logistic_midpoint = "bogus"
    try:
        una.settings.Validation()
        raise AssertionError("midpoint='bogus' should fail validation")
    except ValueError:
        pass
    una = UNA(verbosity=0)
    una.settings.flow_route_enumeration_logistic_midpoint = "auto"
    una.settings.Validation()  # must pass
    print("ok  settings validation")


def test_ratio_excludes_detour(folder):
    for engine in ("aggregate_flow", "k_alternatives"):
        ef = run_engine(folder, engine, "ratio", 150.0, ratio=1.01)
        approx(ef[1], 100.0)       # all flow on direct edge
        approx(ef[2], 0.0)
        approx(ef[3], 0.0)
        approx(ef[0], 100.0)
        approx(ef[4], 100.0)
        print(f"ok  ratio 1.01 excludes detour ({engine})")


def test_power_auto_split_aggregate(folder):
    ef_auto   = run_engine(folder, "aggregate_flow", "power", "auto", kappa=0.5)
    ef_manual = run_engine(folder, "aggregate_flow", "power", 45.912)
    # Plumbing identity: auto midpoint == kappa * (budget - shortest).
    for e in range(5):
        approx(ef_auto[e], ef_manual[e], tol=0.01)
    # Conservation + regression values.
    approx(ef_auto[0], 100.0)
    approx(ef_auto[4], 100.0)
    approx(ef_auto[1] + ef_auto[2], 100.0, tol=0.01)
    approx(ef_auto[1], 60.337)
    approx(ef_auto[2], 39.663)
    approx(ef_auto[3], 39.663)
    print("ok  power + auto midpoint: identity with 45.912, split 60.34/39.66")


def test_power_global_midpoint_aggregate(folder):
    ef = run_engine(folder, "aggregate_flow", "power", 8.0)
    # Monotonicity: smaller midpoint concentrates flow on the direct route.
    approx(ef[1], 79.358)
    approx(ef[2], 20.642)
    approx(ef[3], 20.642)
    assert ef[1] > 60.4, "midpoint 8 must concentrate more than 45.912"
    print("ok  power + global midpoint 8: sharper split 79.36/20.64")


def test_power_admits_detour_kalt(folder):
    # k_alternatives: assert ADMISSION under the power budget (nonzero
    # flow on the detour edges), not exact split values — the penalty
    # enumerator's tie handling makes toy splits unstable.
    ef = run_engine(folder, "k_alternatives", "power", "auto", kappa=0.5)
    approx(ef[0], 100.0)
    approx(ef[4], 100.0)
    assert ef[2] > 1.0 and ef[3] > 1.0, \
        f"power budget should admit the detour in k_alt, got {ef}"
    approx(ef[1] + ef[2], 100.0, tol=0.5)
    print("ok  power budget admits detour (k_alternatives), "
          f"split {ef[1]:.1f}/{ef[2]:.1f}")


if __name__ == "__main__":
    test_cutoff_math()
    test_validation()
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_ratio_excludes_detour(folder)
        test_power_auto_split_aggregate(folder)
        test_power_global_midpoint_aggregate(folder)
        test_power_admits_detour_kalt(folder)
    print("ALL POWER-DETOUR TESTS PASSED")
