"""UNA Detours tool — Cambridge examples.

Requires the feature/detours-tool branch:
    cd una-pkg
    git checkout feature/detours-tool
    pip install --upgrade --force-reinstall --no-deps .     (in the una env)

Two ways to run the tool, pick one by setting MODE below:

  "audit"  — no origin/destination files: every network node and
             segment midpoint is paired with every other within
             detour_pair_radius; pairs whose network route exceeds
             detour_circuity_threshold x straight-line are flagged.
  "od"     — Cambridge building centroids vs transit stations: which
             buildings are straight-line close to a station yet far
             from it on the network? Pair rows carry o_weight,
             d_weight and criticality (= product) for ranking.

Output: Results/detours_<timestamp>/detours.* — one straight
LineString per flagged pair with euclid_d, network_d, circuity,
flagged, unreachable. In QGIS, style line color by circuity and (in
od mode) width by criticality; unreachable pairs have no network
route within detour_network_cutoff x straight-line at all.
"""

from urban_network_analysis import UNA

MODE = "scan"          # "audit", "od", or "scan"
#   "scan" runs mode (b): a k_alternatives FLOW run (Cambridge
#   building centroids -> Harvard destinations) with
#   flow_detour_scan = True — every predicted route is scanned for
#   within-route detours, and each unique point pair is written once
#   with n_routes / n_od_pairs / total_flow (the headline ranking
#   column) to <name>_detour_scan.* in the flow output folder.

una = UNA()

# Point data_folder at the package's Boston tutorial data (adjust to
# your clone location).
una.settings.data_folder  = r"/Users/andressevtsuk/City Form Lab Dropbox/Andres Sevtsuk/00_ClaudeWork/una-pkg/docs/Boston"
una.settings.network_file = "20260703_PercLenNetwork_InnerCore.geojson"

# --- Detours parameters -------------------------------------------
if MODE in ("audit", "od"):
    una.settings.detour_mode           = MODE   # ("scan" is a flow-run flag, not a Detours-tool mode)
una.settings.detour_pair_radius        = 150    # straight-line pairing radius (m)
una.settings.detour_circuity_threshold = 3      # flag network/straight > 3
una.settings.detour_network_cutoff     = 25     # beyond 25x straight-line -> unreachable
una.settings.detour_include_midpoints  = True   # audit mode: mid-block candidates too
# una.settings.detour_study_area_file  = "cambridge_boundary.geojson"  # optional clip
# una.settings.detour_output_all_pairs = True   # write unflagged pairs too

if MODE == "od":
    una.settings.origins_file              = "Cambridge_building_centroids_pop2020.geojson"
    una.settings.origin_weight_column      = "pop2020"
    una.settings.destinations_file         = "Cambridge_transit_stations.geojson"
    una.settings.destination_weight_column = "weekly_departures"

if MODE == "scan":
    # Mode (b): detours on PREDICTED ROUTES, weighted by flow.
    # MIT origin -> all metro stations within 4 km: several routes
    # cross the Charles, so opposite riverbank points are straight-line
    # close but a bridge-loop apart along the route — exactly what the
    # scan flags. (Keep origin counts modest with k_alternatives.
    # Straight corridors legitimately yield zero pairs: MIT->Harvard
    # along Mass Ave finds nothing even at threshold 1.5.)
    una.settings.origins_file          = "MIT_SAP_flow_origin.geojson"
    una.settings.origin_weight_column  = "Weight"
    una.settings.destinations_file     = "MA_metro_stations.geojson"
    una.settings.search_radius         = 4000
    una.settings.detour_pair_radius        = 400   # across-the-river scale
    una.settings.detour_circuity_threshold = 3
    una.settings.flow_engine           = "k_alternatives"   # scan needs discrete routes
    una.settings.flow_n_alternatives   = 8
    una.settings.flow_detour_ratio     = 1.15
    una.settings.flow_decay            = True
    una.settings.flow_decay_method     = "closest"
    una.settings.flow_decay_curve      = "exponential"
    una.settings.gravity_beta          = 0.001
    una.settings.flow_origin_weights   = True
    una.settings.flow_detour_scan      = True   # <-- the feature under test

# --- Output --------------------------------------------------------
una.settings.output_folder   = una.settings.data_folder + "/Results"
una.settings.output_geojson  = True     # for QGIS
una.settings.output_feather  = True
una.settings.output_csv      = False
una.settings.logger_verbosity = 1

if MODE == "scan":
    una.RunFlow()      # the scan runs inside the flow; output lands in
                       # Results/flow_<timestamp>/..._detour_scan.*
else:
    una.RunDetours()
