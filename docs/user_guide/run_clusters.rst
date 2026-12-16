RunClusters — network point clusters
====================================

``una.RunClusters()`` finds spatial clusters of the origins layer
along the network — business clusters, street-vendor clusters, crime
clusters, tree clusters — any event aggregation where "together"
means together on the walkable network rather than as the crow flies.

Two criteria define a cluster:

* a point belongs to a cluster when it is within
  :py:data:`settings_reference:cluster_radius` **network** distance of
  at least one other member (clusters are the connected components of
  that adjacency — single-linkage clustering under network distance);
* a cluster is kept when it has at least
  :py:data:`settings_reference:cluster_min_points` members **and**,
  when :py:data:`settings_reference:cluster_min_weight` is set above
  zero, at least that sum of member weights
  (``origin_weight_column``). Both criteria must hold.

::

   from urban_network_analysis import UNA

   una = UNA()
   una.settings.data_folder          = "Boston"
   una.settings.network_file         = "cambridge_network.geojson"
   una.settings.origins_file         = "businesses.geojson"
   una.settings.origin_weight_column = "employees"

   una.settings.cluster_radius     = 75    # network meters to the nearest other member
   una.settings.cluster_min_points = 25    # at least 25 businesses ...
   una.settings.cluster_min_weight = 500   # ... AND at least 500 employees
   una.RunClusters()

Outputs
-------

``<name>_points.*`` — the input points with ``cluster_id`` (``-1``
for points in no surviving cluster), ``cluster_size`` and
``cluster_weight`` joined on.

``<name>_clusters.*`` — one row per cluster, ranked by weight sum
(``cluster_id`` 1 = heaviest): ``n_points``, ``weight_sum``,
``n_edges``, ``extent_length``, and geometry = the **member-edge
network extent** — the dissolved union of the network edges the
cluster's internal connections traverse (member snap edges included
in full). Unlike a convex hull, the extent never bridges rivers,
rail yards or blocks the cluster does not actually occupy; style its
width by ``weight_sum`` in QGIS. ``weight_sum / extent_length`` is a
useful density measure — it separates a tight cluster from a
strung-out one of equal weight.

Notes
-----

* Distances are measured in **geometric length** regardless of
  ``network_weight_column`` — clustering is a spatial notion.
* **Use a projected CRS.** ``cluster_radius`` is in the network's CRS
  units; on a geographic CRS (longitude/latitude degrees) the radius
  would be interpreted in degrees, so the tool logs a warning and the
  inputs should be reprojected to a projected CRS (meters or feet)
  first. The run log reports the CRS linear unit.
* **NaN weights** in ``origin_weight_column`` do not fail the run: a
  NaN-weight point still counts toward ``cluster_min_points`` but
  contributes zero toward ``cluster_min_weight`` and toward the
  cluster's reported ``weight_sum`` (the point loader warns about NaN
  weights when the layer is built). Fill or drop NaNs beforehand if
  they should count.
* Rhino-toolbox users: ``Cluster Radius`` → ``cluster_radius``,
  ``MinClusterSize`` → ``cluster_min_points``; the ``SaveWeight`` and
  ``GroupAndCopy`` options are subsumed by the always-on outputs. The
  minimum-weight criterion is new in the Python package — "at least
  25 businesses" and "at least 500 employees" can now be combined.
* Runtime scales with points × neighbors-within-radius: 15k points on
  a 70k-edge network cluster in seconds; city-scale inputs (100k+
  points) in minutes. Very large radii (500 m+) on dense point sets
  mostly chain everything into one cluster — rarely the analysis you
  want.
* This tool is unrelated to the internal ``Topology.BuildClusters``
  (a thread-partitioning device for the parallel engines).
