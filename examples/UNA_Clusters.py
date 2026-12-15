"""Network point clusters (UNA >= 2.10).

Finds clusters of points along the network: a point joins a cluster
when it is within cluster_radius NETWORK meters of another member;
clusters survive when they have >= cluster_min_points members AND
(optionally) >= cluster_min_weight total weight.

Outputs (Results/clusters_<timestamp>/):
  *_points.*    input points + cluster_id (-1 = in no cluster)
  *_clusters.*  one row per cluster; geometry = the streets the
                cluster occupies (style width by weight_sum in QGIS)

Example below: Cambridge building clusters by population.
"""

from urban_network_analysis import UNA

una = UNA()
una.settings.data_folder  = r"/Users/andressevtsuk/City Form Lab Dropbox/Andres Sevtsuk/00_ClaudeWork/una-pkg/docs/Boston"
una.settings.network_file = "20260703_PercLenNetwork_InnerCore.geojson"

una.settings.origins_file         = "Cambridge_building_centroids_pop2020.geojson"
una.settings.origin_weight_column = "pop2020"

una.settings.cluster_radius     = 75     # network meters to nearest other member
una.settings.cluster_min_points = 25     # at least 25 buildings ...
una.settings.cluster_min_weight = 0      # ... (set >0 to ALSO require a weight sum)

una.settings.output_folder   = una.settings.data_folder + "/Results"
una.settings.output_geojson  = True
una.settings.output_feather  = True
una.settings.output_csv      = False
una.settings.logger_verbosity = 1

una.RunClusters()
