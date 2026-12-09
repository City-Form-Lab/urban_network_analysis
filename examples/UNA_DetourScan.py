"""Detour scan on predicted pedestrian routes (UNA >= 2.9).

WHAT THIS DOES
--------------
Runs a pedestrian flow model with the k_alternatives engine, then scans
every predicted route for pairs of points that are close together on
the map but far apart on the network. A pair is reported only when the
NETWORK's own shortest path between the two points is more than
`detour_circuity_threshold` times the straight-line distance — i.e.,
the detour is imposed by the network, not just by one wandering route.

Each reported pair becomes a straight line in the output with:
    euclid_d      straight-line distance (network units)
    network_d     verified shortest network distance
    max_circuity  worst along-route ratio observed
    n_routes      how many predicted routes pass both points
    n_od_pairs    how many origin-destination pairs those routes serve
    total_flow    predicted trips affected  <-- rank by this column
The lines mark candidate interventions (a missing crosswalk, a fence
gap, a through-block link), weighted by how much walking they'd help.

HOW TO USE
----------
1. Set the three paths below to your own data.
2. Run. Output appears in  <output_folder>/flow_<timestamp>/ as
   <name>_detour_scan.geojson (plus the normal flow outputs).
3. In QGIS: load the scan file, set line WIDTH by total_flow and
   COLOR by max_circuity. Wide+dark lines = busy, badly connected.

NOTES
-----
* Requires flow_engine = "k_alternatives" (routes must be enumerated;
  the aggregate engine has no discrete routes and skips the scan).
* Keep the origin layer modest (hundreds, not tens of thousands) —
  k_alternatives enumerates up to K routes per origin-destination pair.
* An empty output is a real result: it means every place your modeled
  walkers pass is reasonably well connected at your threshold. Try
  lowering detour_circuity_threshold to 2.0 to see milder frictions.
"""

from urban_network_analysis import UNA

una = UNA()

# ----------------------------------------------------------------- data
una.settings.data_folder  = r"/path/to/your/data_folder"
una.settings.network_file = "your_network.geojson"
# una.settings.network_weight_column = "PercLen_m"   # optional perceived costs

una.settings.origins_file          = "your_origins.geojson"
una.settings.origin_weight_column  = "weight"
una.settings.destinations_file     = "your_destinations.geojson"
# una.settings.destination_weight_column = "weight"  # optional (Huff)

# ----------------------------------------------------------------- flow
una.settings.search_radius       = 1200
una.settings.flow_engine         = "k_alternatives"   # required for the scan
una.settings.flow_n_alternatives = 8
una.settings.flow_detour_ratio   = 1.15
una.settings.flow_decay          = True
una.settings.flow_decay_method   = "closest"
una.settings.flow_decay_curve    = "exponential"
una.settings.gravity_beta        = 0.001
una.settings.flow_origin_weights = True

# ----------------------------------------------------------------- scan
una.settings.flow_detour_scan          = True
una.settings.detour_pair_radius        = 300   # compare points up to this far apart (straight line)
una.settings.detour_circuity_threshold = 3     # report pairs whose network route is > 3x the straight line

# --------------------------------------------------------------- output
una.settings.output_folder   = una.settings.data_folder + "/Results"
una.settings.output_geojson  = True
una.settings.output_feather  = True
una.settings.output_csv      = False
una.settings.logger_verbosity = 1

una.RunFlow()
