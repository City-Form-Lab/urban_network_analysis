"""
AggregateFlow — scalable alternative flow engine for state-wide analyses.

Design
======
Trades path-level fidelity for near-linear scaling. Instead of enumerating
K alternative paths per OD pair (O(K · Dijkstra) per origin), this engine
computes flow over the OD pair's MAX NODE GRADIENT NETWORK — the maximum
extent of the network that can possibly be accessed given the user
parameters (search_radius, detour ratio/buffer, custom edge costs,
elevation gain) — using precomputed forward and backward NodeGradient
tables and predecessor trees.

Per-OD algorithm (via-arc gradient-overlap model)
=================================================

  1. d_o[v], pred_o[v] = distance / predecessor from the origin virtual
     node (bounded forward Dijkstra).
  2. d_d[v], pred_d[v] = distance / next-hop toward the destination
     virtual node (bounded backward Dijkstra on the reversed CSR;
     computed once per Centrality call, reused across all origins).
  3. d_shortest = d_o[d_node]; budget = cutoff(d_shortest)
     (flow_detour_mode: ratio / buffer / min).
  4. Max node gradient network = every arc (u, v) with weight w where

        d_o[u] + w + d_d[v] <= budget

     i.e. every arc that lies on SOME admissible walk from origin to
     destination. This is the full gradient-overlap envelope — strictly
     larger than the union of the two shortest-path trees.
  5. Each admissible arc is a VIA-ARC carrying weight

        q(u,v) = decay(excess),  excess = d_o[u] + w + d_d[v] - d_shortest

     where decay is flow_path_detour_penalty (with
     flow_route_enumeration_beta / logistic midpoint). Weights are
     normalized so that sum(q) = trip_volume. excess is the extra
     length of the BEST route through that arc, so the decay settings
     directly control how strongly flow concentrates on the shortest
     route and how it decays onto longer detours.
  6. The flow assigned to a via-arc travels
        shortest(o -> u)  +  arc(u,v)  +  shortest(v -> d)
     along the two predecessor trees. Loading is done with two O(n)
     tree-accumulation passes (descending d_o for origin legs,
     descending d_d for destination legs) — no per-path walking.
  7. Exclusions (all exact, all O(n)):
       * DEAD-END / U-TURN ARCS: an arc is skipped when pred_d[v] == u
         (its destination leg immediately returns through u) or
         pred_o[u] == v (its origin leg arrived through v). This zeroes
         every arc of every cul-de-sac branch — flow never enters
         dead-end streets.
       * SNAP-EDGE CROSSING: the origin and destination snap edges'
         own network arcs are never traversed (a trip cannot walk past
         its own origin/destination point), and legs contaminated by
         such a crossing are excluded via an O(n) marking pass over
         each predecessor tree.

Conservation guarantees (by construction):
  * Flow leaving the origin = trip volume: every via-arc's origin leg
    terminates through an origin connector arc, and connector arcs
    carry the origin snap edge id — so the segment fronting the origin
    accumulates exactly the origin weight.
  * The same amount arrives at the destination: every destination leg
    terminates through a destination connector arc — the destination
    snap edge accumulates exactly the trip volume.
  * Interior edges are bounded by the trip volume (each unit of flow
    crosses an edge at most once along its via-walk).

Trip volume, decay curve, Huff destination shares, elevation and custom
edge costs all come from Settings and behave identically to Flow. The
directional AB/BA split is preserved because arcs carry direction bits.

Interface
=========
Populates edge_flow / edge_flow_AB / edge_flow_BA / node_flow just like
Flow. ExportFlowResult (inherited from Base) writes them unchanged.
RunBatch's composite-output feature picks up edge_flow via getattr —
no downstream change.

Implementation
==============
Standalone engine — inherits only from Base, not from Flow. It builds
its own DiGraph -> CSR pipeline (network arcs + destination virtual
nodes + origin virtual nodes) rather than sharing Flow's, so the two
engines can evolve independently. This duplicates some plumbing
(digraph/CSR construction, Settings resolution) that is structurally
similar to Flow's, but deliberately does not carry over the pieces
Flow needs and this engine doesn't: k-alternatives enumeration, the
turn-aware line graph, assigned-routing, route/debug-print bookkeeping.
Turn-aware routing (settings.turns) is supported through a SEPARATE
code path: when turns=True, Centrality dispatches to a line-graph
(arc-state) pipeline where each directed arc of the node graph is a
state and turn penalties live on state transitions. The turns=False
path is completely untouched by this feature -- it runs the exact same
node-graph code as before. See "Turn-aware pipeline" section below.

Design principle - trust Settings
==================================
Every parameter read here is declared in source/Settings.py with a
default; settings.Validation() runs before Centrality() (via
AggregateFlow._prepare_params). No getattr fallbacks, no
`settings.field or "default"` guards. Missing fields are fixed in
Settings.py, not here.
"""
from __future__ import annotations

import math
import time
import threading
import concurrent.futures

import networkx as nx
import numpy as np
import pandas as pd
import numba as nb
from scipy.sparse import csr_matrix as _scipy_csr
from scipy.sparse.csgraph import dijkstra as _scipy_dijkstra

from ..Settings import Settings
from ..Topology import Topology
from .Base import Base
from . import _betweenness_numba as _bnumba
from ._access_power import AccessPower


_VALID_METHODS = ("none", "exponential", "logistic")
_VALID_MODES   = ("ratio", "buffer", "min", "power")


def _normalize_method(name) -> str:
    if name is None:
        return "none"
    n = str(name).strip().lower()
    if n in ("exp", "exponent", "exponential"):
        return "exponential"
    if n in ("logit", "logistic"):
        return "logistic"
    if n in ("", "none", "off", "false"):
        return "none"
    raise ValueError(
        f"Unknown decay/penalty method: {name!r}. Expected one of "
        f"{_VALID_METHODS} (or 'exp', 'exponent', 'logit', 'off')."
    )


def _cutoff_for_shortest(shortest_d: float, mode: str, ratio: float, buffer: float,
                         gamma: float = 0.0, alpha: float = 0.0) -> float:
    if mode == "ratio":
        cutoff = shortest_d * ratio
    elif mode == "buffer":
        cutoff = shortest_d + buffer
    elif mode == "min":
        cutoff = min(shortest_d * ratio, shortest_d + buffer)
    elif mode == "power":
        # Sub-linear excess: allowed detour = gamma * d^alpha, so the
        # RELATIVE tolerance declines with trip length (matching GPS
        # route-choice evidence) while the absolute slack keeps growing.
        # alpha=1 reproduces ratio behaviour, alpha=0 reproduces buffer.
        cutoff = shortest_d + gamma * (shortest_d ** alpha if shortest_d > 0.0 else 0.0)
    else:
        raise ValueError(f"Unknown detour_mode {mode!r}, expected one of {_VALID_MODES}.")
    # Float-safety margin. With flow_detour_ratio = 1.0 the budget equals
    # the shortest cost EXACTLY, and arcs on the true shortest path whose
    # d_o + w + d_d accumulates ~1e-10 of floating-point error fall just
    # over the line — fragmenting the path (the dead-end pruning then
    # cascades the gaps). A micrometer-scale tolerance admits them while
    # being far below the smallest real cost difference the network can
    # express (weights are rounded to network_precision decimals).
    return cutoff + 1e-6 + 1e-9 * cutoff


# ======================================================================
# Numba kernel — via-arc loading over the max node gradient network.
# All per-OD work happens here; the Python driver just assembles arrays.
# ======================================================================

# Decay-curve codes (semantics parallel Flow's `flow_path_detour_penalty`).
_DECAY_EQUAL       = 0
_DECAY_EXPONENTIAL = 1
_DECAY_LOGISTIC    = 2


@nb.njit(cache=True, inline='always')
def _find_arc(indptr, indices, u, v):
    """CSR arc index of (u -> v), or -1. Parallel arcs are collapsed to
    the min-weight one during digraph build, so the match is unique."""
    for ai in range(indptr[u], indptr[u + 1]):
        if indices[ai] == v:
            return ai
    return -1


@nb.njit(cache=True, inline='always')
def _decay(curve_id, beta, midpoint, excess):
    """Route-enumeration decay curve. Matches Flow's semantics.

    curve_id: 0 = equal (no decay), 1 = exponential, 2 = logistic.
    """
    if curve_id == _DECAY_EQUAL:
        return 1.0
    if curve_id == _DECAY_EXPONENTIAL:
        if excess <= 0.0:
            return 1.0
        return np.exp(-beta * excess)
    # Logistic (ln(99)/midpoint convention): weight 0.99 at zero excess,
    # 0.5 at excess = midpoint, 0.01 at excess = 2*midpoint.  The
    # midpoint SHIFT matches Flow.py (k_alternatives) and the documented
    # Settings semantics; before v2.8 this kernel omitted the shift,
    # making the aggregate engine's logistic much sharper than k_alt's
    # for the same midpoint.
    k = np.log(99.0) / midpoint
    return 1.0 / (1.0 + np.exp(k * (excess - midpoint)))


@nb.njit(cache=True, fastmath=True)
def _accumulate_od_flow(
    indptr, indices, weights, edge_id_of_arc, dir_of_arc,
    d_o, d_d, pred_o, pred_d,
    origin_virtual_node, dest_virtual_node,
    o_edge_id, d_edge_id,
    d_shortest, budget,
    decay_curve_id, decay_beta, decay_midpoint,
    trip_volume,
    n_net,
    out_AB, out_BA, out_node_flow,
):
    """Via-arc flow accumulator over the max node gradient network.

    Every admissible arc (d_o[u] + w + d_d[v] <= budget) receives a
    decay-weighted share of trip_volume; the share travels
    shortest(o->u) + arc + shortest(v->d) via the predecessor trees.
    Loading is two O(n) tree-accumulation passes. Returns the flow
    delivered at the destination virtual node (== trip_volume when the
    envelope is non-degenerate; the caller may log any gap).

    Exclusions: u-turn arcs (pred_d[v] == u or pred_o[u] == v — this
    zeroes all dead-end streets), the origin/destination snap edges'
    own network arcs, and legs contaminated by a snap-edge crossing.

    ``n_net`` is passed explicitly to distinguish network nodes from
    virtual nodes — out_node_flow.shape must NOT be used for that
    purpose (it is 0 when node flow is disabled).
    """
    n_nodes = d_o.shape[0]

    # ── 1. Reach mask: nodes inside the gradient-overlap envelope ────
    reach = np.zeros(n_nodes, dtype=nb.boolean)
    n_r = 0
    for v in range(n_nodes):
        dov = d_o[v]
        ddv = d_d[v]
        if dov < np.inf and ddv < np.inf and dov + ddv <= budget:
            reach[v] = True
            n_r += 1

    if not reach[dest_virtual_node] or not reach[origin_virtual_node]:
        return 0.0

    reach_nodes = np.empty(n_r, dtype=np.int64)
    p = 0
    for v in range(n_nodes):
        if reach[v]:
            reach_nodes[p] = v
            p += 1

    order_o = reach_nodes[np.argsort(d_o[reach_nodes])]   # ascending d_o
    order_d = reach_nodes[np.argsort(d_d[reach_nodes])]   # ascending d_d

    # ── 2. Leg contamination marking ──────────────────────────────────
    # cont_o[v]: the origin leg o->v crosses the DESTINATION snap edge.
    # cont_d[v]: the destination leg v->d crosses the ORIGIN snap edge.
    # (The origin tree never crosses the origin edge and the destination
    # tree never crosses the destination edge — connectors dominate.)
    # Ascending orders guarantee the predecessor is marked before v.
    cont_o = np.zeros(n_nodes, dtype=nb.boolean)
    cont_d = np.zeros(n_nodes, dtype=nb.boolean)
    for i in range(n_r):
        v = order_o[i]
        pv = pred_o[v]
        if pv < 0:
            continue
        if cont_o[pv]:
            cont_o[v] = True
        elif v < n_net and pv < n_net:
            ai = _find_arc(indptr, indices, pv, v)
            if ai >= 0 and edge_id_of_arc[ai] == d_edge_id:
                cont_o[v] = True
    for i in range(n_r):
        v = order_d[i]
        pv = pred_d[v]
        if pv < 0:
            continue
        if cont_d[pv]:
            cont_d[v] = True
        elif v < n_net and pv < n_net:
            ai = _find_arc(indptr, indices, v, pv)
            if ai >= 0 and edge_id_of_arc[ai] == o_edge_id:
                cont_d[v] = True

    # ── 3. Pass 1 — total decay weight over admissible via-arcs ──────
    q_sum = 0.0
    for i in range(n_r):
        u = reach_nodes[i]
        if cont_o[u]:
            continue
        for ai in range(indptr[u], indptr[u + 1]):
            x = indices[ai]
            if not reach[x] or cont_d[x]:
                continue
            arc_w = weights[ai]
            if d_o[u] + arc_w + d_d[x] > budget:
                continue
            eid = edge_id_of_arc[ai]
            if u < n_net and x < n_net and (eid == o_edge_id or eid == d_edge_id):
                continue                      # never walk past the O/D point
            if pred_d[x] == u or pred_o[u] == x:
                continue                      # u-turn / dead-end arc
            excess = d_o[u] + arc_w + d_d[x] - d_shortest
            if excess < 0.0:
                excess = 0.0
            q_sum += _decay(decay_curve_id, decay_beta, decay_midpoint, excess)

    if q_sum <= 0.0:
        return 0.0
    scale = trip_volume / q_sum

    # ── 4. Pass 2 — seed via-arc shares ───────────────────────────────
    # acc_o[u] collects flow that must be carried from the origin to u
    # (origin legs); acc_d[x] collects flow carried from x to the
    # destination (destination legs). The arc itself is loaded here.
    acc_o = np.zeros(n_nodes, dtype=np.float64)
    acc_d = np.zeros(n_nodes, dtype=np.float64)
    for i in range(n_r):
        u = reach_nodes[i]
        if cont_o[u]:
            continue
        for ai in range(indptr[u], indptr[u + 1]):
            x = indices[ai]
            if not reach[x] or cont_d[x]:
                continue
            arc_w = weights[ai]
            if d_o[u] + arc_w + d_d[x] > budget:
                continue
            eid = edge_id_of_arc[ai]
            if u < n_net and x < n_net and (eid == o_edge_id or eid == d_edge_id):
                continue
            if pred_d[x] == u or pred_o[u] == x:
                continue
            excess = d_o[u] + arc_w + d_d[x] - d_shortest
            if excess < 0.0:
                excess = 0.0
            q = scale * _decay(decay_curve_id, decay_beta, decay_midpoint, excess)

            if eid >= 0:
                if dir_of_arc[ai] == 0:
                    out_AB[eid] += q
                else:
                    out_BA[eid] += q
            acc_o[u] += q
            acc_d[x] += q

    # ── 5. Origin legs — tree accumulation in DESCENDING d_o ─────────
    # Processing farthest-first guarantees a node's accumulator is final
    # before its flow is pushed onto its predecessor arc.
    for i in range(n_r - 1, -1, -1):
        v = order_o[i]
        f = acc_o[v]
        if f <= 0.0:
            continue
        pv = pred_o[v]
        if pv < 0:
            continue
        ai = _find_arc(indptr, indices, pv, v)
        if ai >= 0:
            eid = edge_id_of_arc[ai]
            if eid >= 0:
                if dir_of_arc[ai] == 0:
                    out_AB[eid] += f
                else:
                    out_BA[eid] += f
        acc_o[pv] += f

    # ── 6. Destination legs — tree accumulation in DESCENDING d_d ────
    for i in range(n_r - 1, -1, -1):
        v = order_d[i]
        f = acc_d[v]
        if f <= 0.0:
            continue
        pv = pred_d[v]
        if pv < 0:
            continue
        ai = _find_arc(indptr, indices, v, pv)
        if ai >= 0:
            eid = edge_id_of_arc[ai]
            if eid >= 0:
                if dir_of_arc[ai] == 0:
                    out_AB[eid] += f
                else:
                    out_BA[eid] += f
        acc_d[pv] += f

    # ── 7. Node flow (network nodes only — explicit n_net check) ─────
    if out_node_flow.shape[0] > 0:
        for i in range(n_r):
            v = reach_nodes[i]
            if v < n_net:
                out_node_flow[v] += acc_o[v] + acc_d[v]

    return acc_d[dest_virtual_node]


# ======================================================================
# AggregateFlow — standalone engine, no dependency on Flow.
# ======================================================================

class AggregateFlow(Base):
    """Via-arc gradient-overlap engine — scalable alternative to
    K-alternatives.

    Root-cause architectural difference from Flow: AggregateFlow adds
    ORIGIN virtual nodes with connector arcs to its own CSR at build
    time (Flow adds them dynamically per-origin during K-alt). This
    makes origins fully symmetric with destinations, so the origin snap
    edge accumulates trip volume via connector traversal exactly the
    way the destination snap edge already does — no kernel special-case
    logic needed for edge attribution.
    """

    edge_flow:    np.ndarray = None
    edge_flow_AB: np.ndarray = None
    edge_flow_BA: np.ndarray = None
    node_flow:    np.ndarray = None

    _digraph: nx.DiGraph = None
    _n_network_nodes: int = 0
    _n_destinations:  int = 0
    _n_origins:       int = 0
    _first_origin_node: int = 0
    _node_xy: np.ndarray = None

    _csr_indptr:    np.ndarray = None
    _csr_indices:   np.ndarray = None
    _csr_weights:   np.ndarray = None
    _csr_edge_id:   np.ndarray = None
    _csr_direction: np.ndarray = None
    _csr_fwd = None
    _csr_rev = None

    def __init__(self, topology: Topology) -> None:
        super().__init__(topology)
        net  = topology.network
        dest = topology.destinations
        self._n_network_nodes = int(net.node_points.shape[0])
        self._n_destinations  = int(len(dest.node_weight))
        self._node_xy         = net.node_points[:, :2].astype(np.float64, copy=False)

    # ──────────────────────────────────────────────────────────────────
    # Settings validation
    # ──────────────────────────────────────────────────────────────────
    def _prepare_params(self, s: Settings) -> dict:
        """Resolve Settings into a flat runtime-params dict.

        Only the fields this engine actually reads are returned — it
        does not enumerate k alternatives, support assigned routing, or
        emit per-route/debug-print records, so those Settings fields
        (and their cross-checks) are Flow's concern, not this engine's.
        """
        ratio        = float(s.flow_detour_ratio)
        buffer       = float(s.flow_detour_buffer)
        mode         = str(s.flow_detour_mode).strip().lower()
        decay        = bool(s.flow_decay)
        decay_curve  = _normalize_method(s.flow_decay_curve)
        decay_method = str(s.flow_decay_method).strip().lower()
        gravity_cap  = float(s.flow_gravity_cap)

        raw_pp = str(s.flow_path_detour_penalty).strip().lower()
        path_penalty = "equal" if raw_pp in ("", "equal", "uniform", "flat") else _normalize_method(raw_pp)

        gravity_midpoint = float(s.gravity_logistic_midpoint)
        route_beta       = float(s.flow_route_enumeration_beta)

        # Midpoint: a number (global, legacy) or "auto" (per-OD:
        # midpoint_od = kappa * that pair's allowed excess budget).
        _mp_raw = s.flow_route_enumeration_logistic_midpoint
        midpoint_auto = isinstance(_mp_raw, str) and _mp_raw.strip().lower() == "auto"
        route_midpoint = 0.0 if midpoint_auto else float(_mp_raw)
        kappa = float(s.flow_route_penalty_midpoint_fraction)

        power_gamma = float(s.flow_detour_power_gamma)
        power_alpha = float(s.flow_detour_power_alpha)

        if midpoint_auto and path_penalty == "logistic":
            self.logger.log(
                "AggregateFlow",
                f"Logistic path penalty midpoint='auto': per-OD midpoint = "
                f"{kappa:g} x (detour budget - shortest cost). Weight "
                f"profile at every trip length: 0.99 at the shortest "
                f"path, 0.5 at the fraction point"
                + (", 0.01 at the budget edge." if abs(kappa - 0.5) < 1e-12
                   else "."), v=1,
            )

        if path_penalty == "exponential" and route_beta <= 0.0:
            self.logger.log(
                "AggregateFlow",
                "WARNING: flow_path_detour_penalty='exponential' but "
                "flow_route_enumeration_beta=0.  Every admissible arc "
                "will share equal weight (decay degenerates to flat).  "
                "Set flow_route_enumeration_beta > 0.", v=1,
            )
        if (path_penalty == "logistic" and not midpoint_auto
                and route_midpoint <= 0.0 and route_beta <= 0.0):
            self.logger.log(
                "AggregateFlow",
                "WARNING: flow_path_detour_penalty='logistic' but "
                "neither flow_route_enumeration_logistic_midpoint nor "
                "flow_route_enumeration_beta is set.  Set the midpoint "
                "to the path cost at which split weight = 0.5 (or "
                "'auto' for per-OD scaling); "
                "k = ln(99)/midpoint is auto-derived.", v=1,
            )

        # Derive effective betas from midpoints (logistic convention:
        # k = ln(99)/midpoint places the 1%/99% endpoints symmetrically).
        gravity_beta_raw = float(s.gravity_beta)
        if decay and decay_method == "closest" and decay_curve == "logistic" and gravity_midpoint > 0.0:
            gravity_beta_effective = s.gravity_decay_constant / gravity_midpoint
            if gravity_beta_raw > 0.0 and abs(gravity_beta_raw - gravity_beta_effective) > 1e-9:
                self.logger.log(
                    "AggregateFlow",
                    f"Logistic decay (closest mode): auto-derived gravity "
                    f"beta = ln(99)/midpoint = {gravity_beta_effective:.6f} "
                    f"(midpoint={gravity_midpoint:.1f}); "
                    f"user-set gravity_beta={gravity_beta_raw:.6f} ignored.", v=1,
                )
        else:
            gravity_beta_effective = gravity_beta_raw

        if path_penalty == "logistic" and route_midpoint > 0.0:
            route_beta_effective = s.gravity_decay_constant / route_midpoint
            if route_beta > 0.0 and abs(route_beta - route_beta_effective) > 1e-9:
                self.logger.log(
                    "AggregateFlow",
                    f"Logistic path penalty: auto-derived route beta = "
                    f"ln(99)/midpoint = {route_beta_effective:.6f} "
                    f"(midpoint={route_midpoint:.1f}); "
                    f"user-set flow_route_enumeration_beta={route_beta:.6f} ignored.", v=1,
                )
        else:
            route_beta_effective = route_beta

        # Topology cross-check: cluster buffer must cover search_radius.
        if self.topology.has_clusters:
            buf = getattr(self.topology, "cluster_buffer_radius", None)
            if buf is not None and buf < float(s.search_radius) - 1e-9:
                raise ValueError(
                    f"Topology clusters were built with buffer={buf}m but "
                    f"settings.search_radius={s.search_radius}m. Rebuild "
                    f"clusters via topology.BuildClusters(n, search_radius)."
                )

        return dict(
            search_radius     = float(s.search_radius),
            beta              = gravity_beta_effective,
            closest_dest      = bool(s.use_nearest_destination),
            ratio             = ratio,
            buffer            = buffer,
            mode              = mode,
            decay             = decay,
            decay_curve       = decay_curve,
            decay_method      = decay_method,
            gravity_cap       = gravity_cap,
            path_penalty      = path_penalty,
            route_beta        = route_beta_effective,
            route_midpoint    = route_midpoint,
            midpoint_auto     = midpoint_auto,
            kappa             = kappa,
            power_gamma       = power_gamma,
            power_alpha       = power_alpha,
            use_o_weights     = bool(s.flow_origin_weights),
            use_d_weights     = bool(s.flow_destination_weights),
            use_turns         = bool(s.turns),
            turn_thresh       = float(s.turn_threshold),
            turn_amt          = float(s.turn_penalty),
            elevation         = bool(s.elevation),
            elevation_penalty = float(s.elevation_penalty),
            compute_node_flow = bool(s.flow_compute_node_flow),
        )

    # ──────────────────────────────────────────────────────────────────
    # Directed-graph build (NetworkX) + CSR build
    # ──────────────────────────────────────────────────────────────────
    @staticmethod
    def _add_directed_connector(G, net_node, virtual_node, weight, edge_id, dir_bit, bidirectional=True):
        if not G.has_edge(net_node, virtual_node):
            G.add_edge(net_node, virtual_node, weight=weight, id=edge_id, dir=dir_bit)
        elif weight < G[net_node][virtual_node]["weight"]:
            G[net_node][virtual_node].update(weight=weight, id=edge_id, dir=dir_bit)
        if bidirectional:
            if not G.has_edge(virtual_node, net_node):
                G.add_edge(virtual_node, net_node, weight=weight, id=edge_id, dir=dir_bit)
            elif weight < G[virtual_node][net_node]["weight"]:
                G[virtual_node][net_node].update(weight=weight, id=edge_id, dir=dir_bit)

    def _build_digraph(self, elevation=False, elevation_penalty=4.0):
        """Network arcs + destination virtual nodes + origin virtual
        nodes, all in one DiGraph. Origins are added AFTER destinations
        so node indices are [0, n_net) network, [n_net, n_net+n_dest)
        destinations, [n_net+n_dest, n_net+n_dest+n_orig) origins."""
        net   = self.topology.network
        dest  = self.topology.destinations
        orig  = self.topology.origins
        n_net  = self._n_network_nodes
        n_dest = self._n_destinations
        has_z    = (net.z is not None) and elevation
        z_values = net.z if has_z else None

        G = nx.DiGraph()
        G.add_nodes_from(range(n_net))

        for i in range(len(net.start_nodes)):
            u = int(net.start_nodes[i])
            v = int(net.end_nodes[i])
            w = float(net.weights[i])
            if has_z:
                dz_uv = max(0.0, float(z_values[v]) - float(z_values[u]))
                dz_vu = max(0.0, float(z_values[u]) - float(z_values[v]))
                w_uv  = w + elevation_penalty * dz_uv
                w_vu  = w + elevation_penalty * dz_vu
            else:
                w_uv = w_vu = w
            if G.has_edge(u, v):
                if w_uv < G[u][v]["weight"]:
                    G[u][v].update(weight=w_uv, id=i, dir=0)
            else:
                G.add_edge(u, v, weight=w_uv, id=i, dir=0)
            if G.has_edge(v, u):
                if w_vu < G[v][u]["weight"]:
                    G[v][u].update(weight=w_vu, id=i, dir=1)
            else:
                G.add_edge(v, u, weight=w_vu, id=i, dir=1)

        # Destination virtual nodes — BIDIRECTIONAL connectors (a trip
        # can approach the destination's snap edge from either endpoint).
        d_corr_start, d_corr_end = self.topology.get_partial_edge_corrections(
            dest, for_origins=False
        )
        for d_pos in range(n_dest):
            d_node  = n_net + d_pos
            d_start = int(dest.edge_start_node[d_pos])
            d_end   = int(dest.edge_end_node[d_pos])
            near_id = int(dest.nearest_edge_id[d_pos])
            w_start = float(dest.weight_to_start[d_pos])
            w_end   = float(dest.weight_to_end[d_pos])
            if d_corr_start is not None:
                w_start += float(d_corr_start[d_pos])
                w_end   += float(d_corr_end[d_pos])
            G.add_node(d_node, node_type="destination", d_pos=d_pos)
            self._add_directed_connector(G, d_start, d_node, w_start, near_id, dir_bit=0)
            if d_end != d_start:
                self._add_directed_connector(G, d_end, d_node, w_end, near_id, dir_bit=1)

        # Origin virtual nodes — UNIDIRECTIONAL connectors (V → o_start,
        # V → o_end) — origin is a source, not a sink, so we only need
        # forward arcs. Unidirectional also prevents a trip from one
        # origin from wandering INTO another origin's virtual node
        # (which would happen with bidirectional=True in a batch where
        # multiple origin virtual nodes coexist in the CSR).
        n_orig = int(len(orig.node_weight))
        self._n_origins         = n_orig
        self._first_origin_node = n_net + n_dest   # index of first V_o

        o_corr_start, o_corr_end = self.topology.get_partial_edge_corrections(
            orig, for_origins=True
        )

        for o_pos in range(n_orig):
            o_node  = self._first_origin_node + o_pos
            o_start = int(orig.edge_start_node[o_pos])
            o_end   = int(orig.edge_end_node[o_pos])
            near_id = int(orig.nearest_edge_id[o_pos])
            w_start = float(orig.weight_to_start[o_pos])
            w_end   = float(orig.weight_to_end[o_pos])
            if o_corr_start is not None:
                w_start += float(o_corr_start[o_pos])
                w_end   += float(o_corr_end[o_pos])
            G.add_node(o_node, node_type="origin", o_pos=o_pos)
            self._add_directed_connector(
                G, o_node, o_start, w_start, near_id, dir_bit=0,
                bidirectional=False,
            )
            if o_end != o_start:
                self._add_directed_connector(
                    G, o_node, o_end, w_end, near_id, dir_bit=1,
                    bidirectional=False,
                )

        self._digraph = G
        self.logger.log(
            "AggregateFlow",
            f"DiGraph: {n_net} net nodes, {n_dest} dest nodes, "
            f"{n_orig} origin nodes, {G.number_of_edges()} arcs.",
            v=1,
        )

    def _build_csr(self):
        """Build the CSR straight from the digraph, sized for network +
        destination + origin nodes together — no borrowed sizing hack
        needed since this engine owns its own digraph/CSR build."""
        n_total = self._n_network_nodes + self._n_destinations + self._n_origins
        indptr, indices, weights, edge_id, direction = (
            _bnumba.build_csr_from_digraph(self._digraph, n_total)
        )
        self._csr_indptr    = indptr
        self._csr_indices   = indices
        self._csr_weights   = weights
        self._csr_edge_id   = edge_id
        self._csr_direction = direction

        # Obstacle penalties compose additively with whatever the
        # digraph already has (custom edge costs, elevation-direction
        # penalties). This is the single point where obstacles enter
        # the aggregate-flow engine.
        if getattr(self.topology, "obstacles", None) is not None:
            p_AB, p_BA = self.topology.get_obstacle_arc_penalties()
            if p_AB is not None:
                edge_valid = self._csr_edge_id >= 0
                ab_mask    = edge_valid & (self._csr_direction == 0)
                ba_mask    = edge_valid & (self._csr_direction == 1)
                self._csr_weights[ab_mask] += p_AB[
                    self._csr_edge_id[ab_mask].astype(np.int64)
                ]
                self._csr_weights[ba_mask] += p_BA[
                    self._csr_edge_id[ba_mask].astype(np.int64)
                ]
                if self.logger is not None:
                    self.logger.log(
                        "AggregateFlow",
                        f"Applied obstacle penalties to CSR: "
                        f"AB Σ={p_AB.sum():.2f}, BA Σ={p_BA.sum():.2f} "
                        f"across {int(edge_valid.sum())} arcs.", v=1,
                    )

        self._csr_fwd = _scipy_csr(
            (self._csr_weights, indices, indptr.astype(np.int64)),
            shape=(n_total, n_total),
        )
        self._csr_rev = self._csr_fwd.T.tocsr()

    def Centrality(self, settings) -> None:
        """Compute per-edge aggregate flow. Populates self.edge_flow*."""
        ns = self._prepare_params(settings)

        self._assigned_stats      = {"no_match": 0, "unreachable": 0}
        self._assigned_stats_lock = threading.Lock()
        self._origin_tracking_records: list = []
        # Origin-edge tracking (settings.flow_track_origin_edges): edge ids
        # resolved by Topology.AddNetwork; None = off.
        self._track_edges = getattr(self.topology.network, "tracked_edge_ids", None)
        self.origin_edge_flow = None
        # Access elasticity (flow_decay_method="gravity_power"); None = off.
        self._access_power = (
            AccessPower(settings, len(self.topology.origins.node_weight))
            if ns["decay"] and ns["decay_method"] == "gravity_power" else None
        )
        self.origin_gravity = None
        self.resolved_gravity_reference = None

        self.logger.log(
            "AggregateFlow",
            f"Centrality run (aggregate_flow, via-arc model): "
            f"search_radius={ns['search_radius']}, "
            f"detour_mode={ns['mode']}, "
            + (f"gamma={ns['power_gamma']}, alpha={ns['power_alpha']}, "
               if ns['mode'] == "power"
               else f"ratio={ns['ratio']}, buffer={ns['buffer']}, ")
            + f"decay={ns['decay']}"
            + (f" (method={ns['decay_method']}, curve={ns['decay_curve']})"
               if ns['decay'] else "")
            + f", path_penalty={ns['path_penalty']}"
            + (f" (midpoint=auto, kappa={ns['kappa']:g})"
               if ns['midpoint_auto'] and ns['path_penalty'] == "logistic"
               else "")
            + f", turns={ns['use_turns']}",
            v=1,
        )

        # Route-alternatives output is a k_alternatives capability — this
        # engine computes aggregate flow without enumerating routes.
        if settings.flow_output_routes:
            self.logger.log(
                "AggregateFlow",
                "WARNING: flow_output_routes=True is ignored — the "
                "aggregate_flow engine does not enumerate individual "
                "routes. Set flow_engine='k_alternatives' to generate "
                "route alternatives.", v=1,
            )

        # Warn when the settings produce a UNIFORM spread (equal weight
        # on every admissible arc) — the shortest path gets no preference
        # and flow diffuses evenly across the whole envelope. For
        # shortest-route concentration set
        #   flow_path_detour_penalty = "exponential"  (or "logistic")
        #   flow_route_enumeration_beta = 0.05        (higher = sharper)
        if ns["path_penalty"] == "equal":
            self.logger.log(
                "AggregateFlow",
                "WARNING: flow_path_detour_penalty='equal' — every "
                "admissible arc gets equal weight, so flow will diffuse "
                "uniformly across the gradient envelope. For "
                "shortest-route concentration set "
                "flow_path_detour_penalty='exponential' and "
                "flow_route_enumeration_beta > 0 (e.g. 0.05).", v=1,
            )
        elif ns["path_penalty"] == "exponential" and float(ns["route_beta"]) <= 0.0:
            self.logger.log(
                "AggregateFlow",
                "WARNING: flow_path_detour_penalty='exponential' but "
                "flow_route_enumeration_beta<=0 — decay degenerates to "
                "uniform. Set flow_route_enumeration_beta > 0 (e.g. 0.05) "
                "for shortest-route preference.", v=1,
            )

        self._build_digraph(
            elevation=ns["elevation"],
            elevation_penalty=ns["elevation_penalty"],
        )

        t_csr = time.perf_counter()
        self._build_csr()
        self.logger.log(
            "AggregateFlow",
            f"CSR build: {time.perf_counter()-t_csr:.2f}s "
            f"(n_arcs={int(len(self._csr_indices))})", v=1,
        )

        # Result buffers.
        n_edges = int(len(self.topology.network.geometry))
        n_net   = self._n_network_nodes
        self.edge_flow_AB = np.zeros(n_edges, dtype=np.float64)
        self.edge_flow_BA = np.zeros(n_edges, dtype=np.float64)
        if ns["compute_node_flow"]:
            self.node_flow = np.zeros(n_net, dtype=np.float64)
        else:
            self.node_flow = None

        # Not used by aggregate_flow but referenced by ExportFlowResult.
        self._elastic_knn      = None
        self._elastic_factors  = None

        if ns["use_turns"]:
            # ---- TURN-AWARE PATH (line graph / arc states) -----------
            # Completely separate from the turns=False pipeline below:
            # nothing in the node-graph path is touched by this branch.
            t_lg = time.perf_counter()
            self._build_line_graph_turns(ns)
            self.logger.log(
                "AggregateFlow",
                f"Line graph (turn-aware): {self._lg_n_states:,} states, "
                f"{int(self._lg_indices.shape[0]):,} transitions, "
                f"built in {time.perf_counter()-t_lg:.2f}s "
                f"(threshold={ns['turn_thresh']:.0f} deg, "
                f"penalty={ns['turn_amt']:.1f}).",
                v=1,
            )

            t_bwd = time.perf_counter()
            dest_grad_sparse = self._precompute_dest_gradients_turns(ns)
            self.logger.log(
                "AggregateFlow",
                f"Backward gradients (turn-aware): {self._n_destinations} "
                f"destinations in {time.perf_counter()-t_bwd:.2f}s "
                f"(limit={self._gradient_limit(ns):.0f}).",
                v=1,
            )

            self._run_origin_loop(self._process_origins_aggregate_turns,
                                  dest_grad_sparse, ns)
        else:
            # ---- NODE-GRAPH PATH (unchanged) -------------------------
            # Precompute backward Dijkstras (distances + predecessor
            # trees) from destination virtual nodes.
            t_bwd = time.perf_counter()
            dest_grad_sparse = self._precompute_dest_gradients(ns)
            self.logger.log(
                "AggregateFlow",
                f"Backward gradients: {self._n_destinations} destinations "
                f"in {time.perf_counter()-t_bwd:.2f}s "
                f"(limit={self._gradient_limit(ns):.0f}).",
                v=1,
            )

            # Origin loop.
            self._run_origin_loop(self._process_origins_aggregate,
                                  dest_grad_sparse, ns)

        # Assemble undirected edge_flow.
        self.edge_flow = self.edge_flow_AB + self.edge_flow_BA
        self.has_flow_results = True

        # Observer counters report their edge's final flow.
        self._accumulate_observer_flows(self.edge_flow_AB, self.edge_flow_BA)

        self.logger.log(
            "AggregateFlow",
            f"Done — max={self.edge_flow.max():.4f}, "
            f"mean={self.edge_flow.mean():.4f}, "
            f"nonzero={int(np.count_nonzero(self.edge_flow))}",
            v=1,
        )

    def _run_origin_loop(self, process, dest_grad_sparse, ns) -> None:
        """Run the origin loop. With flow_decay_method="gravity_power" also
        resolve the reference gravity and apply it to every flow output
        (see _access_power.py)."""
        power = self._access_power
        if power is None:
            process(dest_grad_sparse, ns)
            return

        weights = self.topology.origins.node_weight
        if power.needs_collect_pass:
            power.collect_only = True
            process(dest_grad_sparse, ns)
            power.resolve(weights, ns["use_o_weights"], self.logger, "AggregateFlow")
            power.use_reference_in_loop()

        process(dest_grad_sparse, ns)
        power.resolve(weights, ns["use_o_weights"], self.logger, "AggregateFlow")

        scale = power.end_scale
        if scale != 1.0:
            self.edge_flow_AB *= scale
            self.edge_flow_BA *= scale
            if self.node_flow is not None:
                self.node_flow *= scale
            if self.origin_edge_flow is not None:
                self.origin_edge_flow["flow"] *= scale
        self.origin_gravity = power.gravity
        self.resolved_gravity_reference = power.reference

    def _collect_origin_edge_flow(self, track_rec) -> None:
        """Merge the per-thread origin-edge records into self.origin_edge_flow
        (DataFrame origin_idx, edge_id, flow; sorted by origin, edge)."""
        if self._track_edges is None:
            self.origin_edge_flow = None
            return

        def _cat(i, dtype):
            parts = [a for rec in track_rec for a in rec[i]]
            return np.concatenate(parts) if parts else np.zeros(0, dtype=dtype)

        o = _cat(0, np.int32)
        e = _cat(1, np.int32)
        f = _cat(2, np.float64)
        order = np.lexsort((e, o))
        self.origin_edge_flow = pd.DataFrame(
            {"origin_idx": o[order], "edge_id": e[order], "flow": f[order]})
        self.logger.log(
            "AggregateFlow",
            f"Origin-edge tracking: {len(o):,} (origin, edge) records from "
            f"{np.unique(o).size:,} origins on {np.unique(e).size:,} of "
            f"{len(self._track_edges):,} tracked edges.", v=1,
        )

    def _accumulate_observer_flows(self, bw_AB, bw_BA) -> None:
        """Observer point flow accumulation.

        Observer flows are derived directly from the final edge_flow
        arrays: an observer on edge e simply *reports* the existing
        flow on that edge. No per-path walking needed.
        """
        self.observer_flow_AB    = None
        self.observer_flow_BA    = None
        self.observer_flow_total = None
        obs = getattr(self.topology, "observer_points", None)
        if obs is None or len(obs.geometry) == 0:
            return
        n_obs = int(len(obs.geometry))
        self.observer_flow_AB    = np.zeros(n_obs, dtype=np.float64)
        self.observer_flow_BA    = np.zeros(n_obs, dtype=np.float64)
        self.observer_flow_total = np.zeros(n_obs, dtype=np.float64)
        if getattr(obs, "snap_to", "edge") == "edge":
            edge_ids = obs.nearest_edge_id.astype(np.int64)
            self.observer_flow_AB[:]    = bw_AB[edge_ids]
            self.observer_flow_BA[:]    = bw_BA[edge_ids]
            self.observer_flow_total[:] = self.observer_flow_AB + self.observer_flow_BA
        else:  # snap_to == "node"
            # For a node-snapped observer, flow_total = sum over edges
            # incident to the node of (bw_AB[e] if end==node else 0) +
            # (bw_BA[e] if start==node else 0). This is "incoming flow",
            # which equals "outgoing flow" for any closed routing.
            # flow_AB/BA are not well-defined at a node (multiple
            # incident edges) — leave as NaN.
            start_nodes = self.topology.network.start_nodes.astype(np.int64)
            end_nodes   = self.topology.network.end_nodes.astype(np.int64)
            snapped     = obs.snapped_node_id.astype(np.int64)
            for i in range(n_obs):
                n = int(snapped[i])
                incoming_ab = bw_AB[end_nodes == n].sum()
                incoming_ba = bw_BA[start_nodes == n].sum()
                self.observer_flow_total[i] = float(incoming_ab + incoming_ba)
            self.observer_flow_AB[:] = np.nan
            self.observer_flow_BA[:] = np.nan
        self.logger.log(
            "AggregateFlow",
            f"Observer points: {n_obs} counters "
            f"({obs.snap_to}-snapped); "
            f"total flow Σ={self.observer_flow_total.sum():.2f}, "
            f"max={self.observer_flow_total.max():.4f}.", v=1,
        )

    # ------------------------------------------------------------------
    # Gradient computation.
    # ------------------------------------------------------------------
    @staticmethod
    def _gradient_limit_for(ns) -> float:
        """Dijkstra expansion limit covering the largest possible
        envelope: cutoff(search_radius). Nodes beyond it can never be
        inside any OD's budget, so the bound is exact and preserves
        state-wide scaling."""
        return float(_cutoff_for_shortest(
            float(ns["search_radius"]), ns["mode"],
            float(ns["ratio"]), float(ns["buffer"]),
            float(ns["power_gamma"]), float(ns["power_alpha"]),
        ))

    def _gradient_limit(self, ns) -> float:
        return self._gradient_limit_for(ns)

    def _precompute_dest_gradients(self, ns):
        """Bounded backward Dijkstra from every destination virtual node.

        Returns a SPARSE gradient structure (indptr, nodes, dist, pred):
        destination d's finite gradient entries live in the slice
        [indptr[d], indptr[d+1]) of the parallel arrays nodes / dist /
        pred.  Dense per-destination arrays (n_dests × n_csr_nodes)
        are prohibitive at state scale — 43k destinations over ~1M CSR
        nodes would need hundreds of GB — while each bounded gradient
        only touches the nodes within the gradient limit (typically a
        few hundred to a few thousand).  The origin loop scatters each
        gradient into a reusable dense buffer per OD evaluation.
        """
        n_net    = self._n_network_nodes
        n_dest   = self._n_destinations
        n_total  = self._csr_indptr.shape[0] - 1
        limit    = self._gradient_limit(ns)
        dest_nodes = np.arange(n_net, n_net + n_dest, dtype=np.int64)

        # Chunked scipy calls bound the dense intermediate to ~0.8 GB.
        chunk = max(1, int(1e8 // max(n_total, 1)))
        idx_parts, dist_parts, pred_parts = [], [], []
        counts = np.zeros(n_dest, dtype=np.int64)
        for s in range(0, n_dest, chunk):
            e = min(s + chunk, n_dest)
            # self._build_csr stashes the reverse CSR at self._csr_rev.
            dist, preds = _scipy_dijkstra(
                self._csr_rev, directed=True,
                indices=dest_nodes[s:e],
                limit=limit,
                return_predecessors=True,
            )
            if dist.ndim == 1:
                dist, preds = dist[None, :], preds[None, :]
            finite = np.isfinite(dist)
            for k in range(e - s):
                cols = np.where(finite[k])[0]
                counts[s + k] = cols.shape[0]
                idx_parts.append(cols.astype(np.int64))
                dist_parts.append(dist[k, cols].astype(np.float64))
                pred_parts.append(preds[k, cols].astype(np.int32))
        indptr = np.zeros(n_dest + 1, dtype=np.int64)
        np.cumsum(counts, out=indptr[1:])
        nodes = np.concatenate(idx_parts) if idx_parts else np.zeros(0, np.int64)
        dist  = np.concatenate(dist_parts) if dist_parts else np.zeros(0, np.float64)
        pred  = np.concatenate(pred_parts) if pred_parts else np.zeros(0, np.int32)
        self.logger.log(
            "AggregateFlow",
            f"Gradient storage: {nodes.shape[0]:,} finite entries "
            f"(~{nodes.shape[0]*20/1e6:.0f} MB sparse vs "
            f"~{n_dest*n_total*12/1e9:.1f} GB dense).",
            v=2,
        )
        return indptr, nodes, dist, pred

    # ------------------------------------------------------------------
    # Origin driver.
    # ------------------------------------------------------------------
    def _process_origins_aggregate(self, dest_grad_sparse, ns) -> None:
        """Loop over origins; per-OD run the via-arc loading kernel."""
        g_indptr, g_nodes, g_dist, g_pred = dest_grad_sparse
        n_total_nodes = self._csr_indptr.shape[0] - 1
        n_net       = self._n_network_nodes
        n_dest      = self._n_destinations
        origins     = self.topology.origins
        dest        = self.topology.destinations
        n_origins   = int(len(origins.node_weight))

        # Decay-curve id for the via-arc weighting.
        curve_name = ns["path_penalty"]
        if curve_name == "equal":
            decay_curve_id = _DECAY_EQUAL
        elif curve_name == "exponential":
            decay_curve_id = _DECAY_EXPONENTIAL
        else:
            decay_curve_id = _DECAY_LOGISTIC
        decay_beta     = float(ns["route_beta"])
        decay_midpoint = float(ns["route_midpoint"]) if ns["route_midpoint"] > 0 else 200.0
        midpoint_auto  = bool(ns["midpoint_auto"]) and decay_curve_id == _DECAY_LOGISTIC
        kappa          = float(ns["kappa"])
        power_gamma    = float(ns["power_gamma"])
        power_alpha    = float(ns["power_alpha"])

        # Trip-generation params.
        radius            = float(ns["search_radius"])
        gravity_beta      = float(ns["beta"])
        use_nearest       = bool(ns["closest_dest"])
        decay_on          = bool(ns["decay"])
        decay_curve_dcy   = ns["decay_curve"]
        use_o_weights     = bool(ns["use_o_weights"])
        use_d_weights     = bool(ns["use_d_weights"])
        dest_weights      = np.asarray(dest.node_weight, dtype=np.float64)
        dest_node_ids     = np.arange(n_net, n_net + n_dest, dtype=np.int64)
        dest_edge_ids     = np.asarray(dest.nearest_edge_id, dtype=np.int64)

        mode   = ns["mode"]
        ratio  = float(ns["ratio"])
        buffer = float(ns["buffer"])
        grad_limit = self._gradient_limit(ns)

        # Threading configuration.  self.num_threads is inherited from
        # Base and initialised from topology.num_threads (defaults to
        # cpu_count-1 there).  No Settings field needed — parallelism
        # is a per-Topology capability, not a per-analysis choice.
        n_threads = max(1, int(self.num_threads))
        n_edges   = self.edge_flow_AB.shape[0]

        # Per-thread local output buffers.  We accumulate into these to
        # avoid contention on the shared self.edge_flow_AB/BA/node arrays;
        # a single-threaded reduction at the end sums the per-thread
        # partials into the final result.  Static striped work assignment
        # (thread i handles origins [i, i+N, i+2N, …]) makes the run
        # deterministic across invocations.
        local_AB   = [np.zeros(n_edges, dtype=np.float64) for _ in range(n_threads)]
        local_BA   = [np.zeros(n_edges, dtype=np.float64) for _ in range(n_threads)]
        if self.node_flow is not None:
            local_node = [np.zeros(n_net, dtype=np.float64) for _ in range(n_threads)]
        else:
            _empty_node = np.zeros(0, dtype=np.float64)
            local_node  = [_empty_node] * n_threads
        local_n_gap    = [0]   * n_threads
        local_worst    = [0.0] * n_threads
        # Origin-edge tracking: per-thread (origin, edge, flow) record lists.
        track_E   = self._track_edges
        track_rec = [([], [], []) for _ in range(n_threads)]
        # Access elasticity: the collecting pass reads distances only.
        power   = self._access_power
        collect = power is not None and power.collect_only
        d_range = range(0) if collect else range(n_dest)
        if collect:
            track_E = None

        # Progress tracking (~100 log lines over the run, thread-safe).
        progress_lock = threading.Lock()
        n_done        = [0]                          # boxed for closure
        log_every     = max(1, n_origins // 100)

        def _process_stripe(slot: int) -> None:
            """Process origins assigned to this thread via static striping."""
            buf_AB   = local_AB[slot]
            buf_BA   = local_BA[slot]
            buf_node = local_node[slot]
            # Reusable dense views of the sparse destination gradients:
            # scatter before each kernel call, reset after. Two arrays
            # per thread (~12 bytes x n_csr_nodes) instead of dense
            # per-destination storage.
            dd_buf = np.full(n_total_nodes, np.inf, dtype=np.float64)
            pd_buf = np.full(n_total_nodes, -9999, dtype=np.int32)
            trk_o, trk_e, trk_f = track_rec[slot]

            for o_pos in range(slot, n_origins, n_threads):
                # Origin-edge tracking: this thread's totals on the tracked
                # edges before routing o_pos; the difference afterwards is
                # exactly o_pos's flow (nothing else writes these buffers).
                if track_E is not None:
                    trk_before = buf_AB[track_E] + buf_BA[track_E]
                o_weight = float(origins.node_weight[o_pos])
                if use_o_weights and o_weight == 0.0:
                    # Empty-weight origin — still counts as processed for
                    # progress bookkeeping.
                    pass
                else:
                    if not use_o_weights:
                        o_weight = 1.0

                    # Origin virtual node index (added to CSR by
                    # _build_digraph) and the origin snap edge id.
                    origin_virtual = self._first_origin_node + o_pos
                    o_edge_id      = int(origins.nearest_edge_id[o_pos])

                    # Forward Dijkstra from the origin virtual node
                    # (single source, bounded by the gradient limit)
                    # with predecessors.  scipy_dijkstra releases the
                    # GIL for its native inner loop, so threading here
                    # scales across cores.
                    d_o, pred_o = _scipy_dijkstra(
                        self._csr_fwd, directed=True,
                        indices=origin_virtual, limit=grad_limit,
                        return_predecessors=True,
                    )

                    d_shortest_arr = d_o[dest_node_ids]

                    trip_vols = _compute_trip_volumes(
                        o_weight, dest_weights, d_shortest_arr,
                        radius, gravity_beta, decay_on, decay_curve_dcy,
                        use_nearest, use_d_weights,
                        ns["decay_method"], float(ns["gravity_cap"]),
                        power, o_pos,
                    )

                    for d_idx in d_range:
                        d_shortest = float(d_shortest_arr[d_idx])
                        trip_vol   = float(trip_vols[d_idx])
                        if trip_vol <= 0.0 or not np.isfinite(d_shortest):
                            continue
                        if d_shortest > radius:
                            continue

                        budget = float(_cutoff_for_shortest(
                            d_shortest, mode, ratio, buffer,
                            power_gamma, power_alpha,
                        ))

                        # Per-OD logistic midpoint ("auto"): a fixed
                        # fraction of this pair's own excess budget, so
                        # the weight profile is scale-free across trip
                        # lengths.
                        if midpoint_auto:
                            mp_od = kappa * max(budget - d_shortest, 0.0)
                            if mp_od < 1e-9:
                                mp_od = 1e-9
                        else:
                            mp_od = decay_midpoint

                        # Scatter this destination's sparse gradient into
                        # the reusable dense buffers for the kernel.
                        s0, s1 = g_indptr[d_idx], g_indptr[d_idx + 1]
                        cols = g_nodes[s0:s1]
                        dd_buf[cols] = g_dist[s0:s1]
                        pd_buf[cols] = g_pred[s0:s1]

                        delivered = _accumulate_od_flow(
                            self._csr_indptr, self._csr_indices, self._csr_weights,
                            self._csr_edge_id, self._csr_direction,
                            d_o, dd_buf, pred_o, pd_buf,
                            origin_virtual, int(dest_node_ids[d_idx]),
                            o_edge_id, int(dest_edge_ids[d_idx]),
                            d_shortest, budget,
                            decay_curve_id, decay_beta, mp_od,
                            trip_vol,
                            n_net,
                            buf_AB, buf_BA, buf_node,
                        )

                        # Reset only the touched entries.
                        dd_buf[cols] = np.inf
                        pd_buf[cols] = -9999

                        gap = abs(delivered - trip_vol)
                        if gap > 1e-6 * max(1.0, trip_vol):
                            local_n_gap[slot] += 1
                            if gap > local_worst[slot]:
                                local_worst[slot] = gap

                if track_E is not None:
                    _record_origin_edges(o_pos, track_E, buf_AB, buf_BA,
                                         trk_before, trk_o, trk_e, trk_f)

                # Progress update — cheap counter increment under lock,
                # periodic log line with rate + ETA.
                with progress_lock:
                    n_done[0] += 1
                    done = n_done[0]
                    if done % log_every == 0 or done == n_origins:
                        elapsed = time.perf_counter() - t_loop
                        rate    = done / elapsed if elapsed > 0 else 0.0
                        eta_min = (n_origins - done) / rate / 60.0 if rate > 0 else 0.0
                        self.logger.log(
                            "AggregateFlow",
                            f"  origin {done:,}/{n_origins:,} "
                            f"({100.0*done/n_origins:.1f}%, "
                            f"{rate:.0f}/s, ETA {eta_min:.1f} min)",
                            v=1,
                        )

        self.logger.log(
            "AggregateFlow",
            f"Origin loop: {n_origins:,} origins across {n_threads} thread(s) "
            f"(static striped assignment).", v=1,
        )
        t_loop = time.perf_counter()
        if n_threads == 1:
            # Fast-path — avoid thread-pool spawn overhead for tiny runs.
            _process_stripe(0)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_threads) as pool:
                futures = [pool.submit(_process_stripe, slot)
                           for slot in range(n_threads)]
                # .result() re-raises any exception from the worker.
                for f in concurrent.futures.as_completed(futures):
                    f.result()

        # Reduce per-thread partials into the shared result arrays.
        for slot in range(n_threads):
            self.edge_flow_AB += local_AB[slot]
            self.edge_flow_BA += local_BA[slot]
            if self.node_flow is not None:
                self.node_flow += local_node[slot]
        if not collect:
            self._collect_origin_edge_flow(track_rec)

        n_gap     = sum(local_n_gap)
        worst_gap = max(local_worst) if local_worst else 0.0

        self.logger.log(
            "AggregateFlow",
            f"Origin loop: {n_origins:,} origins in "
            f"{time.perf_counter()-t_loop:.2f}s ({n_threads} thread(s)).",
            v=1,
        )
        if n_gap > 0:
            self.logger.log(
                "AggregateFlow",
                f"WARNING: {n_gap} OD pair(s) delivered less than their "
                f"trip volume (worst gap={worst_gap:.6f}). Rerun with "
                f"verbosity 2 for per-OD detail.",
                v=1,
            )


    # ------------------------------------------------------------------
    # Turn-aware pipeline methods (see module-level section below for
    # the model description). Only reached when settings.turns is True.
    # ------------------------------------------------------------------
    def _build_line_graph_turns(self, ns) -> None:
        """Build the line-graph CSR (forward + reversed) and the
        per-state attribute arrays used by the turn-aware kernel."""
        n_net  = self._n_network_nodes
        n_dest = self._n_destinations
        n_orig = self._n_origins
        n_arcs = int(self._csr_indices.shape[0])

        (lg_indptr, lg_indices, lg_w, arc_source) = _build_line_csr_turns(
            self._csr_indptr.astype(np.int64),
            self._csr_indices.astype(np.int32),
            self._csr_weights.astype(np.float64),
            self._csr_edge_id.astype(np.int64),
            n_net, n_dest, n_orig,
            np.ascontiguousarray(self._node_xy, dtype=np.float64),
            float(ns["turn_thresh"]), float(ns["turn_amt"]),
        )
        n_states = n_arcs + n_orig + n_dest

        # Per-state attributes: arc states inherit the node-CSR arrays;
        # synthetic origin/destination states carry sentinel values.
        pad_i64 = np.full(n_orig + n_dest, -1, dtype=np.int64)
        pad_i32 = np.full(n_orig + n_dest, -1, dtype=np.int32)
        self._lg_st_eid  = np.concatenate(
            [self._csr_edge_id.astype(np.int64), pad_i64])
        self._lg_st_dir  = np.concatenate(
            [self._csr_direction.astype(np.int32), pad_i32])
        self._lg_st_head = np.concatenate(
            [self._csr_indices.astype(np.int32), pad_i32])
        is_net = ((arc_source < n_net)
                  & (self._csr_indices.astype(np.int32) < n_net))
        self._lg_st_is_net = np.concatenate(
            [is_net, np.zeros(n_orig + n_dest, dtype=bool)])
        self._lg_st_src = np.concatenate([arc_source, pad_i32])

        self._lg_n_arcs   = n_arcs
        self._lg_n_states = n_states
        self._lg_o_states = n_arcs + np.arange(n_orig, dtype=np.int64)
        self._lg_d_states = (n_arcs + n_orig
                             + np.arange(n_dest, dtype=np.int64))
        self._lg_indptr   = lg_indptr
        self._lg_indices  = lg_indices
        self._lg_weights  = lg_w
        self._lg_fwd = _scipy_csr(
            (lg_w, lg_indices, lg_indptr),
            shape=(n_states, n_states),
        )
        self._lg_rev = self._lg_fwd.T.tocsr()

    def _precompute_dest_gradients_turns(self, ns):
        """Bounded backward Dijkstra from every destination STATE on the
        reversed line graph. Same sparse (indptr, states, dist, pred)
        layout and chunking strategy as the node-graph version."""
        n_dest   = self._n_destinations
        n_states = self._lg_n_states
        limit    = self._gradient_limit(ns)
        d_states = self._lg_d_states

        chunk = max(1, int(1e8 // max(n_states, 1)))
        idx_parts, dist_parts, pred_parts = [], [], []
        counts = np.zeros(n_dest, dtype=np.int64)
        for s in range(0, n_dest, chunk):
            e = min(s + chunk, n_dest)
            dist, preds = _scipy_dijkstra(
                self._lg_rev, directed=True,
                indices=d_states[s:e],
                limit=limit,
                return_predecessors=True,
            )
            if dist.ndim == 1:
                dist, preds = dist[None, :], preds[None, :]
            finite = np.isfinite(dist)
            for k in range(e - s):
                cols = np.where(finite[k])[0]
                counts[s + k] = cols.shape[0]
                idx_parts.append(cols.astype(np.int64))
                dist_parts.append(dist[k, cols].astype(np.float64))
                pred_parts.append(preds[k, cols].astype(np.int32))
        indptr = np.zeros(n_dest + 1, dtype=np.int64)
        np.cumsum(counts, out=indptr[1:])
        nodes = np.concatenate(idx_parts) if idx_parts else np.zeros(0, np.int64)
        dist  = np.concatenate(dist_parts) if dist_parts else np.zeros(0, np.float64)
        pred  = np.concatenate(pred_parts) if pred_parts else np.zeros(0, np.int32)
        self.logger.log(
            "AggregateFlow",
            f"Gradient storage (turn-aware): {nodes.shape[0]:,} finite "
            f"entries (~{nodes.shape[0]*20/1e6:.0f} MB sparse).",
            v=2,
        )
        return indptr, nodes, dist, pred

    def _process_origins_aggregate_turns(self, dest_grad_sparse, ns) -> None:
        """Origin loop for the turn-aware pipeline. Structure mirrors
        ``_process_origins_aggregate``; only the search space (line
        graph) and the kernel differ."""
        g_indptr, g_nodes, g_dist, g_pred = dest_grad_sparse
        n_states  = self._lg_n_states
        n_net     = self._n_network_nodes
        n_dest    = self._n_destinations
        origins   = self.topology.origins
        dest      = self.topology.destinations
        n_origins = int(len(origins.node_weight))

        curve_name = ns["path_penalty"]
        if curve_name == "equal":
            decay_curve_id = _DECAY_EQUAL
        elif curve_name == "exponential":
            decay_curve_id = _DECAY_EXPONENTIAL
        else:
            decay_curve_id = _DECAY_LOGISTIC
        decay_beta     = float(ns["route_beta"])
        decay_midpoint = float(ns["route_midpoint"]) if ns["route_midpoint"] > 0 else 200.0
        midpoint_auto  = bool(ns["midpoint_auto"]) and decay_curve_id == _DECAY_LOGISTIC
        kappa          = float(ns["kappa"])
        power_gamma    = float(ns["power_gamma"])
        power_alpha    = float(ns["power_alpha"])

        radius            = float(ns["search_radius"])
        gravity_beta      = float(ns["beta"])
        use_nearest       = bool(ns["closest_dest"])
        decay_on          = bool(ns["decay"])
        decay_curve_dcy   = ns["decay_curve"]
        use_o_weights     = bool(ns["use_o_weights"])
        use_d_weights     = bool(ns["use_d_weights"])
        dest_weights      = np.asarray(dest.node_weight, dtype=np.float64)
        dest_edge_ids     = np.asarray(dest.nearest_edge_id, dtype=np.int64)
        d_states          = self._lg_d_states

        mode   = ns["mode"]
        ratio  = float(ns["ratio"])
        buffer = float(ns["buffer"])
        grad_limit = self._gradient_limit(ns)

        st_eid    = self._lg_st_eid
        st_dir    = self._lg_st_dir
        st_head   = self._lg_st_head
        st_is_net = self._lg_st_is_net
        st_src    = self._lg_st_src

        n_threads = max(1, int(self.num_threads))
        n_edges   = self.edge_flow_AB.shape[0]

        local_AB = [np.zeros(n_edges, dtype=np.float64) for _ in range(n_threads)]
        local_BA = [np.zeros(n_edges, dtype=np.float64) for _ in range(n_threads)]
        if self.node_flow is not None:
            local_node = [np.zeros(n_net, dtype=np.float64) for _ in range(n_threads)]
        else:
            _empty_node = np.zeros(0, dtype=np.float64)
            local_node  = [_empty_node] * n_threads
        local_n_gap = [0]   * n_threads
        local_worst = [0.0] * n_threads
        track_E   = self._track_edges
        track_rec = [([], [], []) for _ in range(n_threads)]
        # Access elasticity: the collecting pass reads distances only.
        power   = self._access_power
        collect = power is not None and power.collect_only
        d_range = range(0) if collect else range(n_dest)
        if collect:
            track_E = None

        progress_lock = threading.Lock()
        n_done        = [0]
        log_every     = max(1, n_origins // 100)

        def _process_stripe(slot: int) -> None:
            buf_AB   = local_AB[slot]
            buf_BA   = local_BA[slot]
            buf_node = local_node[slot]
            dd_buf = np.full(n_states, np.inf, dtype=np.float64)
            pd_buf = np.full(n_states, -9999, dtype=np.int32)
            trk_o, trk_e, trk_f = track_rec[slot]

            for o_pos in range(slot, n_origins, n_threads):
                if track_E is not None:
                    trk_before = buf_AB[track_E] + buf_BA[track_E]
                o_weight = float(origins.node_weight[o_pos])
                if use_o_weights and o_weight == 0.0:
                    pass
                else:
                    if not use_o_weights:
                        o_weight = 1.0

                    o_state   = int(self._lg_o_states[o_pos])
                    o_edge_id = int(origins.nearest_edge_id[o_pos])

                    d_o, pred_o = _scipy_dijkstra(
                        self._lg_fwd, directed=True,
                        indices=o_state, limit=grad_limit,
                        return_predecessors=True,
                    )

                    d_shortest_arr = d_o[d_states]

                    trip_vols = _compute_trip_volumes(
                        o_weight, dest_weights, d_shortest_arr,
                        radius, gravity_beta, decay_on, decay_curve_dcy,
                        use_nearest, use_d_weights,
                        ns["decay_method"], float(ns["gravity_cap"]),
                        power, o_pos,
                    )

                    for d_idx in d_range:
                        d_shortest = float(d_shortest_arr[d_idx])
                        trip_vol   = float(trip_vols[d_idx])
                        if trip_vol <= 0.0 or not np.isfinite(d_shortest):
                            continue
                        if d_shortest > radius:
                            continue

                        budget = float(_cutoff_for_shortest(
                            d_shortest, mode, ratio, buffer,
                            power_gamma, power_alpha,
                        ))

                        if midpoint_auto:
                            mp_od = kappa * max(budget - d_shortest, 0.0)
                            if mp_od < 1e-9:
                                mp_od = 1e-9
                        else:
                            mp_od = decay_midpoint

                        s0, s1 = g_indptr[d_idx], g_indptr[d_idx + 1]
                        cols = g_nodes[s0:s1]
                        dd_buf[cols] = g_dist[s0:s1]
                        pd_buf[cols] = g_pred[s0:s1]

                        delivered = _accumulate_od_flow_turns(
                            st_eid, st_dir, st_head, st_is_net, st_src,
                            d_o, dd_buf, pred_o, pd_buf,
                            o_state, int(d_states[d_idx]),
                            n_net + d_idx,
                            o_edge_id, int(dest_edge_ids[d_idx]),
                            d_shortest, budget,
                            decay_curve_id, decay_beta, mp_od,
                            trip_vol,
                            n_net,
                            buf_AB, buf_BA, buf_node,
                        )

                        dd_buf[cols] = np.inf
                        pd_buf[cols] = -9999

                        gap = abs(delivered - trip_vol)
                        if gap > 1e-6 * max(1.0, trip_vol):
                            local_n_gap[slot] += 1
                            if gap > local_worst[slot]:
                                local_worst[slot] = gap

                if track_E is not None:
                    _record_origin_edges(o_pos, track_E, buf_AB, buf_BA,
                                         trk_before, trk_o, trk_e, trk_f)

                with progress_lock:
                    n_done[0] += 1
                    done = n_done[0]
                    if done % log_every == 0 or done == n_origins:
                        elapsed = time.perf_counter() - t_loop
                        rate    = done / elapsed if elapsed > 0 else 0.0
                        eta_min = (n_origins - done) / rate / 60.0 if rate > 0 else 0.0
                        self.logger.log(
                            "AggregateFlow",
                            f"  origin {done:,}/{n_origins:,} "
                            f"({100.0*done/n_origins:.1f}%, "
                            f"{rate:.0f}/s, ETA {eta_min:.1f} min) [turns]",
                            v=1,
                        )

        self.logger.log(
            "AggregateFlow",
            f"Origin loop (turn-aware): {n_origins:,} origins across "
            f"{n_threads} thread(s).", v=1,
        )
        t_loop = time.perf_counter()
        if n_threads == 1:
            _process_stripe(0)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_threads) as pool:
                futures = [pool.submit(_process_stripe, slot)
                           for slot in range(n_threads)]
                for f in concurrent.futures.as_completed(futures):
                    f.result()

        for slot in range(n_threads):
            self.edge_flow_AB += local_AB[slot]
            self.edge_flow_BA += local_BA[slot]
            if self.node_flow is not None:
                self.node_flow += local_node[slot]
        if not collect:
            self._collect_origin_edge_flow(track_rec)

        n_gap     = sum(local_n_gap)
        worst_gap = max(local_worst) if local_worst else 0.0

        self.logger.log(
            "AggregateFlow",
            f"Origin loop (turn-aware): {n_origins:,} origins in "
            f"{time.perf_counter()-t_loop:.2f}s ({n_threads} thread(s)).",
            v=1,
        )
        if n_gap > 0:
            self.logger.log(
                "AggregateFlow",
                f"WARNING: {n_gap} OD pair(s) delivered less than their "
                f"trip volume (worst gap={worst_gap:.6f}). Rerun with "
                f"verbosity 2 for per-OD detail.",
                v=1,
            )


# ======================================================================
# Trip-volume helper — same semantics as Flow's inline math.
# ======================================================================

def _record_origin_edges(o_pos, track_E, buf_AB, buf_BA, before,
                         out_o, out_e, out_f) -> None:
    """Origin-edge tracking: append origin o_pos's flow on the tracked edges
    (thread buffer totals now minus `before`, non-zero entries only)."""
    d  = buf_AB[track_E] + buf_BA[track_E] - before
    nz = np.flatnonzero(d)
    if nz.size:
        out_o.append(np.full(nz.size, o_pos, dtype=np.int32))
        out_e.append(track_E[nz].astype(np.int32))
        out_f.append(d[nz])


def _compute_trip_volumes(
    o_weight, dest_weights, d_shortest_arr,
    radius, gravity_beta, decay_on, decay_curve, use_nearest, use_d_weights,
    decay_method, gravity_cap, power=None, o_pos=-1,
):
    """Return per-destination trip volume for this origin.

    Mirrors Flow's trip-generation math:
      * decay off → equal share of o_weight across reachable destinations
        (or 100% to nearest if use_nearest).
      * decay on, method='closest' → total = o_weight · decay(nearest);
        split by Huff share (weight · decay).
      * decay on, method='gravity_cap' → total = o_weight · min(Σg/cap, 1);
        split by Huff share.
      * decay on, method='gravity_power' → total = o_weight · (Σg/ref)^elasticity
        (power = AccessPower, o_pos = origin index); split by Huff share.
    """
    n_dest = d_shortest_arr.shape[0]
    trips  = np.zeros(n_dest, dtype=np.float64)

    reachable = np.isfinite(d_shortest_arr) & (d_shortest_arr <= radius)
    if not reachable.any():
        return trips

    if not decay_on:
        if use_nearest:
            i_near = int(np.argmin(np.where(reachable, d_shortest_arr, np.inf)))
            dw = float(dest_weights[i_near]) if use_d_weights else 1.0
            trips[i_near] = o_weight * dw
            return trips
        dw_arr = dest_weights.astype(np.float64) if use_d_weights \
                 else np.ones(n_dest, dtype=np.float64)
        dw_arr = dw_arr * reachable
        total  = dw_arr.sum()
        if total > 0.0:
            trips = o_weight * dw_arr / total
        return trips

    # Decay on — per-destination decay factor.
    if decay_curve == "logistic":
        k = np.log(99.0) / max(radius, 1.0)
        decay = np.where(
            reachable,
            1.0 / (1.0 + np.exp(k * (d_shortest_arr - radius / 2.0))),
            0.0,
        )
    else:
        decay = np.where(reachable, np.exp(-gravity_beta * d_shortest_arr), 0.0)

    dw_arr = dest_weights.astype(np.float64) if use_d_weights \
             else np.ones(n_dest, dtype=np.float64)
    gravity = decay * dw_arr

    if use_nearest:
        i_near = int(np.argmin(np.where(reachable, d_shortest_arr, np.inf)))
        trips[i_near] = o_weight * decay[i_near]
        return trips

    total_g = gravity.sum()
    if total_g <= 0.0:
        return trips

    if decay_method == "destination_decay":
        # Legacy Madina convention: each destination decayed by itself,
        # T_od = W_o x HuffShare_d x decay(d_od). flow_gravity_cap is
        # ignored. Non-monotonic in opportunity by design — kept for
        # comparability with older Madina-package results.
        trips = o_weight * (gravity / total_g) * decay
        return trips

    if decay_method == "gravity_cap":
        cap        = max(gravity_cap, 1e-12)
        total_trip = o_weight * min(total_g / cap, 1.0)
    elif decay_method == "gravity_power":
        total_trip = o_weight * power.factor(o_pos, float(total_g))
    else:
        i_near     = int(np.argmin(np.where(reachable, d_shortest_arr, np.inf)))
        total_trip = o_weight * decay[i_near]

    trips = total_trip * gravity / total_g
    return trips


# ======================================================================
# Turn-aware pipeline (settings.turns = True)
# ======================================================================
#
# The turn-aware path lifts the model onto the LINE GRAPH of the node
# graph: every directed arc of the node CSR (network arcs AND virtual
# connector arcs) becomes a STATE, and a transition between two states
# a -> b exists when head(a) == source(b). Transition weight is
#
#     w(b) + turn_cost(source(a), head(a), head(b))
#
# with the same geometric node-angle turn rule as the k_alternatives
# engine (deviation from straight-ahead > turn_threshold at a network
# node costs turn_penalty; virtual nodes never cost a turn). Immediate
# reversal onto the same edge (a U-turn) is excluded as a transition
# entirely, which also zeroes dead-end streets automatically: a
# cul-de-sac entry state has no admissible continuation, so its
# backward distance to any destination is infinite.
#
# Two synthetic states per analysis complete the picture: one ORIGIN
# state per origin (transitions to that origin's connector-arc states,
# weight = connector cost) and one DESTINATION state per destination
# (transitions from its connector-arc states, weight 0). With these,
# the whole turns=False algorithm carries over state-for-node:
#
#   d_o[s]  forward cost from the origin state, INCLUDING traversal
#           of arc s;
#   d_d[s]  backward cost from s onward to the destination state,
#           EXCLUDING traversal of s;
#   s is a VIA-STATE with excess = d_o[s] + d_d[s] - d_shortest, the
#   exact analogue of the node model's via-arc excess (and identical
#   to it when turn_penalty = 0).
#
# Flow loading needs no arc lookups at all: a state IS an arc, so the
# through-flow accumulated at a state during the two tree passes is
# attributed directly to that state's edge id / direction, and node
# flow is attributed at the state's head node.
#
# search_radius and the detour budget bound the TURN-INCLUSIVE cost,
# consistent with how the k_alternatives engine treats turns.


@nb.njit(cache=True)
def _build_line_csr_turns(indptr, indices, weights, edge_id,
                          n_net_nodes, n_dest, n_orig, node_xy,
                          thresh_deg, penalty_amt):
    """Build the line-graph CSR over arc states + synthetic O/D states.

    State layout: [0, n_arcs) node-CSR arcs; [n_arcs, n_arcs+n_orig)
    origin states; [n_arcs+n_orig, +n_dest) destination states.
    Returns (line_indptr, line_indices, line_weights, arc_source).
    """
    n_arcs = indices.shape[0]
    n_total_nodes = indptr.shape[0] - 1
    first_dest = n_net_nodes
    first_orig = n_net_nodes + n_dest
    n_states = n_arcs + n_orig + n_dest

    arc_source = np.empty(n_arcs, dtype=np.int32)
    for u in range(n_total_nodes):
        for a in range(indptr[u], indptr[u + 1]):
            arc_source[a] = u

    # ── pass 1: count transitions per state ──────────────────────────
    line_indptr = np.zeros(n_states + 1, dtype=np.int64)
    for a in range(n_arcs):
        h = indices[a]
        c = 0
        for b in range(indptr[h], indptr[h + 1]):
            if indices[b] == arc_source[a] and edge_id[b] == edge_id[a]:
                continue                     # immediate U-turn
            c += 1
        if first_dest <= h < first_orig:
            c += 1                           # arc into V_d -> D state
        line_indptr[a + 1] = c
    for o in range(n_orig):
        vnode = first_orig + o
        line_indptr[n_arcs + o + 1] = indptr[vnode + 1] - indptr[vnode]
    # destination states have no outgoing transitions
    for i in range(n_states):
        line_indptr[i + 1] += line_indptr[i]

    n_trans = line_indptr[n_states]
    line_indices = np.empty(n_trans, dtype=np.int32)
    line_w       = np.empty(n_trans, dtype=np.float64)

    # ── pass 2: fill ─────────────────────────────────────────────────
    for a in range(n_arcs):
        h   = indices[a]
        src = arc_source[a]
        pos = line_indptr[a]
        for b in range(indptr[h], indptr[h + 1]):
            hb = indices[b]
            if hb == src and edge_id[b] == edge_id[a]:
                continue
            tc = 0.0
            if (penalty_amt != 0.0 and src < n_net_nodes
                    and h < n_net_nodes and hb < n_net_nodes):
                bx = node_xy[h, 0];  by = node_xy[h, 1]
                raw = math.degrees(
                    math.atan2(node_xy[hb, 1] - by, node_xy[hb, 0] - bx)
                    - math.atan2(node_xy[src, 1] - by, node_xy[src, 0] - bx)
                )
                if raw < 0.0:
                    raw += 360.0
                if abs(np.round(raw) - 180.0) > thresh_deg:
                    tc = penalty_amt
            line_indices[pos] = b
            line_w[pos] = weights[b] + tc
            pos += 1
        if first_dest <= h < first_orig:
            line_indices[pos] = n_arcs + n_orig + (h - first_dest)
            line_w[pos] = 0.0
            pos += 1
    for o in range(n_orig):
        vnode = first_orig + o
        pos = line_indptr[n_arcs + o]
        for b in range(indptr[vnode], indptr[vnode + 1]):
            line_indices[pos] = b
            line_w[pos] = weights[b]
            pos += 1

    return line_indptr, line_indices, line_w, arc_source


@nb.njit(cache=True, fastmath=True)
def _accumulate_od_flow_turns(
    st_eid, st_dir, st_head, st_is_net, st_src,
    d_o, d_d, pred_o, pred_d,
    o_state, d_state, d_vnode,
    o_edge_id, d_edge_id,
    d_shortest, budget,
    decay_curve_id, decay_beta, decay_midpoint,
    trip_volume,
    n_net_nodes,
    out_AB, out_BA, out_node_flow,
):
    """Via-STATE flow accumulator on the line graph.

    Mirrors ``_accumulate_od_flow`` state-for-node: every admissible
    state s (d_o[s] + d_d[s] <= budget) is a via element weighted by
    decay(excess); its share travels the origin-side predecessor chain,
    the state itself, and the destination-side predecessor chain. Flow
    through a state is attributed directly to that state's edge id.
    Exclusions match the node kernel: the O/D snap edges' own network
    arcs are never via candidates, and legs contaminated by a snap-edge
    crossing are excluded via the marking passes. U-turns and dead ends
    need no handling here — the line graph excludes them structurally.
    Returns the flow delivered at the destination state.
    """
    n_states = d_o.shape[0]

    reach = np.zeros(n_states, dtype=nb.boolean)
    n_r = 0
    for v in range(n_states):
        dov = d_o[v]; ddv = d_d[v]
        if dov < np.inf and ddv < np.inf and dov + ddv <= budget:
            reach[v] = True
            n_r += 1
    if not reach[d_state] or not reach[o_state]:
        return 0.0

    reach_states = np.empty(n_r, dtype=np.int64)
    p = 0
    for v in range(n_states):
        if reach[v]:
            reach_states[p] = v
            p += 1
    order_o = reach_states[np.argsort(d_o[reach_states])]
    order_d = reach_states[np.argsort(d_d[reach_states])]

    # ── leg contamination (crossing the other end's snap edge) ───────
    cont_o = np.zeros(n_states, dtype=nb.boolean)
    cont_d = np.zeros(n_states, dtype=nb.boolean)
    for i in range(n_r):
        v = order_o[i]
        pv = pred_o[v]
        if pv >= 0 and cont_o[pv]:
            cont_o[v] = True
        elif st_is_net[v] and st_eid[v] == d_edge_id:
            cont_o[v] = True
        elif st_src[v] == d_vnode:
            cont_o[v] = True      # passing THROUGH own destination point
    for i in range(n_r):
        v = order_d[i]
        pv = pred_d[v]
        if pv >= 0 and cont_d[pv]:
            cont_d[v] = True
        elif st_is_net[v] and st_eid[v] == o_edge_id:
            cont_d[v] = True
        elif st_src[v] == d_vnode:
            cont_d[v] = True      # re-exiting own destination point

    # ── pass 1: total decay weight over via states ───────────────────
    q_sum = 0.0
    for i in range(n_r):
        s = reach_states[i]
        eid = st_eid[s]
        if eid < 0:
            continue                          # synthetic O/D states
        if st_is_net[s] and (eid == o_edge_id or eid == d_edge_id):
            continue                          # never walk past O/D point
        if cont_o[s] or cont_d[s]:
            continue
        excess = d_o[s] + d_d[s] - d_shortest
        if excess < 0.0:
            excess = 0.0
        q_sum += _decay(decay_curve_id, decay_beta, decay_midpoint, excess)

    if q_sum <= 0.0:
        return 0.0
    scale = trip_volume / q_sum

    # ── pass 2: seed via shares ──────────────────────────────────────
    acc_o = np.zeros(n_states, dtype=np.float64)
    acc_d = np.zeros(n_states, dtype=np.float64)
    has_node = out_node_flow.shape[0] > 0
    for i in range(n_r):
        s = reach_states[i]
        eid = st_eid[s]
        if eid < 0:
            continue
        if st_is_net[s] and (eid == o_edge_id or eid == d_edge_id):
            continue
        if cont_o[s] or cont_d[s]:
            continue
        excess = d_o[s] + d_d[s] - d_shortest
        if excess < 0.0:
            excess = 0.0
        q = scale * _decay(decay_curve_id, decay_beta, decay_midpoint, excess)

        if st_dir[s] == 0:
            out_AB[eid] += q
        else:
            out_BA[eid] += q
        if has_node:
            h = st_head[s]
            if 0 <= h < n_net_nodes:
                out_node_flow[h] += q
        po = pred_o[s]
        if po >= 0:
            acc_o[po] += q
        pd = pred_d[s]
        if pd >= 0:
            acc_d[pd] += q

    # ── pass 3: origin legs, descending d_o ──────────────────────────
    for i in range(n_r - 1, -1, -1):
        v = order_o[i]
        f = acc_o[v]
        if f <= 0.0:
            continue
        eid = st_eid[v]
        if eid >= 0:
            if st_dir[v] == 0:
                out_AB[eid] += f
            else:
                out_BA[eid] += f
        if has_node:
            h = st_head[v]
            if 0 <= h < n_net_nodes:
                out_node_flow[h] += f
        pv = pred_o[v]
        if pv >= 0:
            acc_o[pv] += f

    # ── pass 4: destination legs, descending d_d ─────────────────────
    for i in range(n_r - 1, -1, -1):
        v = order_d[i]
        f = acc_d[v]
        if f <= 0.0:
            continue
        if v != d_state:
            eid = st_eid[v]
            if eid >= 0:
                if st_dir[v] == 0:
                    out_AB[eid] += f
                else:
                    out_BA[eid] += f
            if has_node:
                h = st_head[v]
                if 0 <= h < n_net_nodes:
                    out_node_flow[h] += f
            pv = pred_d[v]
            if pv >= 0:
                acc_d[pv] += f

    return acc_d[d_state]
