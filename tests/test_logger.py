"""Logger file tee and output_log wiring.

Run:  python tests/test_logger.py
"""

import json
import os
import sys
import tempfile

import geopandas as gpd
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from urban_network_analysis import UNA  # noqa: E402
from urban_network_analysis.Logger import Logger  # noqa: E402
from urban_network_analysis.Settings import Settings  # noqa: E402

CRS = "EPSG:3857"


def test_logger_verbosity_filter():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "run_log.txt")
        log = Logger(verbosity=1)
        log.start_file(path)
        log.log("Test", "hello", v=1)
        log.log("Quiet", "hidden", v=2)
        log.close_file()
        text = open(path, encoding="utf-8").read()
        if "hello" not in text:
            raise AssertionError(f"expected v=1 line in log file, got:\n{text}")
        if "hidden" in text:
            raise AssertionError(f"v=2 line should be omitted at verbosity 1, got:\n{text}")
    print("  logger verbosity filter: PASS")


def test_logger_close_without_file():
    log = Logger(verbosity=0)
    log.close_file()
    print("  logger close without file: PASS")


def _build_toy(folder: str) -> None:
    gpd.GeoDataFrame(
        {"eid": [0]},
        geometry=[LineString([(0, 0), (100, 0)])],
        crs=CRS,
    ).to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame(
        {"id": [1]},
        geometry=[Point(20, 1)],
        crs=CRS,
    ).to_file(os.path.join(folder, "origins.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame(
        {"id": [1]},
        geometry=[Point(80, 1)],
        crs=CRS,
    ).to_file(os.path.join(folder, "destinations.geojson"), driver="GeoJSON")


def test_runflow_writes_log_file():
    with tempfile.TemporaryDirectory() as folder:
        _build_toy(folder)
        una = UNA(verbosity=1)
        _configure_toy_flow(una, folder, output_wStamp=False)
        una.RunFlow()

        path = os.path.join(folder, "Results", "Results_log.txt")
        if not os.path.isfile(path):
            raise AssertionError(f"expected log file at {path}")
        text = open(path, encoding="utf-8").read()
        if "UNA" not in text:
            raise AssertionError(f"expected UNA log line, got:\n{text}")
        if "AggregateFlow" not in text:
            raise AssertionError(f"expected AggregateFlow log line, got:\n{text}")
        if una.topology.logger._file is not None:
            raise AssertionError("log file handle should be closed after RunFlow")
    print("  RunFlow output_log file: PASS")


def _configure_toy_flow(una, folder, **kwargs):
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.origins_file = "origins.geojson"
    s.destinations_file = "destinations.geojson"
    s.flow_engine = "aggregate_flow"
    s.flow_decay = False
    s.search_radius = 200
    s.output_geojson = False
    s.output_feather = False
    s.output_csv = False
    s.output_shp = False
    s.output_folder = os.path.join(folder, "Results")
    s.output_log = True
    for key, value in kwargs.items():
        setattr(s, key, value)
    return s


def test_runflow_log_in_stamp_folder():
    with tempfile.TemporaryDirectory() as folder:
        _build_toy(folder)
        una = UNA(verbosity=1)
        _configure_toy_flow(
            una, folder,
            output_wStamp=True,
            output_geojson=True,
        )
        una.RunFlow()

        results = os.path.join(folder, "Results")
        parent_log = os.path.join(results, "Results_log.txt")
        if os.path.isfile(parent_log):
            raise AssertionError(f"log should not be in the parent Results folder: {parent_log}")
        subdirs = [
            os.path.join(results, name)
            for name in os.listdir(results)
            if os.path.isdir(os.path.join(results, name))
        ]
        if len(subdirs) != 1:
            raise AssertionError(f"expected one timestamp folder, got {subdirs}")
        run_dir = subdirs[0]
        log_path = os.path.join(run_dir, "Results_log.txt")
        if not os.path.isfile(log_path):
            raise AssertionError(f"expected log file at {log_path}")
        geojson_path = os.path.join(run_dir, "Results.geojson")
        if not os.path.isfile(geojson_path):
            raise AssertionError(f"expected results geojson beside the log at {geojson_path}")
        text = open(log_path, encoding="utf-8").read()
        if "AggregateFlow" not in text:
            raise AssertionError(f"expected AggregateFlow log line, got:\n{text}")
    print("  RunFlow log in timestamp folder: PASS")


def _stamp_dirs(results_dir):
    return [
        name for name in os.listdir(results_dir)
        if os.path.isdir(os.path.join(results_dir, name))
    ]


def _assert_pin_cleared(una, label):
    pinned = una.settings._run_output_folder
    if pinned is not None:
        raise AssertionError(f"{label} left _run_output_folder={pinned!r}")
    if una.topology.logger._file is not None:
        raise AssertionError(f"{label} left the log file handle open")


def test_tool_then_flow_uses_its_own_folder(tool_name, run_tool):
    with tempfile.TemporaryDirectory() as folder:
        _build_toy(folder)
        una = UNA(verbosity=1)
        _configure_toy_flow(
            una, folder,
            output_wStamp=True,
            output_geojson=True,
        )
        run_tool(una)
        _assert_pin_cleared(una, tool_name)

        results = os.path.join(folder, "Results")
        tool_dirs = [n for n in _stamp_dirs(results) if n.startswith(f"{tool_name}_")]
        if len(tool_dirs) != 1:
            raise AssertionError(
                f"expected one {tool_name}_ folder, got {_stamp_dirs(results)}"
            )
        tool_dir = os.path.join(results, tool_dirs[0])
        log_path = os.path.join(tool_dir, "Results_log.txt")
        if not os.path.isfile(log_path):
            raise AssertionError(f"expected {tool_name} log at {log_path}")

        una.RunFlow()
        _assert_pin_cleared(una, "RunFlow")
        flow_dirs = [n for n in _stamp_dirs(results) if n.startswith("flow_")]
        if len(flow_dirs) != 1:
            raise AssertionError(
                f"expected one flow_ folder, got {_stamp_dirs(results)}"
            )
        flow_geo = os.path.join(results, flow_dirs[0], "Results.geojson")
        if not os.path.isfile(flow_geo):
            raise AssertionError(f"expected flow geojson at {flow_geo}")
        stale = os.path.join(tool_dir, "Results.geojson")
        if os.path.isfile(stale):
            raise AssertionError(f"RunFlow wrote into the {tool_name} folder: {stale}")
    print(f"  {tool_name} then RunFlow separate folders: PASS")


def test_runflow_drops_stale_output_pin():
    with tempfile.TemporaryDirectory() as folder:
        _build_toy(folder)
        una = UNA(verbosity=1)
        _configure_toy_flow(
            una, folder,
            output_wStamp=True,
            output_geojson=True,
        )
        fake = os.path.join(folder, "stale_clusters")
        os.makedirs(fake)
        una.settings._run_output_folder = fake
        una.RunFlow()
        _assert_pin_cleared(una, "RunFlow")
        if os.path.isfile(os.path.join(fake, "Results.geojson")):
            raise AssertionError(f"RunFlow wrote into the stale pin: {fake}")
        results = os.path.join(folder, "Results")
        flow_dirs = [n for n in _stamp_dirs(results) if n.startswith("flow_")]
        flow_geo = (
            os.path.join(results, flow_dirs[0], "Results.geojson")
            if len(flow_dirs) == 1 else None
        )
        if flow_geo is None or not os.path.isfile(flow_geo):
            raise AssertionError(
                f"expected flow output under Results/flow_*, got {_stamp_dirs(results)}"
            )
    print("  RunFlow drops a stale output pin: PASS")


def test_composite_export_does_not_pin_later_run():
    with tempfile.TemporaryDirectory() as folder:
        _build_toy(folder)
        una = UNA(verbosity=1)
        _configure_toy_flow(
            una, folder,
            output_wStamp=True,
            output_geojson=True,
        )
        una.composite_results = [(
            "origins",
            gpd.GeoDataFrame(
                {"v": [1.0]},
                geometry=[Point(20, 1)],
                crs=CRS,
            ),
        )]
        una._export_batch_composite()
        _assert_pin_cleared(una, "composite export")

        results = os.path.join(folder, "Results")
        composite_dirs = [n for n in _stamp_dirs(results) if n.startswith("composite_")]
        if len(composite_dirs) != 1:
            raise AssertionError(
                f"expected one composite_ folder, got {_stamp_dirs(results)}"
            )
        composite_dir = os.path.join(results, composite_dirs[0])
        if not os.path.isfile(os.path.join(composite_dir, "composite.geojson")):
            raise AssertionError(f"expected composite geojson in {composite_dir}")

        una.RunFlow()
        _assert_pin_cleared(una, "RunFlow after composite")
        if os.path.isfile(os.path.join(composite_dir, "Results.geojson")):
            raise AssertionError("RunFlow wrote into the composite folder")
        flow_dirs = [n for n in _stamp_dirs(results) if n.startswith("flow_")]
        flow_geo = (
            os.path.join(results, flow_dirs[0], "Results.geojson")
            if len(flow_dirs) == 1 else None
        )
        if flow_geo is None or not os.path.isfile(flow_geo):
            raise AssertionError(
                f"expected flow output under Results/flow_*, got {_stamp_dirs(results)}"
            )
    print("  composite export then RunFlow: PASS")


def test_run_output_folder_not_serialized():
    stale = r"C:\stale\clusters_2020"
    pin_field = Settings.__dataclass_fields__["_run_output_folder"]
    if pin_field.metadata.get("serialize", True):
        raise AssertionError(
            "expected _run_output_folder metadata serialize=False, "
            f"got {dict(pin_field.metadata)!r}"
        )

    settings = Settings()
    settings._run_output_folder = stale
    dumped = settings.ToDict(compact=False)
    if "_run_output_folder" in dumped:
        raise AssertionError(
            f"ToDict persisted the pin: {dumped.get('_run_output_folder')!r}"
        )
    if "_version" not in dumped:
        raise AssertionError("ToDict dropped _version")
    compact = settings.ToDict(compact=True)
    if "_run_output_folder" in compact:
        raise AssertionError(
            f"compact ToDict persisted the pin: {compact.get('_run_output_folder')!r}"
        )

    applied = Settings()
    applied._run_output_folder = stale
    applied.ApplyRow({"_run_output_folder": stale, "search_radius": "100"})
    if applied._run_output_folder is not None:
        raise AssertionError(
            f"ApplyRow kept the pin: {applied._run_output_folder!r}"
        )
    if applied.search_radius != 100.0:
        raise AssertionError(
            f"ApplyRow did not apply search_radius, got {applied.search_radius!r}"
        )

    with tempfile.TemporaryDirectory() as folder:
        saved = Settings()
        saved.data_folder = folder
        saved._run_output_folder = stale
        path = os.path.join(folder, "settings.json")
        saved.Save(path)
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        if "_run_output_folder" in payload:
            raise AssertionError("Save wrote _run_output_folder")
        payload["_run_output_folder"] = stale
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        loaded = Settings()
        loaded._run_output_folder = r"C:\dirty"
        loaded.Load(path)
        if loaded._run_output_folder is not None:
            raise AssertionError(
                f"Load kept the pin: {loaded._run_output_folder!r}"
            )
    print("  _run_output_folder is not serialized: PASS")


def main():
    print("Logger tests:")
    test_logger_verbosity_filter()
    test_logger_close_without_file()
    test_runflow_writes_log_file()
    test_runflow_log_in_stamp_folder()
    test_tool_then_flow_uses_its_own_folder("clusters", lambda una: una.RunClusters())
    test_tool_then_flow_uses_its_own_folder("detours", lambda una: una.RunDetours())
    test_runflow_drops_stale_output_pin()
    test_composite_export_does_not_pin_later_run()
    test_run_output_folder_not_serialized()
    print("ALL PASS")


if __name__ == "__main__":
    main()
