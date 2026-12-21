"""Logger file tee and output_log wiring.

Run:  python tests/test_logger.py
"""

import os
import sys
import tempfile

import geopandas as gpd
from shapely.geometry import LineString, Point

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from urban_network_analysis import UNA  # noqa: E402
from urban_network_analysis.Logger import Logger  # noqa: E402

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


def main():
    print("Logger tests:")
    test_logger_verbosity_filter()
    test_logger_close_without_file()
    test_runflow_writes_log_file()
    test_runflow_log_in_stamp_folder()
    print("ALL PASS")


if __name__ == "__main__":
    main()
