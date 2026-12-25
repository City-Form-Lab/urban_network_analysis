"""Same-layer self-exclusion under assigned routing, OD batching, and
snap_distance_cutoff.

When origins and destinations are the same file, a point must never
serve itself. Assigned batching remaps origin/destination rows, so
exclusion has to follow the global layer id rather than the batch slot.
A far snap drop must also keep assigned ids aligned with the survivors.

Run:  python tests/test_assigned_self_exclusion.py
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


def _network(folder):
    edges = [LineString([(x, 0), (x + 100, 0)]) for x in range(0, 400, 100)]
    gpd.GeoDataFrame({"eid": range(4)}, geometry=edges, crs=CRS).to_file(
        os.path.join(folder, "net.geojson"), driver="GeoJSON",
    )


def _base(folder, **over):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "pts.geojson"
    s.destinations_file = "pts.geojson"
    s.origin_weight_column = "w"
    s.destination_weight_column = "w"
    s.origin_destination_id_column = "pair_id"
    s.destination_id_column = "pair_id"
    s.search_radius = 1000
    s.flow_engine = "aggregate_flow"
    s.flow_decay = False
    s.flow_origin_weights = True
    s.flow_destination_weights = True
    s.output_geojson = False
    s.output_csv = False
    s.output_feather = False
    s.output_shp = False
    for k, v in over.items():
        setattr(s, k, v)
    return una


def test_batched_assigned_self_exclusion():
    """One-origin batches must still send every trip to the other point.

    Both points share a pair id, so assigned routing still allows the
    self destination. Batch size 1 makes origin 1's batch slot 0; using
    that slot as the self row would exclude the wrong destination.
    """
    with tempfile.TemporaryDirectory() as folder:
        _network(folder)
        gpd.GeoDataFrame(
            {"pair_id": ["pq", "pq"], "w": [10.0, 10.0]},
            geometry=[Point(50, 5), Point(350, 5)],
            crs=CRS,
        ).to_file(os.path.join(folder, "pts.geojson"), driver="GeoJSON")

        for turns in (False, True):
            one = _base(folder, flow_od_batch_size=0, turns=turns)
            one.RunFlow()
            batched = _base(folder, flow_od_batch_size=1, turns=turns)
            batched.RunFlow()
            tag = "turns" if turns else "node"
            ef_one = np.asarray(one.flow.edge_flow, float)
            ef_batch = np.asarray(batched.flow.edge_flow, float)
            assert abs(ef_one[1] - 20.0) < 1e-6, (tag, ef_one)
            assert abs(ef_one[2] - 20.0) < 1e-6, (tag, ef_one)
            assert np.allclose(ef_one, ef_batch, rtol=1e-8, atol=1e-8), (
                tag, ef_one, ef_batch,
            )
    print("ok  assigned batches: self-exclusion holds; one-origin batches match one pass")


def test_snap_drop_keeps_assigned_ids_and_self_exclusion():
    """A middle far point is dropped; survivors keep their ids and skip self.

    File order is P, R, Q. R sits 300 m off the street and is dropped at
    the default cutoff. If assigned ids were left unfiltered, Q would
    inherit R's id and match no remaining destination.
    """
    with tempfile.TemporaryDirectory() as folder:
        _network(folder)
        gpd.GeoDataFrame(
            {"pair_id": ["pq", "r", "pq"], "w": [10.0, 10.0, 10.0]},
            geometry=[Point(50, 5), Point(200, 300), Point(350, 5)],
            crs=CRS,
        ).to_file(os.path.join(folder, "pts.geojson"), driver="GeoJSON")

        una = _base(folder)
        una.RunFlow()
        origins = una.topology.origins
        dests = una.topology.destinations
        assert len(origins.geometry) == 2
        assert len(dests.geometry) == 2
        assert list(origins.assigned_dest_id) == ["pq", "pq"], list(origins.assigned_dest_id)
        ef = np.asarray(una.flow.edge_flow, float)
        assert abs(ef[1] - 20.0) < 1e-6, ef
        assert abs(ef[2] - 20.0) < 1e-6, ef
    print("ok  snap drop: surviving assigned ids stay aligned; self-exclusion holds")


def main():
    print("Assigned self-exclusion tests:")
    test_batched_assigned_self_exclusion()
    test_snap_drop_keeps_assigned_ids_and_self_exclusion()
    print("ALL PASS")


if __name__ == "__main__":
    main()
