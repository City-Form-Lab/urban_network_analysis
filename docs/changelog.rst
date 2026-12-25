Changelog
=========

This page will track changes in future UNA releases.

.. rubric:: v2.13.0 (contributed by @cammyt5, PR #3)

- **Assigned origin-destination routing for flow.** When
  ``origin_destination_id_column`` and ``destination_id_column`` are
  both set, ``RunFlow()`` on either engine routes each origin only to
  destinations that share its id and sums those pairs into the usual
  edge and node flow. When both are set, ``RunAccessibility()`` and 
  ``RunODM()`` warn and still use every origin and destination.
- **Origin batching for assigned-pair aggregate flow.** Set
  ``flow_od_batch_size`` to a positive origin count and
  ``aggregate_flow`` processes assigned pairs in chunks of that size,
  summing each chunk into the same edge and node flow. ``0`` (the
  default) keeps one pass with all nodes. The setting is ignored 
  unless both id columns are set.
- **Run log file.** Set ``output_log = True`` to write the timed
  logger lines that print to the terminal into
  ``<output_file_name>_log.txt`` in the run output folder. The
  terminal still prints as usual.
  
.. rubric:: v2.12.2

- **Critical log messages are no longer silenced at verbosity 0.**
  Messages logged at level ``v=0`` (Flow task errors, NaN origin/
  destination weight warnings) were suppressed when ``verbosity=0``,
  so a silenced run could hit errors and print nothing. ``v=0`` now
  means "always print"; verbosity 1 and 2 behavior is unchanged.
  (Reported by @cammyt5 in PR #3.)

.. rubric:: v2.12.1

- **Pass-through destination attribution fix (both flow engines).**
  Destination connector arcs were bidirectional, which opened a
  spurious parallel channel across a destination's snap edge via its
  virtual node; both connector arcs carry the snap edge's id, so flow
  routed through the channel was attributed to that edge twice. Any
  destination snapped onto another OD pair's route — even one
  receiving zero trips — inflated that edge's flow (e.g. 12.5
  reported where 10 crossed). Connectors are now one-way into the
  virtual node (still approachable from both snap-edge endpoints; no
  search ever needs to leave a destination node). RESULTS CHANGE on
  edges where a destination lies on other pairs' routes — flows there
  decrease to the correct value.

.. rubric:: v2.12.0

- **AggregateFlow honors ``flow_k_nearest_destinations``.** The
  k-nearest destination cap (previously k_alternatives-only) now works
  identically in the aggregate_flow engine: each origin sends trips to
  at most the *k* nearest reachable destinations, applied before trip
  volumes are computed, so a capped run equals an uncapped run against
  a layer of only those *k* points. With the default ``"closest"``
  decay method the origin's total outflow is unchanged (the nearest
  destination always survives the cap); with ``"gravity_cap"`` the
  gravity sum runs over the kept *k* only. The deprecated alias
  ``flow_max_destinations_per_origin`` is resolved the same way as in
  k_alternatives. No results change unless the cap is set.

.. rubric:: v2.11.1

- **Batch composite now accepts Feather/Parquet join layers.** The
  composite step re-read the join layer (network or origins file)
  with a plain OGR reader, which crashed when the pairing table
  pointed at a ``.feather`` or ``.parquet`` network. It now uses the
  same extension-aware loader as Topology, so all formats UNA can
  load as inputs also work as composite join targets.

.. rubric:: v2.11.0

- **Self-pairs are now always excluded.** When origins and
  destinations come from the same file, a point is never its own
  destination — in both flow engines (no self-trips in Huff splits,
  gravity sums, caps, or nearest-destination selection) and in all
  accessibility engines (Reach / Gravity / KNN count the other
  points only). Previously a point's strongest Huff destination was
  itself at distance 0, and ``use_nearest_destination`` with a shared
  layer sent 100% of trips nowhere. RESULTS CHANGE for every
  same-layer run (e.g. home-to-home trip types): flows increase as
  formerly self-allocated trips are redistributed to real
  destinations. Identity is by file path; separate files with
  identical content remain distinct layers.
- **Snap distance cutoff.** Points farther than
  ``snap_distance_cutoff`` (default 250 network units) from the
  network are dropped with a logged warning instead of silently
  snapping to the nearest edge — guarding against stray geocodes and
  points outside clipped networks. Applies to origins, destinations,
  observers and obstacles; every layer load now logs its
  snap-distance distribution. Set 0 for the old snap-everything
  behavior. RESULTS CHANGE for layers that previously contained
  far-away points.

.. rubric:: v2.10.1

- **Decimal settings no longer truncated in pairing tables.** Six
  continuous settings were declared as integers
  (``search_radius``, ``gravity_logistic_midpoint``,
  ``gravity_plateau``, ``elevation_penalty``, ``turn_threshold``,
  ``turn_penalty``), which made the batch CSV loader truncate decimal
  values — e.g. the calibrated ``elevation_penalty = 3.8`` became 3
  and ``turn_penalty = 34.4`` became 34. All six are now floats;
  direct assignment in scripts was never affected.

.. rubric:: v2.10.0

- **Clusters tool.** New ``RunClusters()`` finds point clusters along
  the network (single-linkage under network distance): a point joins
  a cluster when within ``cluster_radius`` network distance of
  another member; clusters are kept when they satisfy BOTH
  ``cluster_min_points`` and (when set) ``cluster_min_weight`` — the
  weight criterion is new relative to the Rhino toolbox's Clusters
  tool. Outputs the labeled points (``cluster_id``, -1 for
  non-members) and one row per cluster with its member-edge network
  extent as geometry (the streets the cluster occupies, not a convex
  hull). See :doc:`user_guide/run_clusters`.

.. rubric:: v2.9.0

- **Detours tool.** New ``RunDetours()`` finds point pairs whose
  shortest network route far exceeds the straight line between them
  and writes one straight LineString per flagged pair — candidate
  crosswalks, through-block links, and other connectivity gaps. Two
  modes: ``detour_mode="audit"`` (default) pairs every network node
  and segment midpoint within ``detour_pair_radius`` with no input
  files needed; ``detour_mode="od"`` evaluates origins × destinations
  pairs and adds ``o_weight`` / ``d_weight`` / ``criticality``
  columns for ranking. Pairs unreachable within
  ``detour_network_cutoff`` × straight-line are reported as such.
  Network distances use geometric length regardless of
  ``network_weight_column``. See :doc:`user_guide/run_detours`.
- **Route-chain detour scan.** ``flow_detour_scan = True`` on a
  k_alternatives flow run scans every enumerated route (all ranks)
  for point pairs far apart along the walk but close in space, then
  VERIFIES each candidate against the network's true shortest
  distance — a pair is reported only when the network itself offers
  no connection better than the threshold. One line per unique pair
  with ``euclid_d`` / ``network_d`` / ``max_circuity`` /
  ``mean_circuity`` / ``n_routes`` / ``n_od_pairs`` /
  ``total_flow`` (the headline ranking column: predicted trips
  affected). The routes export gains a ``route_flow`` column (each
  route's assigned flow volume).
- **Network cost floor hardened.** The NaN/non-positive fallback for
  custom ``network_weight_column`` values now floors at 0.01 network
  units, so degenerate zero-length geometries can no longer
  re-introduce zero traversal costs.

.. rubric:: v2.8.1

- **Per-OD logistic midpoint is now the default.**
  ``flow_route_enumeration_logistic_midpoint`` defaults to ``"auto"``
  (was ``150.0``): the logistic path penalty now scales to each OD
  pair's own detour budget regardless of ``flow_detour_mode``, instead
  of using one absolute midpoint in meters. Default logistic flow
  results change accordingly; set the midpoint to a number (e.g.
  ``150``) to reproduce pre-2.8.1 behavior. Tutorials 3 and 4 pin the
  legacy value explicitly so their published figures remain exact.

.. rubric:: v2.8.0

- **Power-law detour envelopes.** New ``flow_detour_mode = "power"``
  sets each OD pair's allowed detour *excess* to
  ``gamma * d^alpha`` of its shortest cost ``d``
  (``flow_detour_power_gamma``, ``flow_detour_power_alpha``), so the
  relative detour tolerance declines with trip length as observed in
  GPS route-choice data. Opt-in; ``"ratio"`` remains the default.
- **Per-OD logistic path-penalty midpoint.**
  ``flow_route_enumeration_logistic_midpoint`` now also accepts
  ``"auto"``: the midpoint becomes
  ``flow_route_penalty_midpoint_fraction`` × each pair's allowed
  excess, giving the same relative weight profile at every trip
  length (with fraction 0.5, split weight reaches 0.01 exactly at
  the detour-budget edge). Opt-in; the numeric global midpoint
  remains the default.
- **aggregate_flow logistic parity fix.** The aggregate engine's
  logistic path penalty was missing the midpoint shift and was
  therefore much sharper than k_alternatives' for the same midpoint
  (relative weight ~2 % at the midpoint instead of the documented
  50 %). It now matches the documented convention and the
  k_alternatives implementation: weight 0.99 at zero excess, 0.5 at
  the midpoint, 0.01 at twice the midpoint. Logistic-penalty
  aggregate results change accordingly (flow spreads somewhat
  farther into the envelope); exponential and equal penalties are
  unaffected.

.. rubric:: v2.7.2

- **aggregate_flow: exact shortest-path envelopes fixed.** With
  ``flow_detour_ratio = 1.0`` the admissibility budget equaled the
  shortest cost exactly, and floating-point noise (~1e-10) excluded
  some true shortest-path arcs — fragmenting the path. The detour
  cutoff now carries a micrometer-scale float-safety margin; at
  ratio 1.0 the aggregate engine reproduces the k_alternatives
  shortest-path flows exactly. Results at ratios > 1 are unchanged
  (the margin is far below the network's cost precision).

.. rubric:: v2.7.1

- **Facility Allocation output columns renamed** to the familiar UNA
  metric names: in ``max_access`` and ``min_facilities`` runs the
  per-facility columns are now ``reach`` (was ``demand_served``) and
  ``gravity`` (was ``access_captured``) — they are exactly these
  metrics summarized at the facility, matching the Rhino toolbox's
  Closest Facility tool. ``max_patronage`` outputs keep
  ``demand_served`` (Huff-split pool, not a Reach) and ``patronage``.

.. rubric:: v2.7.0

- **Facility Allocation engine.** New ``RunFacilityAllocation()``
  finds optimal locations for new facilities among candidate sites —
  UNA's take on location-allocation. Two problem types:
  ``max_access`` (place *p* facilities to maximize demand-weighted
  access to the nearest open facility; ArcGIS's *Maximize
  Attendance*) and ``min_facilities`` (fewest facilities covering all
  coverable demand; ArcGIS's *Maximize Coverage + Minimize
  Facilities*). Pre-existing facilities are pinned open via a column
  on the candidates layer (``fa_existing_facilities_column``). Deterministic
  greedy solver (near-optimal, any scale) or exact MILP
  (``fa_solver="exact"``, scipy/HiGHS, with automatic greedy
  fallback). Full impedance support: custom edge costs, elevation,
  turns, obstacles; ``search_radius`` acts as the service cutoff and
  unservable demand is warned about and reported. Outputs join onto
  the candidates and demand layers plus a JSON summary, and the
  selected facilities chain directly into ``RunFlow()`` as a
  destinations layer. A third problem type, ``max_patronage``,
  maximizes total trips generated under the gravity-cap
  trip-generation model with Huff-split per-facility patronage
  (candidate attractiveness via ``destination_weight_column``, as in
  ``RunFlow()``'s Huff model) — roughly
  ArcGIS's *Maximize Market Share*. Batch support:
  ``RunBatch("facility_allocation", pairing_file=...)`` with
  composite output on ``fa_access`` / ``fa_covered``.
  See :doc:`user_guide/run_facility_allocation`.

.. rubric:: v2.6.0

- **Turn-aware aggregate flow.** The ``aggregate_flow`` engine now
  supports ``turns = True`` natively via a line-graph (arc-state)
  search space, sharing the k_alternatives turn parameters and
  conventions. The turn-free code path is unchanged.
- **Automatic percentile gravity caps.**
  ``flow_gravity_cap`` accepts percentile strings (``"p95"``,
  ``"p99"``, ``"max"``); ``RunFlow()`` derives the numeric cap from an
  internal gravity accessibility pass consistent with the run's own
  impedance settings, with a p95→p99→max fallback and full logging.
- **Legacy destination-level decay.**
  ``flow_decay_method = "destination_decay"`` reproduces the Madina
  package's per-destination trip-generation convention, for
  comparability with older results.
- **Network cost fallback.** NaN or non-positive values in a custom
  ``network_weight_column`` now fall back to geometric segment length,
  with a logged warning listing the offending rows.

.. rubric:: Current release

First public release of the UNA Python package. See the
:doc:`getting_started/first_analysis` guide to get started and the
:doc:`user_guide/settings_reference` for the full parameter list.
