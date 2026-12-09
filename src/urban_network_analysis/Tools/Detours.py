"""Detours — find point pairs whose network route far exceeds the
straight line between them.

Two input modes share one engine:

* FILE MODE — settings.origins_file and settings.destinations_file are
  set: candidate pairs are O-D pairs within detour_pair_radius
  (straight-line). Pair rows carry o_weight / d_weight / criticality
  (= o_weight * d_weight) for ranking.
* AUDIT MODE — both files unset: a wholesale network-permeability
  audit. Candidate points are every network node plus (by default)
  every segment midpoint, optionally clipped to
  detour_study_area_file; every unordered pair within
  detour_pair_radius is evaluated.

A pair is FLAGGED when shortest network distance exceeds
detour_circuity_threshold x straight-line distance. Searches stop at
detour_network_cutoff x straight-line distance; pairs not reached by
then are reported unreachable (often the most interesting finds — a
river or fence with no crossing nearby).

Output: one straight LineString per pair with
    o_id, d_id, euclid_d, network_d, circuity, flagged, unreachable
(+ weights/criticality in file mode). "_d" columns are distances in
the network's native units. Network distances are measured in
GEOMETRIC length regardless of network_weight_column — circuity
against a straight line is only meaningful in consistent units.

Rhino-toolbox lineage: parameters mirror the Straightness tool's
Search Radius (Direct) / SelectionMultiplier / SearchMultiplier /
DrawLines options; this tool outputs the problematic-pair lines and
automates the pair-criticality weighting that Rhino left to a manual
export-and-join workflow.

Midpoints need no graph surgery: for midpoint m of edge (u, v) with
geometric length L, d(x, m) = min(d(x,u), d(x,v)) + L/2, with the
same-edge case handled as an along-edge offset difference. All
network searches therefore run on the unmodified node graph.
"""

from __future__ import annotations

import os

import numpy as np
import geopandas as gpd
import shapely
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra as _scipy_dijkstra
from scipy.spatial import cKDTree

from ..Settings import Settings
from ..Engines.Base import resolve_output_folder, write_gdf_outputs


class Detours:
    """Tool template: __init__(topology) / Compute(settings) / Export(settings)."""

    def __init__(self, topology):
        self.topology = topology
        self.logger = topology.logger
        self.result: gpd.GeoDataFrame | None = None
        self._crs = None

    # ──────────────────────────────────────────────────────────────
    # Candidate points.
    #
    # Each candidate point is described by four parallel arrays:
    #   xy        (n, 2) coordinates (for euclid + output geometry)
    #   anchor_a / off_a   network node + geometric offset  (route 1)
    #   anchor_b / off_b   network node + geometric offset  (route 2)
    #   edge_of   edge id the point sits on (-1 for pure nodes), with
    #   edge_pos  its geometric position along that edge — used for
    #             the exact same-edge distance term.
    #   pid       stable string id; weight (file mode; NaN in audit).
    # ──────────────────────────────────────────────────────────────

    def _points_from_network(self, settings: Settings):
        net = self.topology.network
        n_nodes = net.node_points.shape[0]
        node_xy = np.asarray(net.node_points, dtype=np.float64)[:, :2]

        mask = net.mask if net.mask is not None else np.ones(len(net.lengths), bool)
        edge_ids = np.flatnonzero(mask)

        xs, ys, aa, oa, ab, ob, eof, epos, pids = [], [], [], [], [], [], [], [], []

        # nodes
        for v in range(n_nodes):
            xs.append(node_xy[v, 0]); ys.append(node_xy[v, 1])
            aa.append(v); oa.append(0.0); ab.append(v); ob.append(0.0)
            eof.append(-1); epos.append(0.0); pids.append(f"n{v}")

        # midpoints
        if settings.detour_include_midpoints:
            mids = shapely.line_interpolate_point(
                np.asarray(net.geometry.values[edge_ids]), 0.5, normalized=True)
            mx = shapely.get_x(mids); my = shapely.get_y(mids)
            for k, e in enumerate(edge_ids):
                L = float(net.lengths[e])
                xs.append(mx[k]); ys.append(my[k])
                aa.append(int(net.start_nodes[e])); oa.append(L / 2.0)
                ab.append(int(net.end_nodes[e]));   ob.append(L / 2.0)
                eof.append(int(e)); epos.append(L / 2.0)
                pids.append(f"m{e}")

        pts = dict(
            xy=np.column_stack([xs, ys]),
            anchor_a=np.asarray(aa, np.int64), off_a=np.asarray(oa, np.float64),
            anchor_b=np.asarray(ab, np.int64), off_b=np.asarray(ob, np.float64),
            edge_of=np.asarray(eof, np.int64), edge_pos=np.asarray(epos, np.float64),
            pid=np.asarray(pids, object),
            weight=np.full(len(xs), np.nan),
        )

        area_file = (settings.detour_study_area_file or '').strip()
        if area_file:
            path = area_file if os.path.isabs(area_file) else \
                os.path.join(settings.data_folder, area_file)
            area = gpd.read_file(path).union_all()
            inside = shapely.contains_xy(area, pts["xy"][:, 0], pts["xy"][:, 1])
            for k in ("xy", "anchor_a", "off_a", "anchor_b", "off_b",
                      "edge_of", "edge_pos", "pid", "weight"):
                pts[k] = pts[k][inside]
            self.logger.log("Detours",
                            f"Study area clip: {int(inside.sum()):,} of "
                            f"{len(inside):,} candidate points retained.", v=1)
        return pts

    def _points_from_accesspoints(self, ap, prefix: str):
        net = self.topology.network
        geom = ap.geometry
        xy = np.column_stack([geom.x.to_numpy(), geom.y.to_numpy()])
        e = np.asarray(ap.nearest_edge_id, np.int64)
        # weight_to_* are in COST units; recover the geometric split via
        # the projection fraction (cost and length scale identically
        # along one edge).
        ws = np.asarray(ap.weight_to_start, np.float64)
        we = np.asarray(ap.weight_to_end, np.float64)
        tot = ws + we
        frac = np.divide(ws, tot, out=np.full_like(ws, 0.5), where=tot > 0)
        L = np.asarray(net.lengths, np.float64)[e]
        off_a = frac * L
        off_b = (1.0 - frac) * L
        uid = ap.uid if ap.uid is not None else np.arange(len(e))
        return dict(
            xy=xy,
            anchor_a=np.asarray(ap.edge_start_node, np.int64), off_a=off_a,
            anchor_b=np.asarray(ap.edge_end_node, np.int64),   off_b=off_b,
            edge_of=e, edge_pos=off_a,
            pid=np.asarray([f"{prefix}{u}" for u in uid], object),
            weight=np.asarray(ap.node_weight, np.float64)
            if ap.node_weight is not None else np.full(len(e), np.nan),
        )

    @staticmethod
    def _min_duplicate_csr(u, v, w, n):
        """CSR with min weight over parallel (u,v) arcs, both directions."""
        import pandas as pd
        df = pd.DataFrame({
            "u": np.concatenate([u, v]),
            "v": np.concatenate([v, u]),
            "w": np.concatenate([w, w]),
        })
        df = df.groupby(["u", "v"], sort=False)["w"].min().reset_index()
        return csr_matrix((df.w.to_numpy(), (df.u.to_numpy(), df.v.to_numpy())),
                          shape=(n, n))

    # ──────────────────────────────────────────────────────────────
    # Pairwise evaluation.
    # ──────────────────────────────────────────────────────────────

    @staticmethod
    def _pair_network_d(i, j, P, Q, D_rows, row_of):
        """Network distance point i (in P) → point j (in Q) given a dense
        node-distance block D_rows (rows indexed by row_of[node])."""
        best = np.inf
        for an, off in ((P["anchor_a"][i], P["off_a"][i]),
                        (P["anchor_b"][i], P["off_b"][i])):
            r = row_of.get(int(an))
            if r is None:
                continue
            for bn, boff in ((Q["anchor_a"][j], Q["off_a"][j]),
                             (Q["anchor_b"][j], Q["off_b"][j])):
                d = D_rows[r, int(bn)]
                if np.isfinite(d):
                    t = off + d + boff
                    if t < best:
                        best = t
        # exact same-edge shortcut
        if P["edge_of"][i] >= 0 and P["edge_of"][i] == Q["edge_of"][j]:
            t = abs(P["edge_pos"][i] - Q["edge_pos"][j])
            if t < best:
                best = t
        return best

    def Compute(self, settings: Settings) -> None:
        net = self.topology.network
        self._crs = getattr(net.geometry, "crs", None)
        try:
            unit = self._crs.axis_info[0].unit_name if self._crs else "unknown"
            self.logger.log("Detours", f"Network CRS linear unit: {unit} "
                            f"(all _d columns are in these units).", v=1)
        except Exception:
            pass
        n_nodes = net.node_points.shape[0]
        R = float(settings.detour_pair_radius)
        X = float(settings.detour_circuity_threshold)
        CUT = float(settings.detour_network_cutoff)

        mask = net.mask if net.mask is not None else np.ones(len(net.lengths), bool)
        graph = self._min_duplicate_csr(
            np.asarray(net.start_nodes, np.int64)[mask],
            np.asarray(net.end_nodes, np.int64)[mask],
            np.asarray(net.lengths, np.float64)[mask], n_nodes)

        audit = str(settings.detour_mode).strip().lower() != "od"
        if audit:
            P = Q = self._points_from_network(settings)
            self.logger.log("Detours",
                            f"AUDIT mode: {len(P['pid']):,} candidate points "
                            f"(nodes{' + midpoints' if settings.detour_include_midpoints else ''}), "
                            f"R={R:g}, X={X:g}, cutoff={CUT:g}.", v=1)
        else:
            P = self._points_from_accesspoints(self.topology.origins, "o")
            Q = self._points_from_accesspoints(self.topology.destinations, "d")
            self.logger.log("Detours",
                            f"O-D mode: {len(P['pid']):,} origins x "
                            f"{len(Q['pid']):,} destinations, R={R:g}, "
                            f"X={X:g}, cutoff={CUT:g}.", v=1)

        tree = cKDTree(Q["xy"])
        neighbor_lists = tree.query_ball_point(P["xy"], r=R)

        # candidate pair list (dedupe unordered pairs in audit mode)
        pairs_i, pairs_j = [], []
        for i, nbrs in enumerate(neighbor_lists):
            for j in nbrs:
                if audit:
                    if j <= i:
                        continue
                elif (P["xy"][i, 0] == Q["xy"][j, 0]
                      and P["xy"][i, 1] == Q["xy"][j, 1]):
                    continue  # coincident O and D
                pairs_i.append(i); pairs_j.append(j)
        pairs_i = np.asarray(pairs_i, np.int64)
        pairs_j = np.asarray(pairs_j, np.int64)
        if len(pairs_i) == 0:
            self.logger.log("Detours", "No candidate pairs within radius.", v=1)
            self.result = gpd.GeoDataFrame(
                {"o_id": [], "d_id": [], "euclid_d": [], "network_d": [],
                 "circuity": [], "flagged": [], "unreachable": []},
                geometry=gpd.GeoSeries([], crs=self._crs))
            return

        euclid = np.hypot(
            P["xy"][pairs_i, 0] - Q["xy"][pairs_j, 0],
            P["xy"][pairs_i, 1] - Q["xy"][pairs_j, 1])
        keep = euclid > 1e-9  # drop coincident points
        pairs_i, pairs_j, euclid = pairs_i[keep], pairs_j[keep], euclid[keep]
        self.logger.log("Detours", f"{len(pairs_i):,} candidate pairs.", v=1)

        max_half = 0.0
        if len(P["off_a"]):
            max_half = max(float(np.max(P["off_a"])), float(np.max(P["off_b"])),
                           float(np.max(Q["off_a"])), float(np.max(Q["off_b"])))

        # Tier 1: shallow Dijkstra from every needed source node, chunked.
        src_nodes = np.unique(np.concatenate(
            [P["anchor_a"][pairs_i], P["anchor_b"][pairs_i]]))
        limit1 = X * R + 2.0 * max_half + 1e-6
        order = np.argsort(P["anchor_a"][pairs_i], kind="stable")
        network_d = np.full(len(pairs_i), np.inf)

        CHUNK = max(1, int(2.0e8 / max(n_nodes, 1) / 8))  # ~200 MB per block
        # group pair indices by the chunk of src nodes that serves them
        pair_src_a = P["anchor_a"][pairs_i]
        pair_src_b = P["anchor_b"][pairs_i]
        for c0 in range(0, len(src_nodes), CHUNK):
            chunk = src_nodes[c0:c0 + CHUNK]
            D = _scipy_dijkstra(graph, directed=False, indices=chunk,
                                limit=limit1)
            row_of = {int(nd): r for r, nd in enumerate(chunk)}
            sel = np.flatnonzero(np.isin(pair_src_a, chunk)
                                 | np.isin(pair_src_b, chunk))
            for k in sel:
                d = self._pair_network_d(pairs_i[k], pairs_j[k], P, Q, D, row_of)
                if d < network_d[k]:
                    network_d[k] = d

        flagged = network_d > X * euclid  # inf (unreached) ⇒ flagged
        n_flag1 = int(flagged.sum())
        self.logger.log("Detours",
                        f"Tier-1 search (limit {limit1:.0f}): {n_flag1:,} pairs "
                        f"exceed circuity {X:g}.", v=1)

        # Tier 2: measure flagged pairs' true distance up to CUT x euclid.
        if n_flag1:
            f_idx = np.flatnonzero(flagged)
            src2 = np.unique(np.concatenate(
                [P["anchor_a"][pairs_i[f_idx]], P["anchor_b"][pairs_i[f_idx]]]))
            limit2 = CUT * float(np.max(euclid[f_idx])) + 2.0 * max_half + 1e-6
            for c0 in range(0, len(src2), CHUNK):
                chunk = src2[c0:c0 + CHUNK]
                D = _scipy_dijkstra(graph, directed=False, indices=chunk,
                                    limit=limit2)
                row_of = {int(nd): r for r, nd in enumerate(chunk)}
                sel = f_idx[np.isin(pair_src_a[f_idx], chunk)
                            | np.isin(pair_src_b[f_idx], chunk)]
                for k in sel:
                    d = self._pair_network_d(pairs_i[k], pairs_j[k], P, Q, D, row_of)
                    if d < network_d[k]:
                        network_d[k] = d

        # per-pair cutoff: beyond CUT x euclid counts as unreachable
        over_cut = network_d > CUT * euclid
        unreachable = ~np.isfinite(network_d) | over_cut
        circuity = np.where(np.isfinite(network_d), network_d / euclid, np.inf)
        flagged = circuity > X  # final verdict on measured distances

        rows = np.arange(len(pairs_i)) if settings.detour_output_all_pairs \
            else np.flatnonzero(flagged)
        self.logger.log("Detours",
                        f"Flagged pairs: {int(flagged.sum()):,} "
                        f"({int(unreachable.sum()):,} unreachable within "
                        f"cutoff). Writing {len(rows):,} rows.", v=1)

        geom = [shapely.LineString([P["xy"][pairs_i[k]], Q["xy"][pairs_j[k]]])
                for k in rows]
        data = {
            "o_id": P["pid"][pairs_i[rows]],
            "d_id": Q["pid"][pairs_j[rows]],
            "euclid_d": euclid[rows],
            "network_d": np.where(unreachable[rows], np.nan, network_d[rows]),
            "circuity": np.where(unreachable[rows], np.nan, circuity[rows]),
            "flagged": flagged[rows],
            "unreachable": unreachable[rows],
        }
        if not audit:
            ow = P["weight"][pairs_i[rows]]
            dw = Q["weight"][pairs_j[rows]]
            data["o_weight"] = ow
            data["d_weight"] = dw
            data["criticality"] = ow * dw
        self.result = gpd.GeoDataFrame(data, geometry=geom, crs=self._crs)

    # ──────────────────────────────────────────────────────────────
    # Mode (b): route-chain detour scan over k_alternatives routes.
    # ──────────────────────────────────────────────────────────────

    def ScanRoutes(self, settings: Settings, route_records) -> gpd.GeoDataFrame:
        """Scan enumerated routes for within-route detours.

        route_records: Flow._route_records tuples
            (route_id, o_uid, d_arr_idx, rank, cost, flow, packed_edges)
        where packed = (edge_id << 1) | dir, dir 0 = start->end.

        ALL enumerated routes (every rank) are scanned for candidate
        pairs by along-route separation; every candidate is then
        VERIFIED against the network's true shortest distance between
        the two points, and kept only if that too exceeds the
        threshold. (Alternative routes wander by construction, so the
        along-route test alone would flag pairs that have perfectly
        direct connections.) For each route, sample points are its
        node chain plus the
        midpoint of every traversed edge; every point pair within
        detour_pair_radius whose along-route separation exceeds
        detour_circuity_threshold x straight-line is flagged. Pairs are
        deduped across routes on their point identities; each output
        line carries n_routes, n_od_pairs, total_flow, max_circuity
        and the flow-weighted mean_circuity.
        """
        net = self.topology.network
        self._crs = getattr(net.geometry, "crs", None)
        R = float(settings.detour_pair_radius)
        X = float(settings.detour_circuity_threshold)
        node_xy = np.asarray(net.node_points, dtype=np.float64)[:, :2]
        lengths = np.asarray(net.lengths, np.float64)
        starts = np.asarray(net.start_nodes, np.int64)
        ends = np.asarray(net.end_nodes, np.int64)
        mid_xy_cache: dict = {}

        agg: dict = {}
        n_broken = 0
        anchors: dict = {}   # point id -> ((node, off), (node, off))
        for (route_id, o_uid, d_arr_idx, rank, cost, flow, packed) in route_records:
            flow = float(flow)
            # decode node chain + midpoints with cumulative geometric dist
            # packed[0] is the ORIGIN HOP (virtual origin -> entry
            # node; its dir bit encodes the entry node: 0 = edge start,
            # 1 = edge end) and packed[-1] is the DESTINATION HOP
            # (walker stops mid-edge). The partial hop legs shift every
            # cumulative distance by a constant, which cancels out of
            # along-route DIFFERENCES, so the chain starts at the entry
            # node (cum 0) and the destination hop is skipped; hop-edge
            # midpoints are not sampled (the walker may not pass them).
            if len(packed) < 3:
                continue
            p0 = int(packed[0])
            e0, dr0 = p0 >> 1, p0 & 1
            entry = int(starts[e0] if dr0 == 0 else ends[e0])
            # if the next edge doesn't touch the hop's claimed entry
            # node, the other end of the snap edge is the real entry
            if len(packed) >= 3:
                e1 = int(packed[1]) >> 1
                if entry not in (int(starts[e1]), int(ends[e1])):
                    alt = int(ends[e0] if dr0 == 0 else starts[e0])
                    if alt in (int(starts[e1]), int(ends[e1])):
                        entry = alt
            prev_node = entry
            anchors[f"n{entry}"] = ((entry, 0.0), (entry, 0.0))
            ids = [f"n{entry}"]
            xs = [node_xy[entry, 0]]; ys = [node_xy[entry, 1]]
            cum = [0.0]
            c = 0.0
            broken = False
            mids = packed[1:-1]
            k = 0
            while k < len(mids):
                pknum = mids[k]
                e = int(pknum) >> 1
                # Consecutive same-edge entries are one pass THROUGH a
                # destination's virtual connector on that edge (in via
                # one half, out via the other): consume both as a
                # single full traversal.
                if k + 1 < len(mids) and (int(mids[k + 1]) >> 1) == e:
                    k += 1
                k += 1
                # Direction by CHAIN CONTINUITY, not the packed dir bit:
                # the bit encodes AB/BA flow attribution and is not a
                # reliable traversal direction (the engine's own node
                # accumulator infers direction the same way).
                a_, b_ = int(starts[e]), int(ends[e])
                prev = prev_node
                if a_ == prev:
                    b = b_
                elif b_ == prev:
                    b = a_
                else:
                    broken = True
                    break
                L = float(lengths[e])
                m = mid_xy_cache.get(e)
                if m is None:
                    pt = shapely.line_interpolate_point(
                        net.geometry.values[e], 0.5, normalized=True)
                    m = (float(pt.x), float(pt.y))
                    mid_xy_cache[e] = m
                anchors[f"m{e}"] = ((int(starts[e]), L / 2.0),
                                     (int(ends[e]), L / 2.0))
                ids.append(f"m{e}"); xs.append(m[0]); ys.append(m[1])
                cum.append(c + L / 2.0)
                c += L
                anchors[f"n{b}"] = ((b, 0.0), (b, 0.0))
                ids.append(f"n{b}"); xs.append(node_xy[b, 0])
                ys.append(node_xy[b, 1]); cum.append(c)
                prev_node = b
            if broken:
                n_broken += 1
                continue
            if len(ids) < 3:
                continue
            xy = np.column_stack([xs, ys])
            cum = np.asarray(cum)
            tree = cKDTree(xy)
            seen = set()
            for i, j in tree.query_pairs(r=R):
                along = abs(cum[i] - cum[j])
                dx = xy[i, 0] - xy[j, 0]; dy = xy[i, 1] - xy[j, 1]
                euclid = (dx * dx + dy * dy) ** 0.5
                if euclid <= 1e-9 or along <= X * euclid:
                    continue
                key = (ids[i], ids[j]) if ids[i] < ids[j] else (ids[j], ids[i])
                if key in seen:
                    continue  # once per route
                seen.add(key)
                circ = along / euclid
                a = agg.get(key)
                if a is None:
                    agg[key] = a = dict(
                        xy_a=tuple(xy[i]), xy_b=tuple(xy[j]), euclid=euclid,
                        n_routes=0, total_flow=0.0, od=set(),
                        max_circ=0.0, wsum_circ=0.0, wsum=0.0)
                a["n_routes"] += 1
                a["total_flow"] += flow
                a["od"].add((o_uid, int(d_arr_idx)))
                if circ > a["max_circ"]:
                    a["max_circ"] = circ
                w = max(flow, 1e-12)
                a["wsum_circ"] += circ * w
                a["wsum"] += w

        # ── Verification: a candidate found along SOME route is only a
        # real detour if the NETWORK's shortest path between the two
        # points also exceeds X x straight-line. Alternative routes
        # wander by construction, so their subpaths flag pairs that
        # have perfectly direct connections; this pass removes those.
        if agg:
            CUT = float(settings.detour_network_cutoff)
            mask_e = net.mask if net.mask is not None else                 np.ones(len(lengths), bool)
            graph = self._min_duplicate_csr(
                starts[mask_e], ends[mask_e], lengths[mask_e],
                node_xy.shape[0])
            src_nodes = sorted({a[0][0] for k in agg for a in (anchors[k[0]],)}
                               | {anchors[k[0]][1][0] for k in agg})
            max_eu = max(a["euclid"] for a in agg.values())
            max_off = max(float(lengths[mask_e].max()) / 2.0, 0.0)
            limit = CUT * max_eu + 2.0 * max_off + 1e-6
            D = _scipy_dijkstra(graph, directed=False,
                                indices=np.asarray(src_nodes, np.int64),
                                limit=limit)
            row_of = {int(n): i for i, n in enumerate(src_nodes)}
            dropped = 0
            for key in list(agg):
                (a1, o1), (a2, o2) = anchors[key[0]]
                (b1, p1), (b2, p2) = anchors[key[1]]
                best = np.inf
                for an, off in ((a1, o1), (a2, o2)):
                    r = row_of.get(int(an))
                    if r is None:
                        continue
                    for bn, boff in ((b1, p1), (b2, p2)):
                        d = D[r, int(bn)]
                        if np.isfinite(d) and off + d + boff < best:
                            best = off + d + boff
                # same-edge direct term for two midpoints of one edge is
                # impossible here (key ids differ); node-on-same-edge
                # cases are covered through the graph itself.
                a = agg[key]
                if best <= X * a["euclid"]:
                    dropped += 1
                    del agg[key]
                else:
                    a["network_d"] = best if np.isfinite(best) else np.nan
            self.logger.log("Detours",
                            f"Verification: {dropped:,} candidate pair(s) "
                            f"dropped (a direct network connection "
                            f"exists); {len(agg):,} confirmed.", v=1)

        rows = sorted(agg.items(), key=lambda kv: -kv[1]["total_flow"])
        data = {
            "o_id": [k[0] for k, _ in rows],
            "d_id": [k[1] for k, _ in rows],
            "euclid_d": [a["euclid"] for _, a in rows],
            "network_d": [a.get("network_d", np.nan) for _, a in rows],
            "max_circuity": [a["max_circ"] for _, a in rows],
            "mean_circuity": [a["wsum_circ"] / a["wsum"] for _, a in rows],
            "n_routes": [a["n_routes"] for _, a in rows],
            "n_od_pairs": [len(a["od"]) for _, a in rows],
            "total_flow": [a["total_flow"] for _, a in rows],
        }
        geom = [shapely.LineString([a["xy_a"], a["xy_b"]]) for _, a in rows]
        self.logger.log("Detours",
                        f"Route scan: {len(rows):,} verified detour pairs "
                        f"across {len(route_records):,} routes "
                        f"(all ranks scanned, network-verified; "
                        f"R={R:g}, X={X:g}"
                        + (f"; {n_broken} undecodable route(s) skipped"
                           if n_broken else "")
                        + ").", v=1)
        return gpd.GeoDataFrame(data, geometry=geom, crs=self._crs)

    def Export(self, settings: Settings, folder_prefix: str = "detours_",
               file_name: str = "detours") -> None:
        if self.result is None:
            raise RuntimeError("Detours.Compute() must run before Export().")
        folder = resolve_output_folder(settings, folder_prefix)
        write_gdf_outputs(self.result, settings, folder, file_name,
                          self.logger, "Detours", desc="detour-pairs")
