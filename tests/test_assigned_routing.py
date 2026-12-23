"""Assigned origin-destination routing: the shared-id index, the
accessibility warning that those ids are ignored, and a foreign
destination snapped onto an assigned route.

The foreign-destination case sends one origin (weight 10) to a single
destination along a straight path, with a second destination named by
no origin snapped onto the middle of that path. One-pass keeps that
stop in the graph; a one-origin batch does not. Batched, one-pass, and
the pair routed with the foreign destination absent must agree.

Run:  python tests/test_assigned_routing.py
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
from urban_network_analysis.Settings import Settings  # noqa: E402
from urban_network_analysis.Topology import (  # noqa: E402
    AccessPoints,
    Topology,
    _pair_key,
)
# Package __init__ binds the name UNA to the class, which hides the
# submodule. The class looks up engines on the submodule.
una_mod = sys.modules["urban_network_analysis.UNA"]

CRS = "EPSG:3857"

# Five 100 m edges. Origin at 50 m, assigned destination at 450 m,
# foreign destination on the midpoint of edge 2.
_FOREIGN_EDGES = [LineString([(x, 0), (x + 100, 0)]) for x in range(0, 500, 100)]
_FOREIGN_ORIGIN = Point(50, 0)
_FOREIGN_ASSIGNED = Point(450, 0)
_FOREIGN_STOP = Point(250, 0)


def test_pair_key():
    assert _pair_key(3) == "3"
    assert _pair_key(3.0) == "3"
    assert _pair_key("3") == "3"
    assert _pair_key("3.0") == "3"
    assert _pair_key(" 3 ") == "3"
    assert _pair_key(np.int64(3)) == "3"
    assert _pair_key(np.float64(3.0)) == "3"
    assert _pair_key("3.5") == "3.5"
    assert _pair_key("district") == "district"
    assert _pair_key(None) is None
    assert _pair_key("") is None
    assert _pair_key("  ") is None
    assert _pair_key(float("nan")) is None
    assert _pair_key(pd.NA) is None
    assert _pair_key("nan") is None
    print("  pair key: PASS")


def test_index_in_memory():
    topo = Topology(verbosity=0)
    topo.origins = AccessPoints(topo.logger)
    topo.origins.assigned_dest_id = np.array(
        [3, "3.0", "other", None, "  ", "district"], dtype=object,
    )
    topo.origins.node_weight = np.ones(6)
    topo.destinations = AccessPoints(topo.logger)
    topo.destinations.uid = np.array(
        [3, 3.0, "3", "nope", "district", "district"], dtype=object,
    )
    topo.destinations.node_weight = np.ones(6)

    settings = Settings()
    settings.origin_destination_id_column = "pair_id"
    settings.destination_id_column = "stop_group"
    topo._build_assigned_routing(settings)

    keys = list(topo.origins.assigned_dest_id)
    assert keys == ["3", "3", "other", None, None, "district"], keys
    assert list(topo.destinations.id_to_dest_indices["3"]) == [0, 1, 2]
    assert list(topo.destinations.id_to_dest_indices["district"]) == [4, 5]
    assert "other" not in topo.destinations.id_to_dest_indices
    assert topo.destinations.id_to_dest_indices.get(None) is None
    # "nope" is on a destination but no origin names it.
    assert topo.destinations.paired_anywhere.tolist() == [
        True, True, True, False, True, True,
    ]

    settings.origin_destination_id_column = ""
    settings.destination_id_column = ""
    topo._build_assigned_routing(settings)
    assert topo.destinations.id_to_dest_indices is None
    assert topo.destinations.paired_anywhere is None
    print("  in-memory index: PASS")


def test_index_from_files():
    with tempfile.TemporaryDirectory() as folder:
        gpd.GeoDataFrame(
            {"eid": [0]},
            geometry=[LineString([(0, 0), (100, 0)])],
        ).to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
        gpd.GeoDataFrame(
            {"pair_id": [1, "1.0", "b"], "w": [1, 1, 1]},
            geometry=[Point(10, 1), Point(20, 1), Point(30, 1)],
        ).to_file(os.path.join(folder, "origins.geojson"), driver="GeoJSON")
        gpd.GeoDataFrame(
            {"pair_id": [1, 1, "b", "c"], "w": [2, 3, 5, 7]},
            geometry=[Point(40, 1), Point(50, 1), Point(60, 1), Point(70, 1)],
        ).to_file(os.path.join(folder, "destinations.geojson"), driver="GeoJSON")
        gpd.GeoDataFrame(
            {"name": ["a"]},
            geometry=[Point(10, 1)],
        ).to_file(os.path.join(folder, "origins_no_id.geojson"), driver="GeoJSON")

        una = UNA(verbosity=0)
        s = una.settings
        s.data_folder = folder
        s.network_file = "net.geojson"
        s.origins_file = "origins.geojson"
        s.destinations_file = "destinations.geojson"
        s.origin_destination_id_column = "pair_id"
        s.destination_id_column = "pair_id"
        una.topology.AddNetwork(s)
        una.topology.AddOrigins(s)
        una.topology.AddDestinations(s)

        assert list(una.topology.origins.assigned_dest_id) == ["1", "1", "b"]
        index = una.topology.destinations.id_to_dest_indices
        assert list(index["1"]) == [0, 1]
        assert list(index["b"]) == [2]
        assert list(index["c"]) == [3]
        assert una.topology.destinations.paired_anywhere.tolist() == [
            True, True, True, False,
        ]

        s.origins_file = "origins_no_id.geojson"
        try:
            una.topology.AddOrigins(s)
        except ValueError as exc:
            assert "pair_id" in str(exc)
        else:
            raise AssertionError("missing origin id column should raise")
    print("  file index: PASS")


class _StubEngine:
    def __init__(self, topology, settings, *args, **kwargs):
        self.reach = None

    def Centrality(self, settings, show_progress=None):
        pass

    def ExportAccessibilityResults(self, *args, **kwargs):
        pass

    def OD_Matrix(self, *args, **kwargs):
        pass

    def ExportODM(self, *args, **kwargs):
        pass


class _Points:
    geometry = (None,)


def _stub_loads(una):
    una.topology.origins = _Points()
    una.topology.AddNetwork = lambda settings: None
    una.topology.AddOrigins = lambda settings: None
    una.topology.AddDestinations = lambda settings: None
    una.topology.AddObstacles = lambda settings: None


def _warning_logged(una) -> bool:
    return any(
        "ids are ignored" in entry["details"]
        for entry in una.topology.logger.log_list
    )


def test_accessibility_warning():
    saved_elev = una_mod.AccessibilityWElevation
    saved_turns = una_mod.AccessibilityWTurns
    una_mod.AccessibilityWElevation = _StubEngine
    una_mod.AccessibilityWTurns = _StubEngine
    try:
        for turns in (False, True):
            una = UNA(verbosity=0)
            _stub_loads(una)
            una.settings.turns = turns
            una.settings.output_geojson = False
            una.settings.output_feather = False
            una.settings.output_csv = False
            una.settings.output_shp = False
            una.RunAccessibility()
            assert not _warning_logged(una), "warning fired with empty id columns"

            una = UNA(verbosity=0)
            _stub_loads(una)
            una.settings.turns = turns
            una.settings.origin_destination_id_column = "pair_id"
            una.settings.destination_id_column = "pair_id"
            una.settings.output_geojson = False
            una.settings.output_feather = False
            una.settings.output_csv = False
            una.settings.output_shp = False
            una.RunAccessibility()
            assert _warning_logged(una), "warning missing when both id columns are set"
            # destination id alone is a label, not assigned routing
            una = UNA(verbosity=0)
            _stub_loads(una)
            una.settings.destination_id_column = "stop_id"
            una.settings.output_geojson = False
            una.settings.output_feather = False
            una.settings.output_csv = False
            una.settings.output_shp = False
            una.RunAccessibility()
            assert not _warning_logged(una), "warning fired for destination id alone"

        una = UNA(verbosity=0)
        _stub_loads(una)
        una.settings.origin_uid_column = "oid"
        una.settings.destination_id_column = "did"
        una.settings.output_geojson = False
        una.settings.output_feather = False
        una.settings.output_csv = False
        una.settings.output_shp = False
        una.RunODM()
        assert not _warning_logged(una), "ODM warning fired without an origin group id"

        una = UNA(verbosity=0)
        _stub_loads(una)
        una.settings.origin_uid_column = "oid"
        una.settings.origin_destination_id_column = "pair_id"
        una.settings.destination_id_column = "pair_id"
        una.settings.output_geojson = False
        una.settings.output_feather = False
        una.settings.output_csv = False
        una.settings.output_shp = False
        una.RunODM()
        assert _warning_logged(una), "ODM warning missing when both id columns are set"
    finally:
        una_mod.AccessibilityWElevation = saved_elev
        una_mod.AccessibilityWTurns = saved_turns
    print("  accessibility warning: PASS")


def _build_foreign_dest_route(folder: str, foreign: bool) -> None:
    gpd.GeoDataFrame(
        {"eid": range(len(_FOREIGN_EDGES))}, geometry=_FOREIGN_EDGES, crs=CRS,
    ).to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame(
        {"pair_id": ["A"], "w": [10.0]},
        geometry=[_FOREIGN_ORIGIN], crs=CRS,
    ).to_file(os.path.join(folder, "origins.geojson"), driver="GeoJSON")
    if foreign:
        ids, weights, geoms = (
            ["A", "B"], [1.0, 1.0], [_FOREIGN_ASSIGNED, _FOREIGN_STOP],
        )
    else:
        ids, weights, geoms = ["A"], [1.0], [_FOREIGN_ASSIGNED]
    gpd.GeoDataFrame(
        {"pair_id": ids, "w": weights}, geometry=geoms, crs=CRS,
    ).to_file(os.path.join(folder, "destinations.geojson"), driver="GeoJSON")


def _run_assigned_flow(folder: str, batch_size: int, turns: bool):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "origins.geojson"
    s.destinations_file = "destinations.geojson"
    s.origin_weight_column = "w"
    s.destination_weight_column = "w"
    s.origin_destination_id_column = "pair_id"
    s.destination_id_column = "pair_id"
    s.flow_engine = "aggregate_flow"
    s.flow_od_batch_size = batch_size
    s.flow_decay = False
    s.flow_compute_node_flow = True
    s.search_radius = 1500
    s.turns = turns
    s.output_geojson = False
    s.output_feather = False
    s.output_csv = False
    s.output_shp = False
    s.output_wStamp = False
    s.output_folder = os.path.join(folder, "Results")
    una.RunFlow()
    return {
        "ab": np.asarray(una.flow.edge_flow_AB, dtype=np.float64).copy(),
        "ba": np.asarray(una.flow.edge_flow_BA, dtype=np.float64).copy(),
        "flow": np.asarray(una.flow.edge_flow, dtype=np.float64).copy(),
        "nodes": np.asarray(una.flow.node_flow, dtype=np.float64).copy(),
        "paired": np.asarray(
            una.topology.destinations.paired_anywhere, dtype=bool,
        ).copy(),
        "n_dest": int(len(una.topology.destinations.geometry)),
    }


def _agree(label, a, b):
    assert a.shape == b.shape, label
    if not np.allclose(a, b, rtol=1e-8, atol=1e-8):
        raise AssertionError(f"{label}\n{a}\n{b}")


def test_foreign_dest_on_assigned_route():
    with tempfile.TemporaryDirectory() as folder:
        _build_foreign_dest_route(folder, foreign=False)
        reference = {
            turns: _run_assigned_flow(folder, 0, turns)
            for turns in (False, True)
        }

        _build_foreign_dest_route(folder, foreign=True)
        for turns in (False, True):
            one = _run_assigned_flow(folder, 0, turns)
            batched = _run_assigned_flow(folder, 1, turns)
            ref = reference[turns]
            tag = "turns" if turns else "node"

            # The foreign stop is in the layer and named by no origin.
            # One-pass keeps it in the graph; the batch graph does not.
            assert one["n_dest"] == 2, one["n_dest"]
            assert one["paired"].tolist() == [True, False], one["paired"]

            for key in ("ab", "ba", "flow", "nodes"):
                _agree(f"{tag} one-pass vs batch {key}", one[key], batched[key])
                _agree(f"{tag} one-pass vs pair {key}", one[key], ref[key])
                _agree(f"{tag} batch vs pair {key}", batched[key], ref[key])

            # The assigned pair sends 10 along every edge of the path.
            assert np.allclose(ref["flow"], 10.0, atol=1e-8), (tag, ref["flow"])
    print("  foreign destination on assigned route: PASS")


def main():
    print("Assigned-routing tests:")
    test_pair_key()
    test_index_in_memory()
    test_index_from_files()
    test_accessibility_warning()
    test_foreign_dest_on_assigned_route()
    print("ALL PASS")


if __name__ == "__main__":
    main()
