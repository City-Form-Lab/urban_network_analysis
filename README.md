# UNA — Urban Network Analysis

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.23120398.svg)](https://doi.org/10.5281/zenodo.23120398)

UNA is a free, open-source Python package for computing **accessibility**
and **pedestrian-flow** metrics on spatial networks, developed by
Andres Sevtsuk and Raul Kalvo at the
[MIT City Form Lab](https://cityform.mit.edu). It loads a spatial network,
weighted origin and destination point layers, and optionally obstacle or observed point layers, and runs analyses to answer two families of questions:

- **Accessibility** — what can each origin reach on the network within a
  given walking range? Metrics: Reach (cumulative opportunities),
  exponential and logistic gravity, and K-nearest-neighbor access.
- **Flow** — how many trips does each street segment carry between
  origins and destinations? Two route-choice engines: `aggregate_flow`
  (the default — spreads each OD pair's trips over the full envelope of
  viable routes; scales to regional and state-wide models) and
  `k_alternatives` (enumerates discrete alternative paths; supports
  assigned OD routing and route-geometry export. Suitable for
  neighborhood scale analyses). Both engines support turn-aware and
  elevation-aware routing.

Impedance can go beyond geometric length: custom "perceived length"
edge costs, uphill elevation penalties, turn penalties, and obstacle
penalties. Hot loops are Numba-compiled and searches are radius-bounded,
which keeps large-scale runs feasible. Results export to GeoJSON,
Feather, and CSV for mapping in QGIS or any GIS.

**Documentation** and **tutorials** for the UNA Python package are found at: https://urban-network-analysis.readthedocs.io/en/latest/index.html

![Estimated foot-traffic volumes in Bangor, ME](docs/images/maine.jpg)

*Estimated foot-traffic volumes in Bangor, ME. From the [Pedestrian Volume Model for Maine Towns](https://cityform.mit.edu/projects/a-pedestrian-volume-model-for-maine-towns) project.*

## Installation

Two steps — a conda environment for the geospatial dependencies, then
the package itself. Requires Python ≥ 3.11.

```bash
# 1. environment (una.yml is in this repo's setup/ folder)
conda env create -f setup/una.yml
conda activate una

# 2. the package
pip install git+https://github.com/City-Form-Lab/urban_network_analysis.git
```

To modify the code, clone and install in editable mode instead:

```bash
git clone https://github.com/City-Form-Lab/urban_network_analysis.git
pip install -e ./urban_network_analysis
```

## Updating

To update an existing install to the latest version on GitHub:

```bash
conda activate una
pip install --upgrade git+https://github.com/City-Form-Lab/urban_network_analysis.git
```

(Editable installs from a clone update with `git pull` instead.) Verify:

```python
import urban_network_analysis
urban_network_analysis.about()
# UNA — Urban Network Analysis, version X.Y.Z (last public commit: YYYY-MM-DD)
# The urban_network_analysis Python package is developed by the MIT City Form Lab. Website: http://cityform.mit.edu/
```

The printed version and commit date reflect your installed copy.
(`urban_network_analysis.__version__` still returns the bare version
string, e.g. `"2.7.0"`.)

## Quick start

```python
import urban_network_analysis as una

project = una.UNA()

project.settings.data_folder       = "Boston"     # this repo's docs/Boston has tutorial data
project.settings.network_file      = "20260703_PercLenNetwork_InnerCore.geojson"
project.settings.origins_file      = "Cambridge_building_centroids.geojson"
project.settings.destinations_file = "MA_bus_stops.geojson"

project.settings.search_radius             = 500
project.settings.destination_weight_column = "weekly_departures"

project.RunAccessibility()
```

Ready-to-edit driver scripts are in [`examples/`](examples/) —
`UNA_Workspace.py` for single analyses and `UNA_Batch.py` for running
many analyses from a pairings CSV.

## Access elasticity in flow runs

With `flow_decay_method = "gravity_power"`, places with better access send
more trips:

```
trips = origin weight × (access / average access) ^ elasticity
```

- **Access** is the gravity of the origin in this flow run: every destination
  it can reach, counted by weight and distance decay.
- **Average access** is worked out during the run. It is the mean access of
  all origins that reach a destination, weighted by origin weight.
- **Elasticity** is a number you choose. `0` means access makes no
  difference. With `0.35`, doubling access gives about 27 % more trips.

```python
project.settings.flow_decay             = True
project.settings.flow_decay_method      = "gravity_power"
project.settings.flow_access_elasticity = 0.35      # required
project.settings.flow_gravity_reference = "auto"    # the default: average access

project.RunFlow()

print(project.resolved_gravity_reference)           # the average that was used
```

In a pairing table, add the columns and fill them in for each row:

| name | flow_decay | flow_decay_method | flow_access_elasticity | flow_gravity_reference |
|---|---|---|---|---|
| Homes_Parks | True | gravity_power | 0.35 | auto |
| Homes_Schools | True | gravity_power | 0.20 | auto |

| Setting | Default | What it does |
|---|---|---|
| `flow_access_elasticity` | blank | The exponent. Required with `gravity_power`. |
| `flow_gravity_reference` | `"auto"` | `"auto"`, or a number to use as the average access. |
| `flow_access_ratio_min`, `flow_access_ratio_max` | blank | Optional limits on `access / average`. |

Good to know:

- **Comparing scenarios:** run the baseline with `"auto"`, then put the number
  it prints into `flow_gravity_reference` for the other scenarios. Otherwise
  the average changes between runs and hides part of the difference.
- It works with both flow engines (`aggregate_flow` and `k_alternatives`).
- It does not work with `use_nearest_destination = True`.
- Only each origin's number of trips changes. How trips are split between
  destinations and which routes they take stay the same.

## Documentation and tutorials

**Documentation** and **tutorials** for the UNA Python package are found at: https://urban-network-analysis.readthedocs.io/en/latest/index.html



## Versioning

The package version is defined once, in
`src/urban_network_analysis/__init__.py` (`__version__`), and read by
the build system at install time. Check yours with:

```python
import urban_network_analysis
print(urban_network_analysis.__version__)
```

## Citing UNA

To cite the software itself:

- Sevtsuk, A., & Kalvo, R. (2026). *urban_network_analysis: the UNA
  Python package* [Computer software]. Zenodo.
  https://doi.org/10.5281/zenodo.23120398
  (this DOI covers all versions; each release also carries its own
  version DOI on Zenodo — cite that one for exact reproducibility)

If you use UNA in academic work, please also cite the methods papers:

- Sevtsuk, A., & Mekonnen, M. (2012). Urban network analysis: A new
  toolbox for ArcGIS. *Revue Internationale de Géomatique*, 22(2),
  287–305. https://doi.org/10.3166/RIG.22.287-305
- Sevtsuk, A. (2021). Estimating pedestrian flows on street networks:
  Revisiting the betweenness index. *Journal of the American Planning
  Association*, 87(4). https://doi.org/10.1080/01944363.2020.1864758
- Sevtsuk, A., & Kalvo, R. (2024). Modeling pedestrian activity in cities 
  with urban network analysis. Environment and Planning B: Urban Analytics 
  and City Science, 52(2). https://doi.org/10.1177/23998083241261766
- Sevtsuk, A., & Alhassan, A. (2025). Madina Python package: Scalable
  urban network analysis for modeling pedestrian and bicycle trips in
  cities. *Journal of Transport Geography*, 123, 104130.
  https://doi.org/10.1016/j.jtrangeo.2025.104130

## License

MIT — see [LICENSE](LICENSE).
