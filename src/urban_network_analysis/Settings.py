

from dataclasses import dataclass, asdict, field
import numpy as np
import json
import re
import math
from pathlib import Path
import os
from typing import Literal


_NUMERIC_ARRAY_RE = re.compile(
    r'\[\s*(-?[\d.]+(?:[eE][+-]?\d+)?(?:\s*,\s*-?[\d.]+(?:[eE][+-]?\d+)?)*)\s*\]'
)

def _json_dumps(data, indent: int = 2) -> str:
    """json.dumps with indent, but numeric arrays stay on a single line."""
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    def _inline(m: re.Match) -> str:
        nums = re.split(r'\s*,\s*', m.group(1).strip())
        return '[' + ', '.join(nums) + ']'
    return _NUMERIC_ARRAY_RE.sub(_inline, text)


@dataclass
class Settings:

    _version: str = "1.0" # settings version, for future compatibility checks when loading old settings files. Update this if you make any changes to the settings structure or default values.

    name: str = "Default"  # if paring files are converted to settings then there is a flow_name. we can use it to name the settings file. if not then we can use this default name.


    data_folder: str = ""  # Define the folder where your input data files are located


    network_file: str = "Network.feather"  # Define the filename for the network data
    origins_file: str = "origins.feather"  # Define the filename for the origin points data
    destinations_file: str = "destinations.feather"  # Define the filename for the destination points data

    network_weight_column: str = "Geometric"  # Define the column name in the network data that contains the cost/distance values for routing
    network_weight_default: float = 1.0
    network_precision: int = 3 # Define the number of decimal places to round network costs to, for more efficient graph processing (optional)
    network_saved_nodes: bool = False # Define if the node information from the original network file should be preserved in the internal graph representation (optional, default=false). If false, only the node IDs and their connectivity are preserved, which can save memory and speed up processing for large networks. Node id is saved as _node_start_id and _node_end_id in the output files.
    network_load_nodes: bool = True # if True and curve has _node_start_id and _node_end_id is present then we will try to load nodes
    network_uid_column: str = ""  # Column in the network data to carry through as edge identifier in output files (e.g. "__GUID"). If empty, output uses sequential edge_id.

    ##——— CHOOSE WHICH ACCESSIBILITY INDICES TO COMPUTE———

    calculate_reach:               bool = True
    calculate_exponential_gravity: bool = True
    calculate_logistic_gravity:    bool = True
    calculate_knn_access:          bool = True

    ##——— ACCESSIBILITY ANALYSIS SETTINGS———

    origin_weight_column: str = "Count"
    destination_weight_column: str = "Count"

    origin_uid_column: str = None        # Column in origin data to use as a unique identifier for each origin point; used for labeling in flow tracking output. Optional.

    # Per-origin destination assignment — when both columns are set, each origin
    # is routed ONLY to destinations whose destination_id_column value matches
    # the origin's origin_destination_id_column value (e.g. route each school
    # only to bus stops in the same district).  Leave both empty for the default
    # behaviour: every origin routes to all reachable destinations.
    origin_destination_id_column: str = ""   # Column in origin data holding the destination-group ID for per-origin routing assignment.
    destination_id_column: str = ""          # Column in destination data holding the group ID matched against origin_destination_id_column; also used as the destination UID in output files.

    default_cost: float = 1.0

    use_nearest_destination: bool = False  # Define if only a single nearest destination should be used for each origin, default=false
    search_radius: int = 1500

    clasters: int = 1 # Define the number of clusters to use for parallel processing. If 1, no clustering is applied.
    cluster_parallel: bool = False  # If True, process clusters in parallel during centrality
    cluster_workers: int = 1       # Maximum cluster workers when parallel cluster processing is enabled

    gravity_beta: float = 0.001 # Distance decay rate (exponential decay's β; logistic auto-derived k = ln(99) / midpoint)
    gravity_logistic_midpoint: int = 500
    gravity_plateau: int = 0 # Optionally define a "flat" plateau network radius around each origin point, inside which no distance decay is applied.
    gravity_decay_constant: float = math.log(99)  # standard logistic convention: ln(99)/midpoint puts the 1%/99% endpoints at d=±midpoint


    knn_weights: tuple = (1.0, 1.0, 0.5) # Used by ACCESSIBILITY engines (Reach/Gravity/KNN).  In v2.4.3 the flow elastic feature no longer uses this.
    knn_decay: Literal["none", "exponential", "logistic"] = "logistic"

    ##——— ADDITIONAL OPTIONAL IMPEDANCE FACTORS———

    elevation: bool = False  # Define if moving up in elevation should add additional incremental distance penalties
    elevation_penalty: int = 4 # Define the numeric magnitude of the elevation penalty: how many distance units are added per each vertical unit of elevation gain.

    turns: bool = False # Define if turns along the route should add additional incremental distance penalties
    turn_threshold: int = 45  # Define an angle (in degrees) that constitutes a turn, measured at a node where two or more network edges meet, e.g. 45.
    turn_penalty: int = 32 # Define the numeric magnitude of the turn penalty: how many distance units are added per each turn

    ##——— OUTPUT OPTIONS———

    output_folder: str = None # Define an output folder, default is the same as your input Data folder
    output_wStamp: bool = True # if true then we another folder with timestamp (YYYY-MM-DD_HHMM)

    output_copy_source_data: bool = False # Define if the original input data should be copied to the output folder along with the results, default is false

    # Define the format in which the outputs should be saved
    output_geojson: bool = True
    output_feather: bool = True
    output_csv: bool = False
    output_shp: bool = False
    csv_delimiter: str = ","

    result_prefix: str = ""  # prefix for accessibility result columns, e.g. "accessibility_"

    #output_folder_prefix: str = "Prefix_" # It is used in centrality export
    output_file_name: str = "Results"   # It is used in centrality export


    ##——— FLOW SETTINGS———

    # Flow engine selection (v2.5.2):
    #   "k_alternatives" — path-enumerating penalty-method engine (Flow).
    #                      Full path-level fidelity; cost grows with K and
    #                      network size.  Default.
    #   "aggregate_flow" — marginal-flow engine (AggregateFlow).  One
    #                      forward DAG sweep per OD pair over the reachable
    #                      subgraph; scales to state-wide analyses where
    #                      k_alternatives becomes infeasible.
    flow_engine: Literal["k_alternatives", "aggregate_flow"] = "aggregate_flow"

    flow_detour_ratio: float = 1.05           # Maximum path length as a ratio of the shortest path (1.05 = 5% detour allowed)
    flow_detour_buffer: float = 100.0           # Maximum extra distance allowed for alternative paths (in same units as network distances, e.g. meters)
    # Detour budget rule per OD pair (shortest cost d):
    #   "ratio"  — budget = d * flow_detour_ratio
    #   "buffer" — budget = d + flow_detour_buffer
    #   "min"    — the tighter of the two
    #   "power"  — budget = d + gamma * d**alpha  (sub-linear excess:
    #              relative detour tolerance declines with trip length,
    #              matching observed GPS route-choice behavior; ratio and
    #              buffer settings are inert in this mode)
    flow_detour_mode: Literal["ratio", "buffer", "min", "power"] = "ratio"
    flow_detour_power_gamma: float = 3.5      # "power" mode coefficient (units: meters^(1-alpha))
    flow_detour_power_alpha: float = 0.55     # "power" mode exponent in [0, 1]; 1 ~ ratio-like, 0 ~ buffer-like

    # =========================================================
    # v2.4.3: DECAY MODEL FOR TRIP GENERATION
    # =========================================================
    # The decay model controls how each origin's effective trip-generation
    # weight responds to its accessibility to the destination set.  Two
    # methods are available, distinguished by `flow_decay_method`:
    #
    #   "closest"   — factor = decay_curve(distance to nearest destination)
    #                 No additional user input existing beyond the curve
    #                 parameters (beta, plateau, midpoint).  Trip generation
    #                 is fully determined by the distance to your single
    #                 nearest reachable destination.  Adding destinations
    #                 closer than the current closest INCREASES the factor;
    #                 adding farther destinations leaves it unchanged.
    #                 Monotonic in adding any destination.
    #
    #   "gravity_cap" — factor = min(1, gravity / flow_gravity_cap)
    #                 Where `gravity` is the Huff numerator, i.e. the sum of
    #                 destination weights × distance decay within
    #                 search_radius (or, if flow_destination_weights
    #                 = False, just the count of destinations).  Captures
    #                 destination density weighted by access cost: a far-away
    #                 destination contributes less to the cap than a near
    #                 one of the same weight.  Adding ANY reachable
    #                 destination increases the factor (until the cap
    #                 saturates).  Requires the user to set
    #                 flow_gravity_cap > 0.  When flow_decay
    #                 = False, `gravity` collapses to raw reach (no decay).
    #
    # When `flow_decay = False`, every origin gets factor = 1.0 and
    # the decay_method choice is ignored.
    #
    # The decay CURVE shape (exponential vs logistic) is set separately by
    # `flow_decay_curve` and is consumed by the "closest" factor
    # calculation AND by the destination-choice Huff math (where it appears
    # inside gravity[d] = weight × decay).
    flow_decay: bool = True                   # Apply distance decay to trip generation
    flow_decay_curve: Literal["exponential", "logistic"] = "exponential"
    # "destination_decay" is the legacy Madina-package convention kept for
    # comparability with older results: every destination's trips are
    # decayed individually, T_od = W_o x HuffShare_d x decay(d_od)
    # (with use_nearest_destination=True: all trips to the nearest
    # destination, decayed by its distance). CAUTION: this mode is
    # non-monotonic in opportunity — adding a farther destination can
    # REDUCE total trip generation (it dilutes the Huff shares of near
    # destinations while contributing little decayed volume itself),
    # which is why "gravity_cap" superseded it. flow_gravity_cap is
    # ignored in this mode.
    #
    # "gravity_power" — trips = weight x (gravity / flow_gravity_reference)
    # ** flow_access_elasticity. Unlike "gravity_cap" it never saturates,
    # and the elasticity sets how strongly trips respond to access (0 = not
    # at all: every origin that reaches a destination sends its full
    # weight). flow_gravity_cap is ignored in this mode.
    flow_decay_method: Literal["closest", "gravity_cap", "destination_decay", "gravity_power"] = "closest"
    # flow_gravity_cap accepts either a NUMBER (the cap value in
    # destination-weight × decay units, or count units if
    # flow_destination_weights = False) or a PERCENTILE STRING such as
    # "p95", "p99", or "max".  With a string, RunFlow() first computes
    # gravity accessibility for the run's own origins/destinations/
    # network (same engine dispatch as RunAccessibility, so turns and
    # elevation are honored), takes that percentile of the per-origin
    # gravity values (zeros included), and uses it as the cap — with an
    # automatic p95 → p99 → max fallback when the requested percentile
    # is 0.  The resolved numeric value is logged and written back to
    # this field for provenance.  NOTE: for scenario comparisons, derive
    # the cap on the BASELINE run and pin the resolved number in the
    # scenario run — do not let both legs auto-derive.
    flow_gravity_cap: float | str = 1.0         # Required if decay_method = "gravity_cap"

    # Access elasticity (flow_decay_method = "gravity_power" only):
    #   flow_access_elasticity  the exponent. Required in this mode.
    #   flow_gravity_reference  the gravity at which an origin sends exactly
    #       its weight. "auto" = mean gravity over origins with gravity > 0,
    #       weighted by origin weight, or a number > 0. The resolved number is
    #       logged and written back to this field, so saved settings echo it
    #       (and a second RunFlow() on the same settings object reuses it;
    #       set "auto" again to re-derive). Origins are compared with this
    #       run's average, so for scenario comparisons derive it on the
    #       BASELINE run and pin the number in the scenario run.
    #   flow_access_ratio_min / _max  optional limits on gravity / reference,
    #       applied before the exponent. None = no limit. "auto" with a limit
    #       needs one extra pass over the origins (distances only).
    flow_access_elasticity: float | None = None
    flow_gravity_reference: float | str = "auto"
    flow_access_ratio_min: float | None = None
    flow_access_ratio_max: float | None = None

    flow_path_detour_penalty: Literal["equal", "exponential", "logistic"] = "logistic"

    # Decouple path-penalty decay from OD-level gravity decay.
    flow_route_enumeration_beta: float = 0.0
    # Logistic path-penalty midpoint: the EXCESS path cost (beyond the
    # OD pair's shortest cost) at which a route's split weight = 0.5;
    # steepness is auto-derived as ln(99)/midpoint. Either:
    #   a number — one global midpoint in cost units (pre-v2.8.1 default
    #              was 150.0), or
    #   "auto"   — (default) per-OD midpoint = flow_route_penalty_midpoint_fraction
    #              x that pair's allowed excess (budget - shortest cost),
    #              so the weight profile is identical at every trip
    #              length: 0.99 at the shortest path, 0.5 at the fraction
    #              point, and (with fraction 0.5) exactly 0.01 at the
    #              detour-budget edge — the soft penalty fades out right
    #              where admissibility ends, for any flow_detour_mode.
    flow_route_enumeration_logistic_midpoint: float | str = "auto"
    flow_route_penalty_midpoint_fraction: float = 0.5  # kappa, used when midpoint = "auto"

    flow_origin_weights: bool = True          # Scale contributions by origin weight
    flow_destination_weights: bool = True     # Use destination weights in gravity-based trip probability (Huff model)

    flow_return_directional: bool = False # If True, compute directional flow (A->B may differ from B->A). If False, contributions are averaged across both directions for an undirected result.

    # =========================================================
    # OBSERVER POINTS (v2.4.4) — passive flow counters.
    # Used in flow analysis ONLY.  Each observer point snaps to
    # an edge (default) or a node; after a run, you get per-point
    # flow_AB / flow_BA / flow_total counters in an extra output file.
    # Observer points do NOT have weights and do NOT influence routing.
    # =========================================================
    observer_points_file: str | None         = None
    observer_points_uid_column: str | None   = None
    observer_points_snap_to: Literal["edge", "node"] = "edge"

    # =========================================================
    # OBSTACLE POINTS (v2.4.4) — discrete penalty additions.
    # Each obstacle point adds a penalty (in network-weight units) to
    # the cost of traversing its host edge or node.  Used by BOTH
    # flow and accessibility engines.  Stacks additively with
    # elevation, turns, and any custom edge cost column.
    # =========================================================
    obstacle_points_file: str | None             = None
    obstacle_points_uid_column: str | None       = None
    obstacle_points_penalty_column: str          = "penalty"
    # Direction column — per-obstacle values 'both' | 'AB' | 'BA'.
    # When None or the column is missing, every obstacle defaults to
    # 'both' (penalty applied to both arc directions of the host edge).
    obstacle_points_direction_column: str | None = None
    obstacle_points_snap_to: Literal["edge", "node"] = "edge"
    # When True, the flow engine writes an extra output file
    # with per-obstacle path-hit counters (AB / BA / total).
    flow_track_obstacle_points_usage: bool = False

    # K-nearest destinations to actually route to (per origin).
    # 0 = no user cap (engine still enforces an internal ceiling of 4000
    # for memory safety).  When the cap triggers, the engine sorts
    # reachable destinations by shortest network distance and keeps the
    # first k — composable with use_nearest_destination (which is k=1).
    flow_k_nearest_destinations: int = 0

    # Deprecated alias for `flow_k_nearest_destinations`.  Will
    # be removed in a future release.  If both are set, the new name
    # wins and a warning is printed.
    flow_max_destinations_per_origin: int = 0

    # =========================================================
    # PENALTY-METHOD K-ALTERNATIVE PATHS (sole enumeration mode).
    # =========================================================
    flow_n_alternatives: int = 30
    flow_alternative_penalty_factor: float = 1.01

    # =========================================================
    # ROUTE-ALTERNATIVES OUTPUT (v2.5.2) — for route-choice studies.
    # =========================================================
    # flow_route_id_column — name of a column present in BOTH the origin
    #   and destination files (text or numeric).  Each origin is routed
    #   only to the destination(s) sharing its value, and the value is
    #   written to every exported route so externally observed routes
    #   (GPS traces, surveys) can be matched to their generated
    #   alternatives.  Internally this drives the same pairing machinery
    #   as origin_destination_id_column / destination_id_column — setting
    #   those two directly (to different columns per file) also works.
    # flow_output_routes — when True, the k_alternatives engine exports
    #   the complete generated routes (one row per alternative, full
    #   geometry) alongside the flow results, as <file_name>_routes.*.
    #   Columns: route_id, origin_uid, dest_uid, alt_rank, route_cost,
    #   n_edges, edge_ids, geometry.
    flow_route_id_column: str | None = None
    flow_output_routes: bool = False

    # Per-path diagnostic print.  When True, each emitted alternative path
    # prints a one-liner to stdout with destination index, total cost, arc count,
    # and (when turns are enabled) number of turns.  Useful for small tests
    # (single OD, tight detour_ratio).  Leave False in production runs.
    flow_debug_print_paths: bool = False

    flow_track_origins_per_destination: bool = False
    flow_compute_node_flow: bool = False

    # Origin-edge tracking (aggregate_flow engine only).  Records how much
    # of each origin's flow lands on a chosen set of network edges and
    # exports it as <file_name>_origin_edge_flow.* — a long table with one
    # row per (origin, tracked edge) pair carrying flow:
    #   origin_idx (row of the origins file), [origin uid column],
    #   edge_id (row of the network file), [network uid column], flow
    #   (AB + BA, same units as edge flow).
    # Summed over origins it reproduces edge_flow on the tracked edges, so
    # any per-origin reweighting (e.g. by origin attributes) can be done
    # after one run, without rerunning the flow.
    # Values:
    #   None / ""                 off (default)
    #   "all"                     every network edge (the table can get large)
    #   "<col>" or "<col>,<col>"  network column(s): an edge is tracked when
    #                             any of them is non-zero / true
    #   list / array of ints      edge ids (Python API only)
    # Size: one row per (origin, tracked edge it loads), so "all" on a large
    # network can reach hundreds of millions of rows — prefer a column / id
    # selection.  Each origin costs two gathers over the tracked edges.
    # Rows are exact for the run they come from; with an automatic
    # flow_gravity_cap ("p95", ...) the cap depends on all origins, so a
    # rerun with a subset of origins is not comparable row by row.
    flow_track_origin_edges: str | list | None = None

    # NOTE (v2.4.3): the previous KNN-based elastic feature
    # (flow_elastic_origin_weight, flow_elastic_min_factor,
    # flow_elastic_low_percentile) has been REMOVED.  Trip-generation
    # elasticity is now governed by the flow_decay_method setting above
    # ("closest" or "gravity_cap").  Both methods are monotonic — adding any
    # reachable destination never decreases an origin's effective trip-generation
    # weight, fixing the non-monotonicity that affected the gravity-decay
    # implementation in earlier versions.

    ##——— FACILITY ALLOCATION (engine: FacilityAllocation) ———
    # Optimal siting of facilities among candidate locations, driven by
    # RunFacilityAllocation(). Demand = origins layer (origin_weight_column),
    # candidates = destinations layer; already-existing facilities are
    # marked by a truthy value in fa_existing_facilities_column on the candidates
    # layer and are always kept open. search_radius is the cutoff, and
    # travel is always evaluated TOWARDS the facility (directional
    # elevation costs accumulate in that direction of travel).
    #
    # Problem types:
    #   "max_access"     — open fa_new_facilities additional facilities so
    #                      that total demand-weighted access to the nearest
    #                      open facility is maximized. The access value per
    #                      demand point mirrors the flow engines'
    #                      decay_method="closest" trip-generation factor:
    #                      decay(distance to nearest open facility) using
    #                      flow_decay_curve / gravity_beta conventions.
    #                      With flow_decay=False the factor is 1 for any
    #                      reachable facility, so the objective becomes
    #                      covered demand (pure coverage maximization).
    #   "min_facilities" — open as few facilities as possible while
    #                      covering every demand point that can be covered
    #                      within search_radius. fa_new_facilities is
    #                      ignored — the facility count is the output.
    #   "max_patronage"  — open fa_new_facilities additional facilities to
    #                      maximize TOTAL TRIPS GENERATED under the
    #                      gravity-cap trip-generation model: demand i
    #                      generates w_i x min(1, sum_j g_ij / cap) trips
    #                      (cap = flow_gravity_cap, NUMERIC existing),
    #                      where g_ij = dest_weight_j x decay(d_ij), and
    #                      trips split among open facilities by Huff
    #                      share — so per-facility outputs show patronage
    #                      including cannibalization of existing
    #                      facilities. Facility attractiveness comes from
    #                      destination_weight_column — the same role
    #                      destination weights play in RunFlow's Huff
    #                      model (unit values when the column is unset;
    #                      supply hypothesized sizes for candidate sites).
    #                      Greedy solver only.
    #
    # fa_solver: "greedy" (default — near-optimal, scales to anything)
    # or "exact" (MILP via scipy; falls back to greedy with a warning
    # when the problem is oversized or the solver fails; max_patronage
    # always uses greedy).
    #
    # NOTE: destination_weight_column is IGNORED by max_access and
    # min_facilities; in max_patronage it supplies facility
    # attractiveness, exactly as in RunFlow's Huff model.
    fa_problem_type: Literal["max_access", "min_facilities", "max_patronage"] = "max_access"
    fa_new_facilities: int = 0                 # facilities to ADD beyond existing ones; 0 (default) = evaluation run: allocate demand to existing facilities only
    fa_existing_facilities_column: str | None = None      # truthy column on candidates layer; None/blank = no existing facilities
    fa_solver: Literal["greedy", "exact"] = "greedy"

    ##——— DETOURS (Tool: Detours, via RunDetours) ———
    # Finds point pairs whose shortest network route is much longer than
    # the straight line between them, and outputs a straight LineString
    # per flagged pair (candidate crosswalks / through-block links).
    # detour_mode="od" evaluates origins_file x destinations_file
    # pairs; detour_mode="audit" (default) ignores those files and runs
    # a wholesale network-permeability audit: every network node (plus
    # segment midpoints) is paired with every other within
    # detour_pair_radius. All distances are in the network's native
    # units ("d" columns = distance).
    detour_mode: Literal["audit", "od"] = "audit"
    detour_pair_radius: float = 150.0         # max straight-line separation for candidate pairs
    detour_circuity_threshold: float = 3.0    # flag when network_d / euclid_d exceeds this (X)
    detour_network_cutoff: float = 25.0       # stop network searches beyond cutoff x euclid_d (pair reported unreachable)
    detour_include_midpoints: bool = True     # audit mode: include segment midpoints as candidate points
    detour_output_all_pairs: bool = False     # True = write every candidate pair with its circuity; False = flagged pairs only
    detour_study_area_file: str | None = None # optional polygon file; audit candidate points are clipped to it
    # Route-chain detour scan (k_alternatives flow runs only): after the
    # flow run, every enumerated route is scanned for point pairs (its
    # own nodes and segment midpoints) whose ALONG-ROUTE separation
    # exceeds detour_circuity_threshold x their straight-line distance
    # within detour_pair_radius. Each unique pair is written ONCE with
    # n_routes / n_od_pairs / total_flow aggregated across all routes
    # exhibiting it, so detour locations rank by how much predicted
    # demand suffers them (total_flow is the headline column).
    flow_detour_scan: bool = False

    ##——— BATCH COMPOSITE OUTPUT (Tool: BatchCompositor) ———
    # When RunBatch runs several rows against a shared origins layer, these
    # settings ask UNA to also assemble a single joint output file with one
    # column per row's engine result plus a row-wise sum column. See
    # source/Tools/BatchCompositor.py.  All fields use the `batch_composite_`
    # prefix per DESIGN.md's "one prefix per subsystem" rule.
    batch_composite_output: bool = False                 # master switch — off = current per-row behavior only
    batch_composite_result_column: Literal[
        "reach", "gravity_exponential", "gravity_logistic",
        "knn_access", "edge_flow", "node_flow",
        "fa_access", "fa_covered"
    ] = "knn_access"                                     # which engine attribute to include per row
    batch_composite_column_prefix: str = ""              # prepended to each per-row column name; blank uses row's `name`
    batch_composite_sum_column_name: str = "composite_sum"  # column name for the row-wise sum

    ##——— OTHER SETTINGS———

    progressbar: bool = True # Define if a progress bar should be shown during calculations (for long-running processes)
    logger_verbosity: int = 1 # Define the verbosity level for logging (0 = errors only, 1 = summary, 2 = detailed)



    def __post_init__(self):
        if not isinstance(self.knn_weights, np.ndarray):
            try:
                self.knn_weights = np.array(self.knn_weights)
            except Exception as e:
                print(f"Warning: Could not convert knn_weights to np.ndarray: {e}")

    def ApplyRow(self, row: dict) -> None:
        """Reset to defaults then apply one row of a pairing CSV/TSV.

        Column names must match Settings field names exactly; unknown columns
        are silently ignored (e.g. flow_name, destination_name).
        Empty / NaN cells are skipped so the Settings default is kept.
        """
        import dataclasses as _dc

        self.Reset()

        valid_fields = {f.name: f for f in _dc.fields(self)}
        for key, raw in row.items():
            # Tolerate stray whitespace / line breaks in CSV headers
            # (easily introduced when editing pairing tables by hand).
            key = str(key).strip()
            if key not in valid_fields:
                continue
            if raw is None or str(raw).strip() in ('', 'nan', 'NaN', 'NaT'):
                continue

            field   = valid_fields[key]
            default = field.default  # _dc.MISSING if factory-based — rare in Settings

            try:
                if key == 'knn_weights' or isinstance(default, (tuple, np.ndarray)):
                    # Accept both JSON list style "[1, 1, 0.5]" and Python
                    # tuple style "(1, 1, 0.5)" (the format Settings
                    # defaults print in).
                    s = str(raw).strip()
                    if s.startswith('(') and s.endswith(')'):
                        s = '[' + s[1:-1] + ']'
                    value = np.array(json.loads(s))
                elif default is not _dc.MISSING and isinstance(default, bool):
                    s = str(raw).strip().lower()
                    value = s in ('true', 't', '1', 'yes', 'y')
                elif key in ('flow_gravity_cap',
                             'flow_route_enumeration_logistic_midpoint',
                             'flow_gravity_reference',
                             'flow_access_elasticity',
                             'flow_access_ratio_min', 'flow_access_ratio_max'):
                    # Dual-type fields: a number, or a string mode
                    # ("p95"/"max" for the cap, "auto" for the midpoint
                    # and the gravity reference). Anything else stays a
                    # string so Validation() can reject it.
                    s = str(raw).strip()
                    try:
                        value = float(s)
                    except ValueError:
                        value = s
                elif default is not _dc.MISSING and isinstance(default, int):
                    value = int(float(str(raw)))
                elif default is not _dc.MISSING and isinstance(default, float):
                    value = float(str(raw))
                else:
                    value = str(raw).strip() or None
                setattr(self, key, value)
            except (ValueError, TypeError, json.JSONDecodeError) as e:
                print(f"Warning: pairing-row value {raw!r} for '{key}' could not be "
                      f"parsed ({e}); keeping the default {default!r}.")

    def Load(self, file_path: str):
        valid_fields = set(self.__dataclass_fields__.keys())
        input_path = Path(file_path)
        if not input_path.exists():
            raise FileNotFoundError(f"Settings file not found: {input_path}")
        with open(input_path, 'r', encoding='utf-8') as f:
            loaded_dict = json.load(f)
        for key, value in loaded_dict.items():
            if key not in valid_fields:
                print(f"Warning: '{key}' from file is not a recognized Settings attribute (skipping)")
                continue
            if key == 'knn_weights' and isinstance(value, str):
                try:
                    vals = [float(x.strip()) for x in value.split(',')]
                    value = np.array(vals)
                except (ValueError, AttributeError) as e:
                    print(f"Warning: Could not parse knn_weights string '{value}': {e}")
                    continue
            elif key == 'knn_weights':
                if not isinstance(value, np.ndarray):
                    try:
                        value = np.array(value)
                    except Exception as e:
                        print(f"Warning: Could not convert knn_weights to np.array: {e}")
            setattr(self, key, value)
        self.Validation()
        print(f"Settings loaded from: {input_path}")



    def Save(self, file_path: str):
        settings_dict = self.ToDict(compact=False)
        output_path = Path(file_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(_json_dumps(settings_dict, indent=2))
        print(f"Settings exported to: {output_path}")

    def Validation(self):
        # Check for unexpected attributes (typos or accidental additions).
        # v2.4.3: three legacy KNN-elastic fields were removed
        # (betweenness_elastic_origin_weight, betweenness_elastic_min_factor,
        # betweenness_elastic_low_percentile).  If a script or CSV still sets
        # these, this check raises a helpful pointer to the new
        # decay_method / gravity_cap replacements.
        expected_fields = set(self.__dataclass_fields__.keys())
        actual_attrs = set(vars(self).keys())
        unexpected = actual_attrs - expected_fields

        if unexpected:
            _legacy_elastic = {'flow_elastic_origin_weight',
                               'flow_elastic_min_factor',
                               'flow_elastic_low_percentile'}
            legacy_seen = unexpected & _legacy_elastic
            hint = ""
            if legacy_seen:
                hint = (
                    "\n  NOTE: the legacy KNN-elastic settings "
                    f"{sorted(legacy_seen)} were removed in v2.4.3.  Replace with "
                    f"flow_decay_method = \"closest\" (default, no extra "
                    f"input) or \"gravity_cap\" (set flow_gravity_cap > 0)."
                )
            raise ValueError(
                f"Unexpected attributes found (possible typos): {sorted(unexpected)}{hint}"
            )

        # Ensure knn_weights is always a 1-D np.ndarray.
        if not isinstance(self.knn_weights, np.ndarray):
            try:
                self.knn_weights = np.array(self.knn_weights)
            except Exception as e:
                print(f"Warning: Could not convert knn_weights to np.ndarray: {e}")
        if isinstance(self.knn_weights, np.ndarray) and self.knn_weights.ndim == 0:
            print(
                f"Warning: knn_weights was set to a scalar ({float(self.knn_weights)!r}); "
                f"promoting to a 1-element array.  Tip: a single-element tuple in "
                f"Python is written `(1.0,)` — note the trailing comma.  `(1.0)` is "
                f"just a float in parentheses."
            )
            self.knn_weights = self.knn_weights.reshape(1)

        errors = []

        # Literal / enum field checks — derived directly from type annotations.
        import typing
        for field_name, hint in typing.get_type_hints(Settings).items():
            if typing.get_origin(hint) is typing.Literal:
                allowed = typing.get_args(hint)
                val = getattr(self, field_name, None)
                if val not in allowed:
                    errors.append(
                        f"{field_name} must be one of {allowed}, got {val!r}"
                    )

        # Numeric range checks for the v4 k-alternatives engine.
        if self.flow_n_alternatives < 1:
            errors.append(
                f"flow_n_alternatives must be >= 1, got {self.flow_n_alternatives}"
            )
        if self.flow_alternative_penalty_factor < 1.0:
            errors.append(
                f"flow_alternative_penalty_factor must be >= 1.0, got "
                f"{self.flow_alternative_penalty_factor}"
            )

        # v2.4.3: flow_gravity_cap is REQUIRED (>0) when
        # flow_decay = True AND flow_decay_method = "gravity_cap".
        if self.flow_decay and self.flow_decay_method == 'destination_decay':
            print(
                "NOTE: flow_decay_method='destination_decay' is the legacy "
                "Madina-package convention, kept for comparability with older "
                "results. Trip generation in this mode is non-monotonic in "
                "opportunity (adding farther destinations can reduce total "
                "trips) and flow_gravity_cap is ignored. For new analyses "
                "prefer 'gravity_cap'."
            )

        if self.flow_decay and self.flow_decay_method == 'gravity_cap':
            cap = self.flow_gravity_cap
            if isinstance(cap, str):
                spec = cap.strip().lower()
                import re as _re
                m = _re.fullmatch(r"p(\d{1,2}(?:\.\d+)?)", spec)
                if spec == "max" or (m and 0.0 < float(m.group(1)) < 100.0):
                    self.flow_gravity_cap = spec   # normalized; resolved in RunFlow()
                else:
                    errors.append(
                        f"flow_gravity_cap string must be 'max' or a percentile "
                        f"like 'p95' (0 < NN < 100); got {cap!r}."
                    )
            else:
                cap = float(cap)
                if cap <= 0.0:
                    errors.append(
                        f"flow_gravity_cap must be > 0 when "
                        f"flow_decay_method='gravity_cap'; got {cap}.  Set it to the "
                        f"gravity value (sum of destination_weight × distance_decay within "
                        f"search_radius, or destination count if "
                        f"flow_destination_weights=False) at which an origin's trip "
                        f"generation should saturate at 100%, or to a percentile "
                        f"string like 'p95' to derive it automatically."
                    )

        # Access elasticity settings belong to flow_decay_method='gravity_power'.
        if self.flow_decay_method == 'gravity_power':
            def _num(name, required=False, positive=False):
                val = getattr(self, name)
                if val is None or (isinstance(val, str) and not val.strip()):
                    if required:
                        errors.append(
                            f"{name} is required when "
                            f"flow_decay_method='gravity_power'."
                        )
                    setattr(self, name, None)
                    return None
                try:
                    num = float(val)
                except (TypeError, ValueError):
                    num = float('nan')
                if not np.isfinite(num) or (positive and num <= 0.0):
                    errors.append(
                        f"{name} must be a finite number"
                        + (" > 0" if positive else "") + f"; got {val!r}."
                    )
                    return None
                setattr(self, name, num)
                return num

            if not self.flow_decay:
                errors.append(
                    "flow_decay_method='gravity_power' requires flow_decay=True."
                )
            if self.use_nearest_destination:
                errors.append(
                    "flow_decay_method='gravity_power' cannot be combined with "
                    "use_nearest_destination=True: access needs all reachable "
                    "destinations."
                )
            _num('flow_access_elasticity', required=True)
            ref = self.flow_gravity_reference
            if isinstance(ref, str) and ref.strip().lower() == 'auto':
                self.flow_gravity_reference = 'auto'
            elif ref is None or (isinstance(ref, str) and not ref.strip()):
                self.flow_gravity_reference = 'auto'
            else:
                try:
                    num = float(ref)
                except (TypeError, ValueError):
                    num = float('nan')
                if not np.isfinite(num) or num <= 0.0:
                    errors.append(
                        f"flow_gravity_reference must be 'auto' or a number > 0; "
                        f"got {ref!r}."
                    )
                else:
                    self.flow_gravity_reference = num
            lo = _num('flow_access_ratio_min', positive=True)
            hi = _num('flow_access_ratio_max', positive=True)
            if lo is not None and hi is not None and lo > hi:
                errors.append(
                    f"flow_access_ratio_min ({lo}) must not exceed "
                    f"flow_access_ratio_max ({hi})."
                )
        elif self.flow_access_elasticity is not None:
            errors.append(
                f"flow_access_elasticity is set but flow_decay_method="
                f"{self.flow_decay_method!r} ignores it. Set "
                f"flow_decay_method='gravity_power', or leave it blank."
            )

        if self.search_radius <= 0:
            errors.append("search_radius must be > 0")

        ord_col = (self.origin_destination_id_column or '').strip()
        dst_col = (self.destination_id_column or '').strip()
        if ord_col and not dst_col:
            errors.append(
                "origin_destination_id_column is set but destination_id_column is empty — "
                "per-origin routing requires destination_id_column to be set too."
            )

        engine = str(self.flow_engine).strip().lower()
        if engine not in ('k_alternatives', 'aggregate_flow'):
            errors.append(
                f"flow_engine must be 'k_alternatives' or 'aggregate_flow', got {engine!r}"
            )

        track = self.flow_track_origin_edges
        track_on = (track is not None and not isinstance(track, str)) or bool((track or '').strip())
        if track_on and engine != 'aggregate_flow':
            errors.append(
                "flow_track_origin_edges requires flow_engine='aggregate_flow' "
                f"(got {engine!r})."
            )

        # Route-alternatives output (v2.5.2).
        route_col = (self.flow_route_id_column or '').strip()
        if route_col:
            ord_col = (self.origin_destination_id_column or '').strip()
            dst_col = (self.destination_id_column or '').strip()
            if (ord_col and ord_col != route_col) or (dst_col and dst_col != route_col):
                errors.append(
                    f"flow_route_id_column={route_col!r} conflicts with "
                    f"origin_destination_id_column={ord_col!r} / "
                    f"destination_id_column={dst_col!r}.  Set either the "
                    f"route id column OR the two assigned-routing columns, "
                    f"not both."
                )
            else:
                # The route id column drives the existing assigned-routing
                # machinery: same column name in both files.
                self.origin_destination_id_column = route_col
                self.destination_id_column        = route_col
        # NOTE: flow_output_routes with flow_engine='aggregate_flow' is not
        # an error — AggregateFlow.Centrality logs a warning and ignores it
        # (the aggregate engine does not enumerate individual routes).

        ratio = float(self.flow_detour_ratio)
        if ratio < 1.0:
            errors.append(f"flow_detour_ratio must be >= 1.0, got {ratio}")
        buf = float(self.flow_detour_buffer)
        if buf < 0.0:
            errors.append(f"flow_detour_buffer must be >= 0, got {buf}")

        gamma = float(self.flow_detour_power_gamma)
        alpha = float(self.flow_detour_power_alpha)
        if gamma < 0.0:
            errors.append(f"flow_detour_power_gamma must be >= 0, got {gamma}")
        if not (0.0 <= alpha <= 1.0):
            errors.append(f"flow_detour_power_alpha must be in [0, 1], got {alpha}")

        mp = self.flow_route_enumeration_logistic_midpoint
        if isinstance(mp, str):
            if mp.strip().lower() != "auto":
                errors.append(
                    "flow_route_enumeration_logistic_midpoint must be a "
                    f"positive number or 'auto', got {mp!r}"
                )
            kappa = float(self.flow_route_penalty_midpoint_fraction)
            if kappa <= 0.0:
                errors.append(
                    "flow_route_enumeration_logistic_midpoint='auto' requires "
                    f"flow_route_penalty_midpoint_fraction > 0, got {kappa}"
                )
        elif float(mp) < 0.0:
            errors.append(
                f"flow_route_enumeration_logistic_midpoint must be >= 0, got {mp}"
            )

        if (self.flow_decay
                and self.flow_decay_method == 'closest'
                and self.flow_decay_curve == 'logistic'):
            midpoint = float(self.gravity_logistic_midpoint)
            if midpoint <= 0.0:
                errors.append(
                    "flow_decay_curve='logistic' (with flow_decay_method='closest') "
                    "requires gravity_logistic_midpoint > 0 (distance at which the "
                    f"factor = 0.5); got {midpoint!r}."
                )

        # Facility allocation (fa_problem_type / fa_solver Literals are
        # validated by the generic Literal check above).
        # fa_new_facilities = 0 is a valid EVALUATION run: no siting,
        # allocation computed for the existing facilities alone
        # (baseline access / patronage of the existing configuration).
        if int(self.fa_new_facilities) < 0 \
                and self.fa_problem_type in ("max_access", "max_patronage"):
            errors.append(
                f"fa_new_facilities must be >= 0 for "
                f"fa_problem_type='{self.fa_problem_type}' "
                f"(0 = evaluate the existing facilities only); "
                f"got {self.fa_new_facilities}."
            )

        # Detours tool.
        if float(self.detour_pair_radius) <= 0.0:
            errors.append(
                f"detour_pair_radius must be > 0, got {self.detour_pair_radius}")
        if float(self.detour_circuity_threshold) <= 1.0:
            errors.append(
                f"detour_circuity_threshold must be > 1 (network routes are "
                f"never shorter than straight lines), got "
                f"{self.detour_circuity_threshold}")
        if float(self.detour_network_cutoff) <= float(self.detour_circuity_threshold):
            errors.append(
                f"detour_network_cutoff ({self.detour_network_cutoff}) must "
                f"exceed detour_circuity_threshold "
                f"({self.detour_circuity_threshold}) — the search must reach "
                f"at least as far as the flagging threshold.")

        k_new = int(self.flow_k_nearest_destinations)
        k_old = int(self.flow_max_destinations_per_origin)
        if k_new < 0 or k_old < 0:
            errors.append(
                f"flow_k_nearest_destinations / flow_max_destinations_per_origin "
                f"must be >= 0, got new={k_new}, old={k_old}"
            )

        if errors:
            raise ValueError('Settings validation failed:\n' + '\n'.join(errors))

        if self.output_folder is None:
            self.output_folder =  os.path.join(self.data_folder, "Results")



    def Reset(self):
        default = Settings()
        self.__dict__.clear()
        self.__dict__.update(default.__dict__)

    def ToDict(self, compact: bool = True) -> dict:
        """Serialise settings to a plain dict suitable for JSON export.

        Args:
            compact: If True (default), only fields that differ from their
                     default value are included.  If False, all fields are
                     included — useful for documentation / self-describing files.
        """
        import dataclasses as _dc
        _defaults = Settings()
        result = {}
        for f in _dc.fields(self):
            val = getattr(self, f.name)
            default = getattr(_defaults, f.name)
            if compact:
                if isinstance(val, np.ndarray):
                    if np.array_equal(val, default):
                        continue
                else:
                    if val == default:
                        continue
            # JSON-safe conversion
            if f.name == 'knn_weights':
                try:
                    vals = list(val) if val is not None else []
                    result[f.name] = [float(x) for x in vals]
                except (TypeError, ValueError):
                    result[f.name] = [1.0]
            elif isinstance(val, np.ndarray):
                result[f.name] = val.tolist()
            elif isinstance(val, (np.integer, np.floating)):
                result[f.name] = val.item()
            else:
                result[f.name] = val
        return result
