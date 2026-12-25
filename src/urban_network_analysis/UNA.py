import numpy as np
import pandas as pd
import geopandas as gpd
from shapely.geometry import Point

from .Topology import Topology
from .Settings import Settings, _json_dumps
from .Logger import Logger
from .Engines.Flow import Flow
from .Engines.AggregateFlow import AggregateFlow
from .Engines.AccessibilityWElevation import AccessibilityWElevation
from .Engines.Accessibility import Accessibility
from .Engines.AccessibilityWTurns import AccessibilityWTurns
from .Engines.Base import resolve_output_folder, write_gdf_outputs


import os
import json
import copy
import multiprocessing as mp
from contextlib import contextmanager

class UNA:

    topology: Topology
    settings: Settings
    accessibility = None
    flow = None
    composite_result = None  # populated by RunBatch when a row requests batch_composite_output

    has_centrality_results = False
    has_flow_results = False

    # Batch composite-output metric groupings (used by RunBatch's composite
    # feature — joining several rows' results into one file + sum column).
    # Extend these sets (and the Literal in Settings.batch_composite_result_column)
    # when adding new metrics.
    _COMPOSITE_PER_ORIGIN_METRICS = {"reach", "gravity_exponential",
                                      "gravity_logistic", "knn_access",
                                      "fa_access", "fa_covered"}
    _COMPOSITE_PER_EDGE_METRICS   = {"edge_flow"}
    _COMPOSITE_PER_NODE_METRICS   = {"node_flow"}

    def __init__(self, verbosity: int = 1):
        self.topology = Topology()
        self.accessibility = None
        self.flow = None
        self.composite_result = None
        self.settings = Settings()
        self.settings.Reset()
        self.settings.logger_verbosity = verbosity
        self.topology.logger.verbosity = verbosity
        self.projects = []

        self.has_flow_results = False
        self.has_centrality_results = False

        # I am using topology logger for logging in UNA, so that all logs are centralized in one place and can be easily accessed and exported if needed.
        self.topology.logger.log('UNA', "UNA instance created. Topology and Settings initialized", v=1)

        self.projects = []  # Initialize the project settings list

        
    def PrintSettings(self) -> None:
                
        print("\nCurrent Settings:")
        for key, value in self.settings.__dict__.items():
            print(f"{key}: {value} (type: {type(value).__name__})")

        print("\nTo modify settings, you can directly set attributes on the UNA instance's settings object. For example:")
        print("una.settings.data_folder = r'.\\Data'")

    def LoadSettings(self, file_path: str = None) -> None:
        # Placeholder for loading settings from a file or other source
        # For now, we will just return the current settings instance
        if file_path:
            self.settings = Settings()
            self.settings.Load(file_path)
    
        self.topology.logger.log('UNA', f"Settings loaded from {file_path}", v=1)

    def SaveSettings(self, file_path: str = None) -> None:
        # Placeholder for saving settings to a file or other destination
        self.settings.Save(file_path)

    def DataValidation(self) -> None:

        raise NotImplementedError("DataValidation() is not implemented yet. This function will check if the data and settings are valid before running calculations. It will check for common issues such as missing files, mismatched CRS, missing weight columns, etc.")

        # optoinal function to validate data before building topology and running calculations
        # checks if crs matching between network, origins and destinations
        # checks if weight columns exist in the data
        # checks if types so that network is linestrings, origins and destinations are points, etc.
        # checkc numeric values (e.g. if radius is positive, if weights are non-negative, etc.)
        
        self.topology.AddNetwork(self.settings)
        self.topology.AddOrigins(self.settings)
        self.topology.AddDestinations(self.settings)
        self.topology.BuildTopology()

        self.topology.Evaluate()

    def RunBatch(self, analysis: str, pairing_file: str = None) -> None:
        """Run an analysis (accessibility or flow) for every entry in self.projects.

        A "project" in UNA is a saved list of Settings snapshots (this method's
        self.projects list). An "analysis" is which engine family each row
        represents — "accessibility" or "flow" — so calling `RunBatch("flow")`
        runs every project row as a Flow analysis.  See DESIGN.md § Terminology.

        If pairing_file is provided, self.projects is replaced by loading that
        file first.  Accepts .csv, .tsv, or .json (array exported by
        ExportProjectAsJSON / ExportProjectAsCSV).  When no file is given,
        whatever is already in self.projects is used — build it with
        SaveSettingsToProject() first.

        Args:
            analysis:     "accessibility" or "flow"
            pairing_file: optional path to a .csv / .tsv / .json batch file
        """
        analysis = analysis.lower().strip()
        if analysis not in ('accessibility', 'flow', 'facility_allocation'):
            raise ValueError(
                f"Unknown analysis '{analysis}'. Use 'accessibility', "
                f"'flow', or 'facility_allocation'."
            )

        # Script-level fallback: an output_folder configured on the UNA
        # instance BEFORE calling RunBatch (e.g. the OUTPUT_FOLDER
        # constant in UNA_Batch.py) applies to every row that does not
        # set its own.  Precedence: row value > script value >
        # <data_folder>/Results.  Note data_folder is deliberately NOT
        # given a script-level override: pairing-CSV rows resolve their
        # relative paths from the CSV's own directory — the documented
        # convention — regardless of the instance's data_folder.
        script_output_folder = (self.settings.output_folder or '').strip() or None

        if pairing_file:
            self.projects = []
            file_dir = os.path.dirname(os.path.abspath(pairing_file))
            ext = os.path.splitext(pairing_file)[1].lower()

            if ext == '.json':
                with open(pairing_file, 'r', encoding='utf-8') as f:
                    raw_rows = json.load(f)
                if not isinstance(raw_rows, list):
                    raise ValueError("JSON project file must contain a top-level array of settings objects.")
            else:
                sep = '\t' if ext == '.tsv' else ','
                raw_rows = pd.read_csv(pairing_file, sep=sep, dtype=str).to_dict('records')

            for row in raw_rows:
                s = Settings()
                s.ApplyRow(row)
                if not (s.data_folder or '').strip():
                    s.data_folder = file_dir
                self.projects.append(s)

            self.topology.logger.log('RunBatch', f"Loaded {len(self.projects)} settings from {pairing_file}", v=1)

        if not self.projects:
            raise RuntimeError("No settings to run — provide a pairing_file or call SaveSettingsToProject() first to populate the batch list.")

        self.topology.logger.log('RunBatch', f"Running {analysis} — {len(self.projects)} settings", v=1)

        self._init_batch_compositor()

        for i, s in enumerate(self.projects):
            self.settings = s

            if not (self.settings.output_folder or '').strip():
                self.settings.output_folder = script_output_folder or \
                    os.path.join(self.settings.data_folder, "Results")

            missing = [f for f in ('network_file', 'origins_file', 'destinations_file')
                       if not (getattr(self.settings, f, None) or '').strip()]
            if missing:
                self.topology.logger.log('RunBatch', f"Row {i+1}/{len(self.projects)}: skipped — missing required fields: {missing}", v=1)
                continue

            if self.settings.output_file_name == "Results":
                self.settings.output_file_name = self.settings.name

            self.topology.logger.log('RunBatch', f"Row {i+1}/{len(self.projects)}: '{self.settings.name}'", v=1)

            if analysis == 'flow':
                self.RunFlow()
                engine = self.flow
            elif analysis == 'facility_allocation':
                self.RunFacilityAllocation()
                engine = self.facility_allocation
            else:
                self.RunAccessibility()
                engine = self.accessibility

            self._capture_batch_row(s, engine)

        self._finalize_batch_composite()

    def _begin_run_log(self, folder_prefix: str = "") -> None:
        """Apply logger_verbosity and, if output_log, tee logger lines to a text file.

        Resolves the run output folder (including the timestamp subfolder
        when output_wStamp is True) so the log sits with the other outputs.

        Drops any folder pin left by a previous run or a direct export.
        Do not nest ``_run_logging``: an inner begin would discard the
        outer pin.
        """
        self.settings._run_output_folder = None
        self.topology.logger.verbosity = self.settings.logger_verbosity
        output_folder = resolve_output_folder(self.settings, folder_prefix)
        if not self.settings.output_log:
            return
        file_name = self.settings.output_file_name or "Results"
        path = os.path.join(output_folder, f"{file_name}_log.txt")
        self.topology.logger.start_file(path)
        self.topology.logger.log("UNA", f"Writing log to {path}", v=1)

    def _end_run_log(self) -> None:
        self.topology.logger.close_file()
        self.settings._run_output_folder = None

    @contextmanager
    def _run_logging(self, folder_prefix: str = ""):
        self._begin_run_log(folder_prefix)
        try:
            yield
        finally:
            self._end_run_log()

    def RunAccessibility(self) -> None:

        # Build topology based on settings

        self.has_centrality_results = False

        self.settings.Validation()

        with self._run_logging("accessibility_"):
            self.topology.AddNetwork(self.settings)
            self.topology.AddOrigins(self.settings)
            self.topology.AddDestinations(self.settings)

            # Obstacles add a cost penalty to traversing specific edges or nodes.
            # They affect routing in all accessibility engines — a blocked path or
            # construction site raises the effective travel cost through that edge.
            # Observers are NOT loaded here: they are passive flow counters that
            # only make sense when full paths are enumerated (RunFlow).
            if (self.settings.obstacle_points_file or '').strip():
                self.topology.AddObstacles(self.settings)

            has_model = False

            # Accessibility engines still score every origin against every
            # destination. Warn here, not inside the engines, so RunFlow's
            # gravity-cap pass (which constructs the same engines) stays quiet.
            self._warn_if_accessibility_ignores_assigned_pairs("UNA Accessibility")

            if self.settings.turns:
                if not self.settings.elevation:
                    self.topology.logger.log(
                        "UNA Accessibility",
                        f"Using AccessibilityWTurns with turn penalties (threshold={self.settings.turn_threshold}, penalty={self.settings.turn_penalty})",
                        v=1,
                    )
                else:
                    self.topology.logger.log(
                        "UNA Accessibility",
                        f"Using AccessibilityWTurns with turn penalties and elevation (turn threshold={self.settings.turn_threshold}, turn penalty={self.settings.turn_penalty}, elevation penalty={self.settings.elevation_penalty})",
                        v=1,
                    )

                self.settings.cluster_parallel = True

                n_origins = len(self.topology.origins.geometry)

                NUM_THREADS = max(1, mp.cpu_count() - 1)
                self.settings.cluster_workers = NUM_THREADS
                self.settings.clasters = max(1, min(NUM_THREADS, n_origins))

                self.accessibility = AccessibilityWTurns(self.topology, self.settings)
            else:
                # AccessibilityWElevation is used for all non-turn cases:
                #   elevation=True  → directional weights with elevation_penalty
                #   elevation=False → elevation_penalty=0, falls back to symmetric
                #                     weights, equivalent to the base Accessibility engine
                # This gives obstacle support (partial-edge corrections) in all cases.
                if self.settings.elevation:
                    self.topology.logger.log(
                        "UNA Accessibility",
                        f"Using AccessibilityWElevation (elevation penalty={self.settings.elevation_penalty})",
                        v=1,
                    )
                else:
                    self.topology.logger.log(
                        "UNA Accessibility",
                        "Using AccessibilityWElevation (no elevation — symmetric weights)",
                        v=1,
                    )
                self.accessibility = AccessibilityWElevation(self.topology, self.settings)

            self.accessibility.Centrality(self.settings)

            self.has_centrality_results = True

            if self.settings.output_folder is None:
                self.settings.output_folder =  os.path.join(self.settings.data_folder, "Results")

            if self.has_centrality_results:
                self.accessibility.ExportAccessibilityResults(self.settings, folder_prefix="accessibility_", file_name=self.settings.output_file_name)

            # should i clean up the topology and accessibility results from memory after export? maybe not, as user might want to run flow after centrality and it would be good to have the topology already built. I can always add a function to clear results from memory if needed.

    def _warn_if_accessibility_ignores_assigned_pairs(self, event: str) -> None:
        """Log when a shared origin-destination id will not filter this run.

        Both id columns together mean the user asked for assigned pairs.
        Accessibility and the OD matrix still use every origin and every
        destination. ``destination_id_column`` alone is only a label.
        """
        ord_col = (self.settings.origin_destination_id_column or "").strip()
        dst_col = (self.settings.destination_id_column or "").strip()
        if not (ord_col and dst_col):
            return
        self.topology.logger.log(
            event,
            "WARNING: origin_destination_id_column and destination_id_column "
            "are set, but this analysis does not filter origin-destination "
            "pairs. The ids are ignored and every origin is scored against "
            "every destination. Assigned pairs are honored by RunFlow().",
            v=1,
        )

    def _ResolveGravityCap(self) -> None:
        """Resolve a percentile-string flow_gravity_cap ("p95", "max")
        into a numeric cap.

        Runs a gravity accessibility pass with the SAME engine dispatch
        as RunAccessibility (AccessibilityWTurns when settings.turns,
        else AccessibilityWElevation), so the derived cap reflects the
        same network, radius, beta, turn and elevation costs as the
        flow run that follows. The percentile is taken over ALL origins
        (zeros included), matching the manual cap-derivation workflow.
        A p95 -> p99 -> max fallback cascade is applied when the
        requested percentile is 0. The resolved value is logged and
        written back to settings.flow_gravity_cap (provenance: saved
        settings echo the number actually used), and also stored on
        self.resolved_gravity_cap.

        NOTE (scenario runs): derive the cap on the baseline network
        and pin the resolved number in the scenario leg; letting both
        legs auto-derive changes the trip-generation basis between them.
        """
        spec = str(self.settings.flow_gravity_cap).strip().lower()

        self.topology.logger.log(
            "UNA Flow",
            f"flow_gravity_cap='{spec}': deriving cap from a gravity "
            f"accessibility pass (turns={self.settings.turns}, "
            f"elevation={self.settings.elevation}).", v=1,
        )

        if self.settings.turns:
            self.settings.cluster_parallel = True
            n_origins = len(self.topology.origins.geometry)
            NUM_THREADS = max(1, mp.cpu_count() - 1)
            self.settings.cluster_workers = NUM_THREADS
            self.settings.clasters = max(1, min(NUM_THREADS, n_origins))
            acc = AccessibilityWTurns(self.topology, self.settings)
        else:
            acc = AccessibilityWElevation(self.topology, self.settings)
        acc.Centrality(self.settings)

        if str(self.settings.flow_decay_curve).strip().lower() == "logistic":
            gravity = np.asarray(acc.gravity_logistic, dtype=np.float64)
            curve_used = "gravity_logistic"
        else:
            gravity = np.asarray(acc.gravity_exponential, dtype=np.float64)
            curve_used = "gravity_exponential"
        gravity = gravity[np.isfinite(gravity)]
        if gravity.size == 0:
            self.topology.logger.log(
                "UNA Flow",
                "WARNING: auto gravity cap: the gravity accessibility pass "
                "produced no finite values. This O-D pair generates no "
                "trips; the run continues and will output zero flow.", v=1,
            )
            self.settings.flow_gravity_cap = 1.0
            self.resolved_gravity_cap = {
                "spec": spec, "used": "none (no finite gravity)",
                "value": 1.0, "metric": curve_used, "n_origins": 0,
            }
            return

        def _value_for(s: str) -> float:
            if s == "max":
                return float(gravity.max())
            return float(np.percentile(gravity, float(s[1:])))

        # Requested spec first, then the p99 -> max fallback cascade
        # (matching the manual cap-derivation convention).
        cascade = [spec]
        if spec != "max":
            if spec != "p99":
                cascade.append("p99")
            cascade.append("max")
        cap, used = 0.0, spec
        for s in cascade:
            cap = _value_for(s)
            used = s
            if cap > 0.0:
                break
        if cap <= 0.0:
            # Even "max" is 0: no origin reaches any destination within
            # search_radius under the current impedance settings, so this
            # O-D pair generates no trips whatever the cap. Warn and use a
            # placeholder cap of 1.0 — the flow run proceeds and produces
            # an all-zero result, so a batch continues past this row.
            self.topology.logger.log(
                "UNA Flow",
                f"WARNING: auto gravity cap: {curve_used} is 0 for every "
                f"origin (no origin reaches any destination within "
                f"search_radius under the current impedance settings). "
                f"This O-D pair generates no trips; the run continues and "
                f"will output zero flow. Remove the row or revisit the "
                f"inputs to silence this warning.", v=1,
            )
            self.settings.flow_gravity_cap = 1.0
            self.resolved_gravity_cap = {
                "spec": spec, "used": "none (unreachable)", "value": 1.0,
                "metric": curve_used, "n_origins": int(gravity.size),
            }
            return

        cap = round(cap, 4)
        self.settings.flow_gravity_cap = cap
        self.resolved_gravity_cap = {
            "spec": spec, "used": used, "value": cap,
            "metric": curve_used, "n_origins": int(gravity.size),
        }
        self.topology.logger.log(
            "UNA Flow",
            f"Auto gravity cap resolved: {used} of {curve_used} over "
            f"{gravity.size:,} origins = {cap}"
            + (f" (requested {spec} was 0; fell back to {used})" if used != spec else "")
            + ".", v=1,
        )

    def RunODM(
        self,
        format: str = "Sqlite",
        speed: float = 5.0,
        file_name: str = None,
    ) -> None:
        """Compute and export an origin-destination distance/duration matrix.

        Completely independent — builds its own network topology and engine.
        Does not require RunAccessibility() to have been called first.

        Requires settings.origin_uid_column and settings.destination_id_column
        to be set so the output rows are labelled with real identifiers.

        Args:
            format:        Output format — "Sqlite", "feather", "csv", or "tsv".
            speed: Walking speed in km/h used to compute duration column.
            file_name:     Output file stem; defaults to settings.output_file_name.
        """
        orig_uid = (self.settings.origin_uid_column or '').strip()
        dest_id  = (self.settings.destination_id_column or '').strip()
        if not orig_uid:
            raise ValueError("RunODM requires settings.origin_uid_column to be set.")
        if not dest_id:
            raise ValueError("RunODM requires settings.destination_id_column to be set.")

        self.settings.Validation()

        with self._run_logging("ODM_"):
            self.topology.AddNetwork(self.settings)
            self.topology.AddOrigins(self.settings)
            self.topology.AddDestinations(self.settings)

            # Obstacles add a cost penalty to traversing specific edges or
            # nodes and therefore belong in an OD cost matrix just as they
            # do in accessibility and flow runs. Same conditional load as
            # RunAccessibility / RunFlow.
            if (self.settings.obstacle_points_file or '').strip():
                self.topology.AddObstacles(self.settings)

            # OD_Matrix() needs graph_engine on the main instance — force single-threaded
            self.settings.cluster_parallel = False

            self._warn_if_accessibility_ignores_assigned_pairs("RunODM")

            if self.settings.turns:
                self.topology.logger.log("RunODM", f"Using AccessibilityWTurns (turn threshold={self.settings.turn_threshold}, penalty={self.settings.turn_penalty})", v=1)
                engine = AccessibilityWTurns(self.topology, self.settings)
            elif self.settings.elevation:
                self.topology.logger.log("RunODM", f"Using AccessibilityWElevation (elevation penalty={self.settings.elevation_penalty})", v=1)
                engine = AccessibilityWElevation(self.topology, self.settings)
            else:
                self.topology.logger.log("RunODM", "Using Accessibility engine", v=1)
                engine = AccessibilityWElevation(self.topology, self.settings)

            if self.settings.output_folder is None:
                self.settings.output_folder = os.path.join(self.settings.data_folder, "Results")

            engine.OD_Matrix(search_radius=self.settings.search_radius)
            engine.ExportODM(
                self.settings,
                folder_prefix="ODM_",
                file_name=file_name or self.settings.output_file_name,
                format=format,
                speed=speed,
            )

    def RunFlow(self) -> None:

        self.has_flow_results = False

        self.settings.Validation()

        with self._run_logging("flow_"):
            # clasters

            self.topology.AddNetwork(self.settings)
            self.topology.AddOrigins(self.settings)
            self.topology.AddDestinations(self.settings)

            if (self.settings.observer_points_file or '').strip():
                self.topology.AddObservers(self.settings)

            if (self.settings.obstacle_points_file or '').strip():
                self.topology.AddObstacles(self.settings)

            # Choose most optimal model for calculation based on settings and data size

            n_origins =  len(self.topology.origins.geometry)

            NUM_THREADS     = max(1, mp.cpu_count() - 1)
            n_clusters      = max(1, min(NUM_THREADS, n_origins))
            self.topology.BuildClusters(n_clusters, self.settings.search_radius)

            self.topology.logger.log("UNA Flow", f"Running Flow with {n_clusters} clusters and {NUM_THREADS} threads.", v=1)

            # Auto gravity cap: when flow_gravity_cap is a percentile string
            # ("p95", "p99", "max"), derive the numeric cap from a gravity
            # accessibility pass over this run's own origins/destinations/
            # network before dispatching the flow engine.
            if (self.settings.flow_decay
                    and str(self.settings.flow_decay_method).strip().lower() == "gravity_cap"
                    and isinstance(self.settings.flow_gravity_cap, str)):
                self._ResolveGravityCap()


            # Store the engine on `self` so RunBatch (and any other post-run
            # inspection — e.g., _capture_batch_row's composite-output capture)
            # can find its result attributes (edge_flow, edge_flow_AB/BA, node_flow, …).
            # This mirrors what RunAccessibility does with self.accessibility.
            #
            # Engine dispatch (settings.flow_engine):
            #   "k_alternatives" (default) — path-enumerating Flow engine.
            #   "aggregate_flow"           — marginal-flow AggregateFlow;
            #                                 scales to state-wide analyses.
            # Both engines populate the same result attributes
            # (edge_flow / edge_flow_AB / edge_flow_BA / node_flow), so
            # every downstream consumer works unchanged.
            if self.settings.flow_engine == "aggregate_flow":
                self.flow = AggregateFlow(self.topology)
            else:
                self.flow = Flow(self.topology)


            self.flow.Centrality(self.settings)

            if self.settings.output_folder is None:
                self.settings.output_folder =  os.path.join(self.settings.data_folder, "Results")

            self.flow.ExportFlowResult(
                settings      = self.settings,
                folder_prefix = "flow_",
                file_name     = self.settings.output_file_name,
            )

            # Route-chain detour scan (k_alternatives only).
            if self.settings.flow_detour_scan:
                if self.settings.flow_engine != "k_alternatives":
                    self.topology.logger.log(
                        "Detours",
                        "WARNING: flow_detour_scan requires "
                        "flow_engine='k_alternatives' (the aggregate engine "
                        "enumerates no discrete routes) — scan skipped.", v=1)
                else:
                    from .Tools.Detours import Detours
                    from .Engines.Base import write_gdf_outputs
                    self.detour_scan = Detours(self.topology).ScanRoutes(
                        self.settings, self.flow._route_records)
                    write_gdf_outputs(
                        self.detour_scan, self.settings,
                        self.flow.last_output_folder,
                        (self.settings.output_file_name or "flow") + "_detour_scan",
                        self.topology.logger, "Detours", desc="route-detour-scan")

    def RunDetours(self) -> None:
        """Find point pairs whose network route far exceeds the straight line.

        detour_mode="od": evaluates origins_file x destinations_file
        pairs within settings.detour_pair_radius (straight-line).
        detour_mode="audit" (default): network-permeability audit over
        all network nodes (plus segment midpoints by default),
        optionally clipped to settings.detour_study_area_file; the
        origins/destinations files are ignored.

        A pair is flagged when network distance exceeds
        detour_circuity_threshold x straight-line distance; searches
        stop at detour_network_cutoff x straight-line (beyond that the
        pair is reported unreachable). Network distances use GEOMETRIC
        length regardless of network_weight_column.

        Output: detours.* — one straight LineString per (flagged) pair
        with o_id, d_id, euclid_d, network_d, circuity, flagged,
        unreachable (+ o_weight / d_weight / criticality in O-D mode).
        """
        self.settings.Validation()

        od_mode = str(self.settings.detour_mode).strip().lower() == "od"
        if od_mode:
            for f in ("origins_file", "destinations_file"):
                if not (getattr(self.settings, f) or '').strip():
                    raise ValueError(
                        f"detour_mode='od' requires {f} to be set "
                        f"(use detour_mode='audit' for the no-input "
                        f"network audit).")

        with self._run_logging("detours_"):
            self.topology.AddNetwork(self.settings)
            if od_mode:
                self.topology.AddOrigins(self.settings)
                self.topology.AddDestinations(self.settings)

            from .Tools.Detours import Detours
            self.detours = Detours(self.topology)
            self.detours.Compute(self.settings)

            if self.settings.output_folder is None:
                self.settings.output_folder = os.path.join(self.settings.data_folder, "Results")

            file_name = self.settings.output_file_name
            if not file_name or file_name == "Results":
                file_name = "detours"
            self.detours.Export(self.settings, folder_prefix="detours_",
                                file_name=file_name)

    def RunClusters(self) -> None:
        """Network single-linkage clustering of the origins layer.

        A point joins a cluster when it is within
        settings.cluster_radius NETWORK distance (geometric length) of
        at least one other member; a cluster is kept when it has at
        least cluster_min_points members AND (when cluster_min_weight
        > 0) at least that sum of origin weights.

        Outputs: <name>_points.* (input points with cluster_id, -1 for
        non-members, plus cluster_size / cluster_weight) and
        <name>_clusters.* (one row per cluster with n_points,
        weight_sum, n_edges, extent_length and the dissolved
        member-edge network extent as geometry).
        """
        self.settings.Validation()

        with self._run_logging("clusters_"):
            self.topology.AddNetwork(self.settings)
            self.topology.AddOrigins(self.settings)

            from .Tools.Clusters import Clusters
            self.clusters = Clusters(self.topology)
            self.clusters.Compute(self.settings)

            if self.settings.output_folder is None:
                self.settings.output_folder = os.path.join(self.settings.data_folder, "Results")

            file_name = self.settings.output_file_name
            if not file_name or file_name == "Results":
                file_name = "clusters"
            self.clusters.Export(self.settings, folder_prefix="clusters_",
                                 file_name=file_name)

    def RunFacilityAllocation(self) -> None:
        """Optimal facility siting among candidate locations.

        Demand = origins layer (origin_weight_column), candidates =
        destinations layer, existing facilities marked by a truthy
        value in settings.fa_existing_facilities_column. search_radius is the
        service cutoff; travel is evaluated towards the facility.
        See settings fa_problem_type / fa_new_facilities / fa_solver.

        Outputs: <name>_facilities.* (selection columns joined on the
        candidates layer), <name>_demand.* (allocation columns joined
        on the origins layer), <name>_summary.json.
        """
        self.settings.Validation()

        with self._run_logging("facility_allocation_"):
            self.topology.AddNetwork(self.settings)
            self.topology.AddOrigins(self.settings)
            self.topology.AddDestinations(self.settings)

            # Obstacles raise traversal costs for this engine exactly as
            # they do for flow/accessibility. Observers are flow-only.
            if (self.settings.obstacle_points_file or '').strip():
                self.topology.AddObstacles(self.settings)

            from .Engines.FacilityAllocation import FacilityAllocation
            self.facility_allocation = FacilityAllocation(self.topology)
            self.facility_allocation.Centrality(self.settings)

            if self.settings.output_folder is None:
                self.settings.output_folder = os.path.join(self.settings.data_folder, "Results")

            self.facility_allocation.ExportFacilityAllocationResults(
                settings      = self.settings,
                folder_prefix = "facility_allocation_",
                file_name     = self.settings.output_file_name,
            )

    ## HELPER FUNCTIONS

    def ConvertProject_csv_to_json(
        self,
        csv_file: str,
        json_file: str = None,
        compact: bool = True,
    ) -> None:
        """Convert a project pairing CSV/TSV to a JSON array of settings objects.

        Each row becomes one element in the JSON array containing only the
        settings values that were present in that row.

        Args:
            csv_file:  Path to the pairing CSV or TSV file.
            json_file: Output path.  Defaults to the same path as csv_file
                       with a .json extension.
            compact:   If True (default), each object contains only fields
                       that differ from their default value.  If False, every
                       settings field is written out — useful for documentation.

        Returns:
            The path to the written JSON file.
        """
        sep = '\t' if csv_file.lower().endswith('.tsv') else ','
        rows = pd.read_csv(csv_file, sep=sep, dtype=str).to_dict('records')
        csv_dir = os.path.dirname(os.path.abspath(csv_file))

        project_list = []
        for row in rows:
            s = Settings()
            s.ApplyRow(row)
            if not (s.data_folder or '').strip():
                s.data_folder = csv_dir
            project_list.append(s.ToDict(compact=compact))

        if json_file is None:
            base = os.path.splitext(csv_file)[0]
            json_file = base + ("_compact" if compact else "_verbose") + ".json"

        os.makedirs(os.path.dirname(os.path.abspath(json_file)), exist_ok=True)
        with open(json_file, 'w', encoding='utf-8') as f:
            f.write(_json_dumps(project_list, indent=2))

        self.topology.logger.log('ConvertProject', f"Wrote {len(project_list)} rows → {json_file}", v=1)

    def SaveSettingsToProject(self) -> None:
        self.projects.append(copy.deepcopy(self.settings))

    def ClearProject(self) -> None:
        self.projects = []  



    def ExportProjectAsJSON(
        self,
        folder: str = None,
        file_name: str = "project",
        compact: bool = True,
    ) -> None:
        """Export the project settings list to a JSON file.

        Args:
            folder:    Output folder. Defaults to the current working directory.
            file_name: File name without extension.
            compact:   If True (default), only non-default fields are written.
        """
        if not self.projects:
            raise RuntimeError("No settings in project list — call SaveSettingsToProject() first.")

        out_folder = folder or os.getcwd()
        os.makedirs(out_folder, exist_ok=True)
        fname = file_name if os.path.splitext(file_name)[1] else file_name + ".json"
        path = os.path.join(out_folder, fname)
        data = [s.ToDict(compact=compact) for s in self.projects]
        with open(path, 'w', encoding='utf-8') as f:
            f.write(_json_dumps(data, indent=2))
        self.topology.logger.log('ExportProject', f"Wrote {len(self.projects)} rows → {path}", v=1)

    def ExportProjectAsCSV(
        self,
        file_name: str = "project",
    ) -> None:
        """Export the project settings list to a CSV file.

        NOTE: The CSV is written to settings.data_folder so the project file
        stays alongside the data files it references. Set settings.data_folder
        before calling if you need a specific output location.

        Args:
            file_name: File name without extension.
        """
        if not self.projects:
            raise RuntimeError("No settings in project list — call SaveSettingsToProject() first.")

        out_folder = self.settings.data_folder or os.getcwd()
        os.makedirs(out_folder, exist_ok=True)
        fname = file_name if os.path.splitext(file_name)[1] else file_name + ".csv"
        path = os.path.join(out_folder, fname)
        # Collect the union of columns that are non-default in at least one row,
        # then export all rows using only those columns (filling defaults where needed).
        # Result: minimal consistent column set — no unused columns, no NaN gaps.
        compact_rows = [s.ToDict(compact=True)  for s in self.projects]
        verbose_rows = [s.ToDict(compact=False) for s in self.projects]
        used_keys = {k for row in compact_rows for k in row} - {'data_folder'}
        trimmed = [{k: row[k] for k in used_keys} for row in verbose_rows]
        pd.DataFrame(trimmed).to_csv(path, index=False)
        self.topology.logger.log('ExportProject', f"Wrote {len(self.projects)} rows → {path}", v=1)





    def ConvertGeoJson_to_Feather(self, geojson_file, feather_file):
        # Optional helper function to convert GeoJSON files to Feather format for faster loading in future runs
        raise NotImplementedError("ConvertGeoJson_to_Feather() is not implemented yet. This function will read a GeoJSON file, extract the relevant attributes and geometry, and save them in Feather format for faster loading in future runs.")

    # ──────────────────────────────────────────────────────────────────
    # RunBatch internals — composite-output feature (joining several
    # RunBatch rows' results into one file + sum column). Private,
    # single-caller helpers; kept separate from RunBatch for testability
    # but grouped at the bottom of the file since nothing outside
    # RunBatch calls them.
    # ──────────────────────────────────────────────────────────────────

    def _init_batch_compositor(self) -> None:
        """Reset composite-output state when at least one pairings row asks
        for it. Nothing else in the batch loop changes when the flag is off."""
        self._composite_active        = any(s.batch_composite_output for s in self.projects)
        self._composite_captured       = []    # list of (column_name, np.ndarray, metric, join_path)
        self.composite_result          = None  # first composite gdf; public, mirrors self.flow/self.accessibility
        self.composite_results         = []    # list of (group_name, gdf) — one per join target
        if self._composite_active:
            self.topology.logger.log(
                'RunBatch',
                "Batch composite output requested — a joint file will be "
                "written after all rows complete.",
                v=1,
            )

    def _capture_batch_row(self, row_settings: Settings, engine) -> None:
        """Copy the row's configured engine attribute into the composite accumulator."""
        if not (self._composite_active and row_settings.batch_composite_output):
            return

        attr = row_settings.batch_composite_result_column
        # NOTE: this getattr IS meaningful — the engine may not carry the
        # requested attribute (e.g. user picked 'edge_flow' but ran
        # accessibility). Engine-capability check, not a Settings fallback.
        arr = getattr(engine, attr, None)
        if arr is None:
            self.topology.logger.log(
                'RunBatch',
                f"Row '{row_settings.name}': engine has no attribute '{attr}'; "
                f"row skipped from composite.",
                v=1,
            )
            return

        arr = np.asarray(arr).flatten()
        prefix   = row_settings.batch_composite_column_prefix
        col_name = f"{prefix}{attr}_{row_settings.name}" if prefix else f"{attr}_{row_settings.name}"

        # Resolve this row's join target. Rows with different join targets
        # (e.g. different origins files) form separate composite groups —
        # one composite output is written per group.
        if attr in self._COMPOSITE_PER_ORIGIN_METRICS:
            join_path = os.path.normpath(os.path.join(row_settings.data_folder, row_settings.origins_file))
        elif attr in self._COMPOSITE_PER_EDGE_METRICS:
            join_path = os.path.normpath(os.path.join(row_settings.data_folder, row_settings.network_file))
        else:  # per-node metric — joined onto topology nodes
            join_path = None
        self._composite_captured.append((col_name, arr.copy(), attr, join_path))

        self.topology.logger.log(
            'RunBatch',
            f"Row '{row_settings.name}': captured '{col_name}' "
            f"({len(arr)} values, min={arr.min():.3f}, max={arr.max():.3f}).",
            v=2,
        )

    def _finalize_batch_composite(self) -> None:
        """After every row finishes, build and write the composite (if any row asked for one)."""
        if self._composite_active and self._composite_captured:
            self._compute_batch_composite()
            self._export_batch_composite()

    def _compute_batch_composite(self) -> None:
        """Group captured columns by join target; build one composite per group.

        Rows sharing the same origins file (per-origin metrics) or the
        same network file (per-edge metrics) join into one composite.
        A pairing table with several distinct origin layers therefore
        yields several composite outputs — one per origin layer — each
        with its own sum column.
        """
        if not self._composite_captured:
            raise ValueError(
                "No composite rows captured. Set settings.batch_composite_output "
                "= True on at least one pairings row before calling RunBatch."
            )

        # Group captured columns by join target, preserving capture order.
        groups: dict[str | None, list[tuple[str, np.ndarray]]] = {}
        for col, arr, metric, join_path in self._composite_captured:
            groups.setdefault(join_path, []).append((col, arr))

        self.composite_results = []
        sum_col = self.settings.batch_composite_sum_column_name

        for join_path, cols in groups.items():
            if join_path is None:   # per-node metrics — joined onto topology nodes
                gdf = self._build_composite_nodes_gdf()
                group_name = "nodes"
                src_desc = "topology.network node_points"
            else:
                # Extension-aware reader (handles .feather/.parquet as well
                # as OGR formats), same loader Topology uses internally.
                gdf = Topology._get_gdf(join_path, keep_columns=None)
                group_name = os.path.splitext(os.path.basename(join_path))[0]
                src_desc = join_path

            for col, arr in cols:
                if len(arr) != len(gdf):
                    raise ValueError(
                        f"Composite length mismatch: column '{col}' has "
                        f"{len(arr)} values but the join layer '{src_desc}' has "
                        f"{len(gdf)} features."
                    )
                gdf[col] = arr

            gdf[sum_col] = gdf[[c for c, _ in cols]].sum(axis=1)
            self.composite_results.append((group_name, gdf))

            self.topology.logger.log(
                'RunBatch',
                f"Composite '{group_name}' built: {len(cols)} category "
                f"columns + '{sum_col}' ({len(gdf):,} features).",
                v=1,
            )

        # Public convenience attribute — the first (or only) composite.
        self.composite_result = self.composite_results[0][1]

    def _build_composite_nodes_gdf(self) -> gpd.GeoDataFrame:
        """Build a per-node GeoDataFrame from the live Topology object."""
        net   = self.topology.network
        n_net = net.node_points.shape[0]
        xy    = net.node_points[:n_net, :2]
        geom  = [Point(float(x), float(y)) for x, y in xy]
        return gpd.GeoDataFrame(
            {"node_id": np.arange(n_net, dtype=np.int64)},
            geometry=geom, crs=net.geometry.crs,
        )

    def _export_batch_composite(
        self, folder_prefix: str = "composite_", file_name: str = "composite",
    ) -> None:
        """Write the composite output honoring output_* flags (mirrors Engines/Base).

        Each of output_geojson / output_feather / output_csv controls one
        file. When ALL three are False (composite output was still
        requested — we wouldn't be here otherwise), a CSV is written as a
        sensible fallback so the user's intent is never silently dropped.
        """
        if not self.composite_results:
            raise RuntimeError("Call _compute_batch_composite() before _export_batch_composite().")

        with self._run_logging(folder_prefix):
            settings = self.settings
            output_folder = resolve_output_folder(settings, folder_prefix)
            single = len(self.composite_results) == 1

            for group_name, gdf in self.composite_results:
                # One join target → plain "composite"; several → suffix each
                # file with its join layer's name.
                out_name = file_name if single else f"{file_name}_{group_name}"

                wrote_any = write_gdf_outputs(
                    gdf, settings, output_folder, out_name,
                    self.topology.logger, "RunBatch", desc="Composite", csv_drop_geometry=False,
                )

                if not wrote_any:
                    path = os.path.join(output_folder, f"{out_name}.csv")
                    csv_gdf = (gdf.drop(columns="geometry")
                               if "geometry" in gdf.columns else gdf)
                    csv_gdf.to_csv(path, index=False, sep=settings.csv_delimiter)
                    self.topology.logger.log(
                        'RunBatch',
                        f"Composite CSV → {path} (fallback: no output_* flag was set)",
                        v=1,
                    )

            self.topology.logger.log(
                'RunBatch',
                f"All composite outputs ({len(self.composite_results)} "
                f"composite{'s' if not single else ''}) written to {output_folder}",
                v=1,
            )