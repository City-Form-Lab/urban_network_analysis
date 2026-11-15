"""Assigned origin-destination routing: the shared-id index, and the
accessibility warning that those ids are ignored.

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


def main():
    print("Assigned-routing tests:")
    test_pair_key()
    test_index_in_memory()
    test_index_from_files()
    test_accessibility_warning()
    print("ALL PASS")


if __name__ == "__main__":
    main()
