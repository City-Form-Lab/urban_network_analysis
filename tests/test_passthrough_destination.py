"""Pass-through destination attribution regression (v2.12.1).

Destination connector arcs used to be bidirectional, opening a
spurious parallel channel ACROSS a destination's snap edge via its
virtual node; both connector arcs carry the snap edge's id, so any
flow routed through the channel was attributed to that edge twice.
Trigger: any destination (even one receiving zero trips) snapped onto
another OD pair's route. Both engines were affected — AggregateFlow
split flow into the channel in its DAG sweep; k_alternatives
enumerated it as a distinct "alternative" route.

Toy: straight street 0..600 (6 edges), origin O at x=50 (w=10),
target A at x=550, and a mid-path destination M at x=250 (snap edge 2).

  M with w=0  -> all 10 trips go to A; EVERY edge must carry exactly 10
                 (edge 2 used to report 12.5 / 12.33).
  M with w=1  -> 5/5 Huff split; edges 0-2 carry 10, edges 3-5 carry 5.

Run:  python tests/test_passthrough_destination.py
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
    edges = [LineString([(x, 0), (x + 100, 0)]) for x in range(0, 600, 100)]
    gpd.GeoDataFrame({"eid": range(6)}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"w": [10.0]}, geometry=[Point(50, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "o.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"w": [1.0, 0.0]},
                     geometry=[Point(550, 5), Point(250, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "d_zero_mid.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"w": [1.0, 1.0]},
                     geometry=[Point(550, 5), Point(250, 5)], crs=CRS) \
       .to_file(os.path.join(folder, "d_both.geojson"), driver="GeoJSON")


def run_ef(folder, dest, engine, turns=False):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "o.geojson"
    s.origin_weight_column = "w"
    s.destinations_file = dest
    s.destination_weight_column = "w"
    s.search_radius = 2000
    s.flow_decay = False
    s.flow_detour_ratio = 1.15
    s.flow_engine = engine
    s.turns = turns
    s.output_geojson = False; s.output_csv = False; s.output_feather = False
    una.RunFlow()
    return np.asarray(una.flow.edge_flow, float)


def test_zero_trip_mid_destination(folder):
    for engine in ("aggregate_flow", "k_alternatives"):
        for turns in (False, True):
            ef = run_ef(folder, "d_zero_mid.geojson", engine, turns=turns)
            assert np.allclose(ef, 10.0, atol=1e-9), (engine, turns, ef)
            print(f"ok  zero-trip mid destination: all edges carry 10 "
                  f"({engine}, turns={turns})")


def test_split_mid_destination(folder):
    expect = np.array([10.0, 10.0, 10.0, 5.0, 5.0, 5.0])
    for engine in ("aggregate_flow", "k_alternatives"):
        ef = run_ef(folder, "d_both.geojson", engine)
        assert np.allclose(ef, expect, atol=1e-9), (engine, ef)
        print(f"ok  5/5 split with mid destination: no double attribution "
              f"({engine})")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_zero_trip_mid_destination(folder)
        test_split_mid_destination(folder)
    print("ALL PASS-THROUGH DESTINATION TESTS PASSED")
