"""Hand-verifiable tests for access elasticity in trip generation
(flow_decay_method = "gravity_power").

    trips(o) = weight(o) x (G(o) / G_ref) ** elasticity

Toy world (EPSG:3857 meters) — one straight street, two origins, one
destination:

    x=0 ──── edge0 ──── 400 ───────── edge1 ───────── 1000 ── edge2 ── 1100
        A(50,5)                 B(550,5)                       D(1050,5)
        weight 100              weight 300                     weight 1

    network distance A→D = 1000 m, B→D = 500 m
    gravity_beta = 0.002 (exponential):
        G(A) = exp(-2) = 0.1353353
        G(B) = exp(-1) = 0.3678794

Hand-computed expectations (elasticity 0.5):

  "auto" reference = origin-weighted mean gravity
      = (100 * 0.1353353 + 300 * 0.3678794) / 400 = 0.3097434
      trips(A) = 100 * (0.1353353 / 0.3097434) ** 0.5 =  66.100
      trips(B) = 300 * (0.3678794 / 0.3097434) ** 0.5 = 326.944
      edge0 carries A only            →  66.100
      edge1 / edge2 carry A + B       → 393.044

  numeric reference = G(B) = 0.3678794
      trips(B) = 300 exactly;  trips(A) = 100 * exp(-1) ** 0.5 = 60.653

  "auto" + flow_access_ratio_min = 0.8
      A's ratio 0.4369 is raised to 0.8 → trips(A) = 100 * 0.8 ** 0.5 = 89.443
      B's ratio 1.1877 is untouched     → trips(B) = 326.944

  elasticity 0 → every origin that reaches a destination sends its full
      weight: edge0 = 100, edge1 = 400.

Run:  python tests/test_access_elasticity.py
"""

import math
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
ENGINES = ("aggregate_flow", "k_alternatives")

G_A = math.exp(-2.0)
G_B = math.exp(-1.0)
REF_AUTO = (100.0 * G_A + 300.0 * G_B) / 400.0        # 0.3097434


def build_toy(folder: str) -> None:
    edges = [
        LineString([(0, 0), (400, 0)]),        # 0: A's stretch
        LineString([(400, 0), (1000, 0)]),     # 1: shared stretch
        LineString([(1000, 0), (1100, 0)]),    # 2: D-side approach
    ]
    gpd.GeoDataFrame({"eid": range(len(edges))}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["A", "B"], "weight": [100.0, 300.0]},
                     geometry=[Point(50, 5), Point(550, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "origins.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["D"], "weight": [1.0]},
                     geometry=[Point(1050, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "dest.geojson"), driver="GeoJSON")


def fresh_una(folder: str, engine: str) -> UNA:
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder       = folder
    s.network_file      = "net.geojson"
    s.origins_file      = "origins.geojson"
    s.destinations_file = "dest.geojson"
    s.origin_weight_column = "weight"
    s.search_radius     = 2000
    s.gravity_beta      = 0.002
    s.flow_engine       = engine
    s.flow_decay        = True
    s.flow_decay_curve  = "exponential"
    s.flow_decay_method = "gravity_power"
    s.flow_origin_weights = True
    s.flow_destination_weights = False
    s.use_nearest_destination = False
    s.output_geojson = False
    s.output_csv     = False
    s.output_feather = False
    s.output_wStamp  = False
    s.output_folder  = os.path.join(folder, "Results")
    return una


def run(folder, engine, elasticity, reference="auto", lo=None, hi=None):
    una = fresh_una(folder, engine)
    s = una.settings
    s.flow_access_elasticity = elasticity
    s.flow_gravity_reference = reference
    s.flow_access_ratio_min  = lo
    s.flow_access_ratio_max  = hi
    una.RunFlow()
    return una, np.asarray(una.flow.edge_flow, dtype=float)


def approx(a, b, tol=0.01):
    assert abs(a - b) <= tol, f"expected {b}, got {a}"


def test_validation():
    def fails(**kw):
        una = UNA(verbosity=0)
        for k, v in kw.items():
            setattr(una.settings, k, v)
        try:
            una.settings.Validation()
        except ValueError:
            return True
        return False

    assert fails(flow_decay_method="gravity_power"), \
        "gravity_power without flow_access_elasticity should fail"
    assert fails(flow_decay_method="gravity_cap", flow_access_elasticity=0.5), \
        "flow_access_elasticity with another decay method should fail"
    assert fails(flow_decay_method="gravity_power", flow_access_elasticity=0.5,
                 flow_gravity_reference="bogus"), \
        "flow_gravity_reference='bogus' should fail"
    assert fails(flow_decay_method="gravity_power", flow_access_elasticity=0.5,
                 flow_access_ratio_min=2.0, flow_access_ratio_max=1.0), \
        "ratio_min > ratio_max should fail"
    assert not fails(flow_decay_method="gravity_power", flow_access_elasticity=0.5)
    print("ok  settings validation")


def test_auto_reference(folder):
    for engine in ENGINES:
        una, ef = run(folder, engine, 0.5)
        approx(ef[0], 66.100)
        approx(ef[1], 393.044)
        approx(ef[2], 393.044)
        # The resolved reference is reported and written back (provenance).
        approx(una.resolved_gravity_reference, REF_AUTO, tol=1e-6)
        approx(float(una.settings.flow_gravity_reference), REF_AUTO, tol=1e-6)
        g = np.asarray(una.flow.origin_gravity, dtype=float)
        approx(g[0], G_A, tol=1e-6)
        approx(g[1], G_B, tol=1e-6)
        print(f"ok  auto reference 0.30974: 66.10 / 393.04 ({engine})")


def test_numeric_reference(folder):
    for engine in ENGINES:
        _, ef = run(folder, engine, 0.5, reference=G_B)
        approx(ef[0], 60.653)                 # A: 100 * exp(-1) ** 0.5
        approx(ef[1], 360.653)                # + B at exactly its weight
        print(f"ok  numeric reference G(B): 60.65 / 360.65 ({engine})")


def test_zero_elasticity(folder):
    for engine in ENGINES:
        _, ef = run(folder, engine, 0.0)
        approx(ef[0], 100.0)
        approx(ef[1], 400.0)
        print(f"ok  elasticity 0 sends full weights: 100 / 400 ({engine})")


def test_ratio_limit(folder):
    # "auto" + a limit runs the distance-only collecting pass first.
    for engine in ENGINES:
        una, ef = run(folder, engine, 0.5, lo=0.8)
        approx(ef[0], 89.443)                 # A's ratio raised to 0.8
        approx(ef[1], 89.443 + 326.944)
        approx(una.resolved_gravity_reference, REF_AUTO, tol=1e-6)
        print(f"ok  auto + ratio_min 0.8: 89.44 / 416.39 ({engine})")


def test_route_flow_scaled(folder):
    # k_alternatives routes export: route_flow must carry the same
    # reference as the edge flows (total trips 66.100 + 326.944).
    una = fresh_una(folder, "k_alternatives")
    s = una.settings
    s.flow_access_elasticity = 0.5
    s.flow_output_routes = True
    s.output_feather = True
    una.RunFlow()
    out = una.flow.last_output_folder
    routes = [f for f in os.listdir(out) if f.endswith("_routes.feather")]
    assert routes, "routes export missing"
    rg = pd.read_feather(os.path.join(out, routes[0]))
    approx(rg.route_flow.sum(), 393.044)
    print("ok  routes export: route_flow sums to 393.04")


if __name__ == "__main__":
    test_validation()
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_auto_reference(folder)
        test_numeric_reference(folder)
        test_zero_elasticity(folder)
        test_ratio_limit(folder)
        test_route_flow_scaled(folder)
    print("ALL ACCESS-ELASTICITY TESTS PASSED")
