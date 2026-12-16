"""Clusters — network single-linkage clustering of point layers.

Finds spatial clusters of the ORIGINS layer along the network:
business clusters, street-vendor clusters, crime clusters, tree
clusters — any event aggregation where "together" means together on
the walkable network rather than as the crow flies.

Definition (single-linkage under network distance):

* a point belongs to a cluster when it is within
  ``cluster_radius`` NETWORK distance of at least one other member
  (clusters are the connected components of that adjacency);
* a cluster is kept when it has at least ``cluster_min_points``
  members AND, when ``cluster_min_weight`` > 0, at least that sum of
  member weights (``origin_weight_column``). Both criteria must hold.

Distances are measured in GEOMETRIC length regardless of
``network_weight_column`` — clustering is a spatial notion.

Outputs
    <name>_points.*    the input points with ``cluster_id`` (-1 for
                       points in no surviving cluster),
                       ``cluster_size`` and ``cluster_weight``.
    <name>_clusters.*  one row per cluster: ``cluster_id``,
                       ``n_points``, ``weight_sum``, ``n_edges``,
                       ``extent_length`` and geometry = the dissolved
                       union of the network edges its internal
                       connections traverse (member snap edges
                       included in full) — the streets the cluster
                       actually occupies, not a convex hull.

Rhino-toolbox lineage: Cluster Radius -> cluster_radius,
MinClusterSize -> cluster_min_points; SaveWeight and GroupAndCopy are
subsumed by the always-on outputs. The minimum-weight criterion is
new in the Python package.

Unrelated to ``Topology.BuildClusters`` (an internal
thread-partitioning device for parallel engines).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import geopandas as gpd
import shapely
from scipy.sparse.csgraph import dijkstra as _scipy_dijkstra
from scipy.spatial import cKDTree

from ..Settings import Settings
from ..Engines.Base import resolve_output_folder, write_gdf_outputs
from .Detours import Detours as _Detours   # shared CSR helper


class _UnionFind:
    def __init__(self, n):
        self.p = np.arange(n)

    def find(self, a):
        p = self.p
        while p[a] != a:
            p[a] = p[p[a]]
            a = p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


class Clusters:
    """Tool template: __init__(topology) / Compute(settings) / Export(settings)."""

    def __init__(self, topology):
        self.topology = topology
        self.logger = topology.logger
        self.points_result: gpd.GeoDataFrame | None = None
        self.clusters_result: gpd.GeoDataFrame | None = None
        self._crs = None

    # ──────────────────────────────────────────────────────────────
    def Compute(self, settings: Settings) -> None:
        net = self.topology.network
        ap = self.topology.origins
        self._crs = getattr(net.geometry, "crs", None)
        try:
            if self._crs is not None and self._crs.is_geographic:
                self.logger.log("Clusters",
                                "WARNING: the network CRS is GEOGRAPHIC "
                                "(degrees) — cluster_radius would be "
                                "interpreted in degrees. Reproject the "
                                "network and points to a projected CRS "
                                "(meters/feet) first.", v=1)
            else:
                unit = self._crs.axis_info[0].unit_name if self._crs else "unknown"
                self.logger.log("Clusters",
                                f"Network CRS linear unit: {unit} "
                                f"(cluster_radius and extent_length are in "
                                f"these units).", v=1)
        except Exception:
            pass

        R = float(settings.cluster_radius)
        MINP = int(settings.cluster_min_points)
        MINW = float(settings.cluster_min_weight)

        n_nodes = net.node_points.shape[0]
        lengths = np.asarray(net.lengths, np.float64)
        starts = np.asarray(net.start_nodes, np.int64)
        ends = np.asarray(net.end_nodes, np.int64)
        mask = net.mask if net.mask is not None else np.ones(len(lengths), bool)
        graph = _Detours._min_duplicate_csr(
            starts[mask], ends[mask], lengths[mask], n_nodes)

        # point arrays (geometric offsets recovered from the cost split)
        n_pts = len(ap.nearest_edge_id)
        E = np.asarray(ap.nearest_edge_id, np.int64)
        ws = np.asarray(ap.weight_to_start, np.float64)
        we = np.asarray(ap.weight_to_end, np.float64)
        tot = ws + we
        frac = np.divide(ws, tot, out=np.full_like(ws, 0.5), where=tot > 0)
        L_e = lengths[E]
        A1 = np.asarray(ap.edge_start_node, np.int64); O1 = frac * L_e
        A2 = np.asarray(ap.edge_end_node, np.int64);   O2 = (1.0 - frac) * L_e
        EPOS = O1
        W = np.asarray(ap.node_weight, np.float64) if ap.node_weight is not None \
            else np.ones(n_pts)
        xy = ap.xy  # snapped coordinates — euclid(snapped) <= network, so
        #             a KD prefilter at R cannot miss an adjacency pair.

        self.logger.log("Clusters",
                        f"{n_pts:,} points, cluster_radius={R:g}, "
                        f"min_points={MINP}, min_weight={MINW:g}.", v=1)

        # candidate pairs
        tree = cKDTree(xy)
        pairs = np.asarray(sorted(tree.query_pairs(r=R)), dtype=np.int64)
        if len(pairs) == 0:
            self._empty_results(ap, settings)
            return
        pi, pj = pairs[:, 0], pairs[:, 1]
        self.logger.log("Clusters", f"{len(pairs):,} candidate pairs "
                        f"within straight-line {R:g}.", v=1)

        # same-edge exact distances
        net_d = np.full(len(pairs), np.inf)
        same = E[pi] == E[pj]
        net_d[same] = np.abs(EPOS[pi[same]] - EPOS[pj[same]])
        best_src = np.full(len(pairs), -1, np.int64)   # -1 = same-edge path
        best_dst = np.full(len(pairs), -1, np.int64)

        # pass 1 — chunked bounded Dijkstra, vectorized 4-combo evaluation
        max_off = float(max(O1.max(), O2.max())) if n_pts else 0.0
        limit = R + 2.0 * max_off + 1e-6
        src_nodes = np.unique(np.concatenate([A1[pi], A2[pi], A1[pj], A2[pj]]))
        CHUNK = max(1, int(2.0e8 / max(n_nodes, 1) / 8))
        row_map = np.full(n_nodes, -1, np.int64)
        for c0 in range(0, len(src_nodes), CHUNK):
            chunk = src_nodes[c0:c0 + CHUNK]
            D = _scipy_dijkstra(graph, directed=False, indices=chunk,
                                limit=limit)
            row_map[:] = -1
            row_map[chunk] = np.arange(len(chunk))
            for ai, oi in ((A1[pi], O1[pi]), (A2[pi], O2[pi])):
                rows = row_map[ai]
                ok = rows >= 0
                if not ok.any():
                    continue
                for aj, oj in ((A1[pj], O1[pj]), (A2[pj], O2[pj])):
                    d = np.full(len(pairs), np.inf)
                    d[ok] = oi[ok] + D[rows[ok], aj[ok]] + oj[ok]
                    better = d < net_d
                    if better.any():
                        net_d[better] = d[better]
                        best_src[better] = ai[better]
                        best_dst[better] = aj[better]

        adj = net_d <= R + 1e-9
        self.logger.log("Clusters",
                        f"{int(adj.sum()):,} adjacency pairs at network "
                        f"distance <= {R:g}.", v=1)

        # union-find → components
        uf = _UnionFind(n_pts)
        for a, b in pairs[adj]:
            uf.union(int(a), int(b))
        roots = np.fromiter((uf.find(i) for i in range(n_pts)), np.int64, n_pts)

        comp = pd.DataFrame({"root": roots, "w": W})
        g = comp.groupby("root")
        sizes = g.size(); wsums = g.w.sum()
        keep_roots = sizes[(sizes >= MINP)
                           & (wsums >= MINW)].index.to_numpy()
        # rank: by weight sum desc, then size desc → ids 1..K
        order = sorted(keep_roots,
                       key=lambda r: (-wsums[r], -sizes[r], r))
        root_to_id = {r: k + 1 for k, r in enumerate(order)}

        cluster_id = np.array([root_to_id.get(r, -1) for r in roots], np.int64)
        n_clusters = len(order)
        self.logger.log("Clusters",
                        f"{n_clusters} cluster(s) satisfy min_points>="
                        f"{MINP} AND min_weight>={MINW:g}; "
                        f"{int((cluster_id > 0).sum()):,} member points, "
                        f"{int((cluster_id < 0).sum()):,} non-members.", v=1)

        # pass 2 — member-edge extents: reconstruct the shortest path of
        # every adjacency pair INSIDE a kept cluster (predecessors are
        # recomputed chunked; pass 1 kept none to bound memory).
        edge_of_pair = self._uv_edge_lookup(starts[mask], ends[mask],
                                            lengths[mask],
                                            np.flatnonzero(mask))
        in_kept = adj & (cluster_id[pi] > 0) & (cluster_id[pi] == cluster_id[pj])
        cl_edges: dict[int, set] = {root_to_id[r]: set() for r in order}
        # member snap edges, in full
        for k in range(n_pts):
            if cluster_id[k] > 0:
                cl_edges[cluster_id[k]].add(int(E[k]))
        need = np.flatnonzero(in_kept & (best_src >= 0))
        if len(need):
            srcs = np.unique(best_src[need])
            for c0 in range(0, len(srcs), CHUNK):
                chunk = srcs[c0:c0 + CHUNK]
                D, P = _scipy_dijkstra(graph, directed=False, indices=chunk,
                                       limit=limit, return_predecessors=True)
                row_map[:] = -1
                row_map[chunk] = np.arange(len(chunk))
                sel = need[row_map[best_src[need]] >= 0]
                for k in sel:
                    r = row_map[best_src[k]]
                    cid = cluster_id[pi[k]]
                    node = int(best_dst[k])
                    src = int(best_src[k])
                    es = cl_edges[cid]
                    while node != src:
                        prev = int(P[r, node])
                        if prev < 0:
                            break
                        eid = edge_of_pair.get((prev, node) if prev < node
                                               else (node, prev))
                        if eid is not None:
                            es.add(eid)
                        node = prev

        # outputs
        self._build_outputs(settings, ap, cluster_id, W, cl_edges,
                            sizes, wsums, root_to_id, roots, lengths)

    # ──────────────────────────────────────────────────────────────
    @staticmethod
    def _uv_edge_lookup(u, v, w, eids):
        """(min(u,v),max(u,v)) -> edge id of the SHORTEST parallel edge
        (matches the CSR, which keeps the min-weight parallel arc)."""
        lo = np.minimum(u, v); hi = np.maximum(u, v)
        df = pd.DataFrame({"lo": lo, "hi": hi, "w": w, "e": eids})
        df = df.sort_values("w").drop_duplicates(["lo", "hi"], keep="first")
        return {(int(a), int(b)): int(e)
                for a, b, e in zip(df.lo, df.hi, df.e)}

    def _build_outputs(self, settings, ap, cluster_id, W, cl_edges,
                       sizes, wsums, root_to_id, roots, lengths):
        net = self.topology.network
        id_to_root = {v: k for k, v in root_to_id.items()}

        size_col = np.zeros(len(cluster_id), np.int64)
        wsum_col = np.zeros(len(cluster_id), np.float64)
        for cid, root in id_to_root.items():
            m = cluster_id == cid
            size_col[m] = int(sizes[root])
            wsum_col[m] = float(wsums[root])

        pts = gpd.GeoDataFrame(
            {
                "uid": ap.uid if ap.uid is not None
                       else np.arange(len(cluster_id)),
                "weight": W,
                "cluster_id": cluster_id,
                "cluster_size": size_col,
                "cluster_weight": np.round(wsum_col, 6),
            },
            geometry=gpd.GeoSeries(ap.geometry.values, crs=self._crs),
        )
        self.points_result = pts

        rows = []
        geoms = []
        for cid in sorted(cl_edges):
            es = sorted(cl_edges[cid])
            root = id_to_root[cid]
            part = shapely.line_merge(shapely.union_all(
                [net.geometry.values[e] for e in es]))
            geoms.append(part)
            rows.append(dict(
                cluster_id=cid,
                n_points=int(sizes[root]),
                weight_sum=round(float(wsums[root]), 6),
                n_edges=len(es),
                extent_length=round(float(lengths[list(es)].sum()), 3),
            ))
        self.clusters_result = gpd.GeoDataFrame(
            rows, geometry=gpd.GeoSeries(geoms, crs=self._crs)) if rows else \
            gpd.GeoDataFrame({"cluster_id": []},
                             geometry=gpd.GeoSeries([], crs=self._crs))

    def _empty_results(self, ap, settings):
        self.logger.log("Clusters", "No candidate pairs within radius — "
                        "no clusters.", v=1)
        n = len(ap.nearest_edge_id)
        self.points_result = gpd.GeoDataFrame(
            {"uid": ap.uid if ap.uid is not None else np.arange(n),
             "weight": np.asarray(ap.node_weight, np.float64)
                       if ap.node_weight is not None else np.ones(n),
             "cluster_id": np.full(n, -1),
             "cluster_size": np.zeros(n, np.int64),
             "cluster_weight": np.zeros(n)},
            geometry=gpd.GeoSeries(ap.geometry.values, crs=self._crs))
        self.clusters_result = gpd.GeoDataFrame(
            {"cluster_id": []}, geometry=gpd.GeoSeries([], crs=self._crs))

    # ──────────────────────────────────────────────────────────────
    def Export(self, settings: Settings, folder_prefix: str = "clusters_",
               file_name: str = "clusters") -> None:
        if self.points_result is None:
            raise RuntimeError("Clusters.Compute() must run before Export().")
        folder = resolve_output_folder(settings, folder_prefix)
        write_gdf_outputs(self.points_result, settings, folder,
                          file_name + "_points", self.logger, "Clusters",
                          desc="cluster-points")
        write_gdf_outputs(self.clusters_result, settings, folder,
                          file_name + "_clusters", self.logger, "Clusters",
                          desc="cluster-extents")
