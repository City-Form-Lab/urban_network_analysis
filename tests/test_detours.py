"""Hand-verifiable tests for the Detours tool (Phase 1).

Toy world (EPSG:3857 meters) — a LADDER WITHOUT RUNGS:

    y=200:  o───o───o───o───o───o───o───o───o───o───o   (100 m segments, x=0..1000)
            │                                       │
    y=0:    o───o───o───o───o───o───o───o───o───o───o

  The two streets connect ONLY at x=0 and x=1000. A pair facing
  across the 200 m gap at position x has network distance
  2*min(x, 1000-x) + 200, so circuity (2*min(x,1000-x)+200)/200.

  With X = 3: across-node pairs are flagged exactly for
  x in {300, 400, 500, 600, 700}  (circuity 4, 5, 6, 5, 4).
  At x=500: euclid 200, network 1200, circuity 6.0 (exact).

  Across-midpoint pairs (mid-x = m): offsets 50+50 plus the node
  path, network = 2*min(m-50, 950-m) + 300, flagged for
  mid-x in {250..750} (at m=450: 1100, circuity 5.5).

  An ISLAND segment (480,80)-(520,80) is disconnected: its endpoints
  are within R of both streets -> unreachable=True pairs.

Run:  python tests/test_detours.py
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


def build_toy(folder: str, with_island=True) -> None:
    edges = []
    for y in (0, 200):
        for x in range(0, 1000, 100):
            edges.append(LineString([(x, y), (x + 100, y)]))
    edges.append(LineString([(0, 0), (0, 200)]))
    edges.append(LineString([(1000, 0), (1000, 200)]))
    if with_island:
        edges.append(LineString([(480, 80), (520, 80)]))
    gpd.GeoDataFrame({"eid": range(len(edges))}, geometry=edges, crs=CRS) \
       .to_file(os.path.join(folder, "net.geojson"), driver="GeoJSON")

    gpd.GeoDataFrame({"name": ["oA", "oB"], "w": [10.0, 2.0]},
                     geometry=[Point(500, 10), Point(100, 10)], crs=CRS) \
       .to_file(os.path.join(folder, "ods_o.geojson"), driver="GeoJSON")
    gpd.GeoDataFrame({"name": ["dA", "dB"], "w": [5.0, 1.0]},
                     geometry=[Point(500, 190), Point(100, 190)], crs=CRS) \
       .to_file(os.path.join(folder, "ods_d.geojson"), driver="GeoJSON")


def fresh(folder, **over):
    una = UNA(verbosity=0)
    s = una.settings
    s.data_folder = folder
    s.network_file = "net.geojson"
    s.output_folder = os.path.join(folder, "Results")
    s.output_geojson = False
    s.output_csv = False
    s.output_feather = True
    s.detour_pair_radius = 250.0
    s.detour_circuity_threshold = 3.0
    s.detour_network_cutoff = 25.0
    for k, v in over.items():
        setattr(s, k, v)
    return una


def endpoints_xy(geom):
    c = list(geom.coords)
    return (tuple(np.round(c[0][:2], 3)), tuple(np.round(c[-1][:2], 3)))


def across_node_pairs(res):
    """{x: row} for output rows joining (x,0)-(x,200)."""
    out = {}
    for _, r in res.iterrows():
        a, b = endpoints_xy(r.geometry)
        if a[0] == b[0] and {a[1], b[1]} == {0.0, 200.0}:
            out[a[0]] = r
    return out


def test_audit_mode(folder):
    una = fresh(folder)
    una.RunDetours()
    res = una.detours.result
    assert len(res) > 0

    fl = res[res.flagged & ~res.unreachable]
    nodes_only = fl[fl.o_id.astype(str).str.startswith("n")
                    & fl.d_id.astype(str).str.startswith("n")]
    mids_only = fl[fl.o_id.astype(str).str.startswith("m")
                   & fl.d_id.astype(str).str.startswith("m")]
    ac = across_node_pairs(nodes_only)
    flagged_x = sorted(x for x in ac)
    assert flagged_x == [300.0, 400.0, 500.0, 600.0, 700.0], flagged_x
    acm = across_node_pairs(mids_only)
    assert sorted(acm) == [250.0, 350.0, 450.0, 550.0, 650.0, 750.0], sorted(acm)
    r500 = ac[500.0]
    assert abs(r500.euclid_d - 200.0) < 1e-6
    assert abs(r500.network_d - 1200.0) < 1e-6
    assert abs(r500.circuity - 6.0) < 1e-9
    print("ok  audit: node pairs flagged exactly at x=300..700 (x=500: 6.0); midpoint pairs at 250..750")

    # midpoint pair at mid-x = 450 (edges [400,500]) exact values
    m = acm[450.0]
    assert str(m.o_id).startswith("m") and str(m.d_id).startswith("m")
    # offsets 50+50 + node path 2*400+200 = 1100 -> circuity 5.5
    assert abs(m.network_d - 1100.0) < 1e-6
    assert abs(m.circuity - 5.5) < 1e-9
    print("ok  audit: midpoint pair at x=450 -> 1100/200 = 5.5, ids m*")

    # island: disconnected pairs are unreachable + flagged
    unr = res[res.unreachable]
    assert len(unr) > 0
    assert unr.flagged.all()
    assert unr.network_d.isna().all()
    print(f"ok  audit: {len(unr)} island pairs unreachable (network_d NaN, flagged)")

    # nothing within the same street flags
    same_street = [r for _, r in res[res.flagged].iterrows()
                   if endpoints_xy(r.geometry)[0][1] == endpoints_xy(r.geometry)[1][1]
                   and not r.unreachable]
    assert len(same_street) == 0, same_street
    print("ok  audit: no same-street pair flagged")


def test_all_pairs_toggle(folder):
    una = fresh(folder, detour_output_all_pairs=True)
    una.RunDetours()
    res = una.detours.result
    ac = across_node_pairs(res)
    # x=100: circuity (2*100+200)/200 = 2.0 -> present but unflagged
    assert 100.0 in ac
    r = ac[100.0]
    assert not r.flagged and abs(r.circuity - 2.0) < 1e-9
    assert res.flagged.sum() < len(res)
    print("ok  all-pairs: x=100 present with circuity 2.0, unflagged")


def test_od_mode(folder):
    una = fresh(folder, detour_mode="od",
                origins_file="ods_o.geojson", destinations_file="ods_d.geojson",
                origin_weight_column="w", destination_weight_column="w")
    una.RunDetours()
    res = una.detours.result
    # oA(500,10)-dA(500,190): euclid 180, network 1200 -> circuity 6.67 flagged
    assert len(res) == 1, res[["o_id", "d_id", "circuity"]]
    r = res.iloc[0]
    assert abs(r.euclid_d - 180.0) < 1e-6
    assert abs(r.network_d - 1200.0) < 1e-4
    assert r.flagged and not r.unreachable
    assert abs(r.criticality - 50.0) < 1e-9     # 10 * 5
    print("ok  O-D mode: oA-dA flagged (1200/180), criticality 50; oB-dB (circuity 2.2) excluded")


def test_validation():
    una = UNA(verbosity=0)
    una.settings.detour_mode = "od"
    una.settings.origins_file = ""
    try:
        una.RunDetours()
        raise AssertionError("od mode with blank origins_file should raise")
    except ValueError:
        print("ok  validation: od mode with blank origins_file raises")

    una = UNA(verbosity=0)
    una.settings.detour_circuity_threshold = 0.9
    try:
        una.settings.Validation()
        raise AssertionError("X <= 1 should fail validation")
    except ValueError:
        print("ok  validation: circuity threshold <= 1 rejected")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        build_toy(folder)
        test_audit_mode(folder)
        test_all_pairs_toggle(folder)
        test_od_mode(folder)
    test_validation()
    print("ALL DETOURS TESTS PASSED")
