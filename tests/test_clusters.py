"""Hand-verifiable tests for the Clusters tool (Phase 1).

Toy world (EPSG:3857 meters) — one straight street, 100 m segments
from x=0 to x=1000 (edge ids 0..9), points just off the line:

    A x=10  w=5  (edge 0)      A-B same-edge distance 50
    B x=60  w=5  (edge 0)
    C x=150 w=5  (edge 1)      B-C 90  -> outside radius 60
    D x=460 w=10 (edge 4)      D-E 60, E-F 55, D-F 115
    E x=520 w=1  (edge 5)
    F x=575 w=1  (edge 5)
    G x=910 w=100 (edge 9)     isolated

With cluster_radius = 60 the adjacency components are:
    {A,B} n=2 w=10 | {C} | {D,E,F} n=3 w=12 | {G} n=1 w=100

  test 1  min_points=2, min_weight=0:
          clusters {D,E,F} (id 1, heavier) and {A,B} (id 2);
          C and G get cluster_id -1.
          Extents: {A,B} -> edge 0 only (length 100);
                   {D,E,F} -> edges {4,5} (length 200; the D-E
                   connection meets at node x=500, adding no edges
                   beyond the snap edges).
  test 2  min_points=3: only {D,E,F} survives.
  test 3  min_points=1, min_weight=11 (AND semantics):
          {G} qualifies (n=1>=1, w=100>=11) -> id 1;
          {D,E,F} qualifies (w=12>=11)      -> id 2;
          {A,B} fails (w=10<11)             -> -1.

Run:  python tests/test_clusters.py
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
PTS = dict(A=(10, 5.0), B=(60, 5.0), C=(150, 5.0), D=(460, 10.0),
           E=(520, 1.0), F=(575, 1.0), G=(910, 100.0))


def build_toy(folder):
    edges = [LineString([(x, 0), (x + 100, 0)]) for x in range(0, 1000, 100)]
    gpd.GeoDataFrame({"eid": range(10)}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    names = list(PTS)
    gpd.GeoDataFrame(
        {"name": names, "w": [PTS[n][1] for n in names]},
        geometry=[Point(PTS[n][0], 5) for n in names], crs=CRS) \
       .to_file(os.path.join(folder, "pts.geojson"), driver="GeoJSON")


def run(folder, **over):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "pts.geojson"
    s.origin_weight_column = "w"
    s.cluster_radius = 60.0
    s.output_folder = os.path.join(folder, "Results")
    s.output_wStamp = False
    s.output_geojson = False
    s.output_csv = False
    s.output_feather = True
    for k, v in over.items():
        setattr(s, k, v)
    una.RunClusters()
    pts = una.clusters.points_result.copy()
    pts["name"] = [chr(65 + i) for i in range(len(pts))]  # file order A..G
    return una, pts.set_index("name"), una.clusters.clusters_result


def test_basic(folder):
    una, pts, cl = run(folder, cluster_min_points=2)
    assert pts.loc["D", "cluster_id"] == 1 and pts.loc["E", "cluster_id"] == 1 \
        and pts.loc["F", "cluster_id"] == 1
    assert pts.loc["A", "cluster_id"] == 2 and pts.loc["B", "cluster_id"] == 2
    assert pts.loc["C", "cluster_id"] == -1 and pts.loc["G", "cluster_id"] == -1
    assert pts.loc["D", "cluster_size"] == 3
    assert abs(pts.loc["D", "cluster_weight"] - 12.0) < 1e-9
    assert abs(pts.loc["A", "cluster_weight"] - 10.0) < 1e-9
    print("ok  basic: ids {DEF}=1 (w12), {AB}=2 (w10); C,G = -1")

    cl = cl.set_index("cluster_id")
    assert cl.loc[1, "n_points"] == 3 and abs(cl.loc[1, "weight_sum"] - 12) < 1e-9
    assert cl.loc[1, "n_edges"] == 2 and abs(cl.loc[1, "extent_length"] - 200) < 1e-6
    assert cl.loc[2, "n_edges"] == 1 and abs(cl.loc[2, "extent_length"] - 100) < 1e-6
    # extents cover the right x-ranges
    b1 = cl.loc[1].geometry.bounds; b2 = cl.loc[2].geometry.bounds
    assert (round(b1[0]), round(b1[2])) == (400, 600)
    assert (round(b2[0]), round(b2[2])) == (0, 100)
    print("ok  extents: {DEF} edges 4-5 (x 400-600, len 200); {AB} edge 0 (len 100)")


def test_min_points(folder):
    _, pts, cl = run(folder, cluster_min_points=3)
    assert pts.loc["D", "cluster_id"] == 1
    assert pts.loc["A", "cluster_id"] == -1 and pts.loc["B", "cluster_id"] == -1
    assert len(cl) == 1
    print("ok  min_points=3: only {DEF} survives")


def test_and_semantics(folder):
    _, pts, cl = run(folder, cluster_min_points=1, cluster_min_weight=11.0)
    assert pts.loc["G", "cluster_id"] == 1          # w=100, heaviest
    assert pts.loc["D", "cluster_id"] == 2          # w=12
    assert pts.loc["A", "cluster_id"] == -1         # w=10 < 11 fails
    cl = cl.set_index("cluster_id")
    assert cl.loc[1, "n_points"] == 1 and cl.loc[1, "n_edges"] == 1
    print("ok  AND semantics: {G} id1, {DEF} id2, {AB} dropped on weight")


def test_validation():
    una = UNA(verbosity=0)
    una.settings.cluster_radius = 0
    try:
        una.settings.Validation()
        raise AssertionError("radius 0 should fail")
    except ValueError:
        pass
    una = UNA(verbosity=0)
    una.settings.cluster_min_points = 0
    try:
        una.settings.Validation()
        raise AssertionError("min_points 0 should fail")
    except ValueError:
        pass
    print("ok  validation: radius<=0 and min_points<1 rejected")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_basic(folder)
        test_min_points(folder)
        test_and_semantics(folder)
    test_validation()
    print("ALL CLUSTERS TESTS PASSED")
