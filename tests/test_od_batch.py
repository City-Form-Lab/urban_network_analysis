"""Assigned-pair batching sums to the same edge flows as one pass.

Disjoint streets, including two origins that share a destination and
one origin that matches nothing. One-origin batches and one pass must
agree, and a batch size set without id columns must stay one pass.

Run:  python tests/test_od_batch.py
"""

import os
import sys
import tempfile

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from urban_network_analysis import UNA  # noqa: E402
from urban_network_analysis.Settings import Settings  # noqa: E402

CRS = "EPSG:3857"


def build_toy(folder: str) -> None:
    # Street y=0 carries two origins that share one destination.
    # Street y=3000 carries an origin whose id matches nothing.
    edges = [
        LineString([(0, y), (100, y)])
        for y in (0, 1000, 2000, 3000)
    ]
    gpd.GeoDataFrame(
        {"eid": range(len(edges))}, geometry=edges, crs=CRS,
    ).to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")

    origins = gpd.GeoDataFrame(
        {"pair_id": [1, 1, 2, 3, 9]},
        geometry=[
            Point(20, 1), Point(40, 1),
            Point(20, 1001), Point(20, 2001), Point(20, 3001),
        ],
        crs=CRS,
    )
    origins.to_file(os.path.join(folder, "origins.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame(
        {"pair_id": [1, 2, 3]},
        geometry=[Point(80, 1), Point(80, 1001), Point(80, 2001)],
        crs=CRS,
    ).to_file(os.path.join(folder, "destinations.geojson"), driver="GeoJSON")


def run_flow(folder: str, batch_size: int, assigned: bool, turns: bool):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "origins.geojson"
    s.destinations_file = "destinations.geojson"
    s.flow_engine = "aggregate_flow"
    s.flow_od_batch_size = batch_size
    s.flow_decay = False
    s.flow_compute_node_flow = True
    s.search_radius = 200
    s.turns = turns
    s.output_geojson = False
    s.output_feather = False
    s.output_csv = False
    s.output_shp = False
    s.output_wStamp = False
    s.output_folder = os.path.join(folder, "Results")
    if assigned:
        s.origin_destination_id_column = "pair_id"
        s.destination_id_column = "pair_id"
    una.RunFlow()
    return (
        np.asarray(una.flow.edge_flow_AB, dtype=np.float64).copy(),
        np.asarray(una.flow.edge_flow_BA, dtype=np.float64).copy(),
        np.asarray(una.flow.node_flow, dtype=np.float64).copy(),
    )


def _agree(label, a, b):
    assert a.shape == b.shape, label
    if not np.allclose(a, b, rtol=1e-8, atol=1e-8):
        raise AssertionError(f"{label}\n{a}\n{b}")


def test_batch_matches_one_pass():
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        for turns in (False, True):
            one = run_flow(folder, 0, assigned=True, turns=turns)
            batched = run_flow(folder, 1, assigned=True, turns=turns)
            tag = "turns" if turns else "node"
            assert float(one[0].sum() + one[1].sum()) > 0.0, tag
            _agree(f"{tag} AB", one[0], batched[0])
            _agree(f"{tag} BA", one[1], batched[1])
            _agree(f"{tag} nodes", one[2], batched[2])

            plain = run_flow(folder, 0, assigned=False, turns=turns)
            ignored = run_flow(folder, 5, assigned=False, turns=turns)
            _agree(f"{tag} all-pairs AB", plain[0], ignored[0])
            _agree(f"{tag} all-pairs BA", plain[1], ignored[1])
    print("  batch matches one pass: PASS")


def test_negative_batch_size():
    settings = Settings()
    settings.flow_od_batch_size = -3
    try:
        settings.Validation()
    except ValueError as exc:
        assert "flow_od_batch_size" in str(exc)
    else:
        raise AssertionError("negative flow_od_batch_size should fail validation")
    print("  negative batch size: PASS")


def main():
    print("OD batch tests:")
    test_negative_batch_size()
    test_batch_matches_one_pass()
    print("ALL PASS")


if __name__ == "__main__":
    main()
