RunDetours — finding excessive detours
======================================

``una.RunDetours()`` finds point pairs whose shortest network route is
far longer than the straight line between them, and writes one straight
LineString per flagged pair. Mapped over a study area, these lines mark
the places where seemingly adjacent locations are poorly connected on
the ground — candidate crosswalks, through-block passages, bridge or
fence-gap interventions.

Two modes share the same engine, chosen by
:py:data:`settings_reference:detour_mode`:

**Audit mode (default)** needs no origin or destination files at all::

   from urban_network_analysis import UNA

   una = UNA()
   una.settings.data_folder  = "Boston"
   una.settings.network_file = "cambridge_network.geojson"

   una.settings.detour_pair_radius        = 150   # straight-line pairing radius
   una.settings.detour_circuity_threshold = 3     # flag network/straight > 3
   una.RunDetours()

Every network node — plus the midpoint of every segment, so mid-block
opportunities on long blocks are not missed — is paired with every
other candidate point within ``detour_pair_radius``, and each pair's
shortest network distance is compared against the straight line. An
optional polygon file (:py:data:`settings_reference:detour_study_area_file`)
clips the candidate points to a study area.

**O-D mode** evaluates user-supplied point layers instead::

   una.settings.detour_mode       = "od"
   una.settings.origins_file      = "building_entrances.geojson"
   una.settings.destinations_file = "bus_stops.geojson"
   una.settings.origin_weight_column      = "residents"
   una.settings.destination_weight_column = "daily_departures"
   una.RunDetours()

In O-D mode each pair row additionally carries ``o_weight``,
``d_weight`` and ``criticality`` (their product), so pairs can be
ranked by how many people a poor connection affects — a pair with no
one around it may not warrant intervention, while one between a large
building and a busy stop may.

Output columns
--------------

One row per pair (flagged pairs only, unless
:py:data:`settings_reference:detour_output_all_pairs` is True):

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Column
     - Meaning
   * - ``o_id`` / ``d_id``
     - Stable point identities: in O-D mode the layer uids; in audit
       mode ``n<node>`` for network nodes and ``m<edge>`` for segment
       midpoints.
   * - ``euclid_d``
     - Straight-line distance (the drawn geometry's length).
   * - ``network_d``
     - Shortest network distance, measured in **geometric length**
       regardless of ``network_weight_column`` — circuity against a
       straight line is only meaningful in consistent units. NaN when
       unreachable.
   * - ``circuity``
     - ``network_d / euclid_d``.
   * - ``flagged``
     - True when circuity exceeds ``detour_circuity_threshold``.
   * - ``unreachable``
     - True when no route was found within
       ``detour_network_cutoff`` × ``euclid_d`` — often the most
       interesting finds (a river or fence with no crossing nearby).

All ``_d`` columns ("d" for distance) are in the network's native CRS
units; the run log reports the CRS linear unit.

Notes
-----

* **Interpretation caveat:** circuity mechanically declines with
  distance — a 5 km walk is always closer to a straight line than a
  500 m one — which is why pairing is bounded by the straight-line
  ``detour_pair_radius`` rather than a network radius, and why results
  are best read as local connectivity gaps rather than a global index.
* Rhino-toolbox users will recognize the parameters: they mirror the
  Straightness tool's Search Radius (Direct), SelectionMultiplier and
  SearchMultiplier options, with the pair-criticality weighting that
  Rhino left to a manual export-and-join automated here.
* Performance: the search is two-tiered — a shallow pass bounded by
  ``threshold × radius`` decides flagging, and only flagged pairs get
  the deep search up to ``cutoff × euclid_d`` — so audit runs scale to
  city networks comfortably.
