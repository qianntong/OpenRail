# Dynamic Rail Database and Processing TODO

This checklist defines the critical path from current OpenStreetMap PBF acquisition to a validated horizontal-geometry and elevation database. It also shows which responsibilities should be extracted from the legacy `data/network_builder.py`.

## Target flow

```text
Regional latest.osm.pbf
  -> corridor/region railway PBF              data/pbf_data.py
  -> normalized railway GeoPackage            prepare-gpkg
  -> LineString + elevation SQLite database   data/rail_database_builder.py
  -> topology/routing graph                   future graph builder
  -> candidate corridor                       future routing service
  -> profiles and output package              future exporters
```

The database step is intentionally before routing. It creates one reusable, versioned source of truth instead of rebuilding geometry and requesting elevation for every corridor.

## Priority 0 — Agree on data contracts

- [ ] Confirm the first build boundary: Texas polygon, Texas plus a buffer, or the full Geofabrik South region.
- [ ] Confirm the first DEM source and resolution. Recommended starting point: local USGS 3DEP GeoTIFFs.
- [ ] Confirm the authoritative horizontal sampling interval. The new builder defaults to 50 m; 10–25 m may be required for the stated horizontal-accuracy target.
- [ ] Define the maximum allowed snap distance for user-selected points.
- [ ] Decide whether inactive rail is excluded or stored with a status flag. Recommended: store it, exclude it from routing by default.
- [ ] Confirm which OSM operator/owner tags are reliable enough to expose to users.
- [ ] Define the minimum connectivity and route-regression checks required before dataset promotion.
- [ ] Confirm data retention. Recommended: active version, previous rollback version, and build reports; do not immediately delete the prior dataset.

## Priority 1 — Make `pbf_data.py` a reliable acquisition stage

- [x] Download one or more regional Geofabrik PBFs.
- [x] Create a buffered corridor polygon from ordered waypoints.
- [x] Merge regional inputs for cross-region corridors.
- [x] Extract the study corridor and filter `railway=rail` with `osmium`.
- [ ] Add a real CLI. The current `main()` depends on a missing `builder_config.py`.
- [ ] Replace `verify=False` with normal TLS certificate verification.
- [ ] Add HTTP timeout, retry, and atomic partial-download handling.
- [ ] Check ETag/Last-Modified or source checksum; the current cache skips existing files and therefore does not perform a dynamic refresh.
- [ ] Store source URL, download time, checksum, region, and license metadata.
- [ ] Use a projected corridor buffer in meters instead of buffering longitude/latitude degrees.
- [ ] Write every acquisition into an immutable staging/build directory.
- [ ] Add unit tests for region configuration, corridor geometry, and command construction.

Expected output:

```text
networks/<region_or_corridor>.osm.pbf
```

## Priority 2 — Build the horizontal/elevation database

Implemented in `data/rail_database_builder.py`:

- [x] Convert the filtered PBF line layer to GeoPackage with `ogr2ogr`.
- [x] Create a versioned SQLite schema.
- [x] Store authoritative WGS84 LineString geometry as WKB.
- [x] Store edge length, bounds, source feature ID, operator, usage, service, and source attributes.
- [x] Create an R-tree bounding-box index for future snapping.
- [x] Densify each LineString at a configurable interval in a metric CRS.
- [x] Store ordered per-edge samples using `edge_pk`, `sample_index`, and `s_m`.
- [x] Sample one or more local DEM rasters with source and quality metadata.
- [x] Calculate raw grade between valid adjacent elevation samples.
- [x] Preserve horizontal samples with `missing_dem` flags when DEM files are unavailable.
- [x] Write dataset build metadata, source hash, counts, and elevation coverage.
- [x] Build into a temporary file and publish the completed database atomically.
- [x] Validate SQLite integrity, counts, R-tree coverage, foreign keys, and sample distances.
- [x] Add standard-library tests for schema storage, grade calculation, stable IDs, and validation.
- [ ] Install the geospatial build dependencies and run the first real build.
- [ ] Measure database size and build time at 50 m, 25 m, and 10 m intervals.
- [ ] Decide whether grade smoothing belongs in the stored source table or in a derived profile table. Recommended: retain raw elevation and raw grade, then store smoothing method/version separately.
- [ ] Add DEM vertical datum, units, resolution, acquisition date, and raster checksum metadata.
- [ ] Add batch/windowed raster sampling for statewide build performance.
- [ ] Add spatial and quality queries used by the future snap service.

Database relationship:

```text
dataset_versions (one build)
  |
  +-- rail_edges (one authoritative LineString per source part)
        |
        +-- elevation_samples (ordered distance/elevation/grade samples)
        |
        +-- rail_edge_rtree (bounding-box lookup)
  |
  +-- build_issues (warnings and errors)
```

## Priority 3 — Extract and normalize `network_builder.py` logic

Do not import the legacy script into the API. It loads local configuration at import time and mixes dataset construction, route selection, elevation web calls, plots, ALTRIOS output, and siding repair in one process.

| Legacy function or stage | Destination | Required change |
| --- | --- | --- |
| `ingest` | dataset builder | Read normalized GeoPackage tags; no corridor-specific globals |
| `filter_railway` | dataset builder | Convert rules into explicit, tested configuration |
| `classify` | dataset builder | Store normalized `segment_type` and classification version |
| `clean_and_snap` | topology builder | Preserve original geometry and record every modified endpoint |
| `build_graph` | topology builder | Create stable node IDs and edge-to-node relationships |
| `validate_and_repair` | topology validator | Report components and store synthetic repairs as flagged edges |
| `extract_od_mainline` | runtime routing service | Accept request inputs and return route IDs/GeoJSON |
| `extract_subsets` | corridor service | Derive selected mainline and siding sets from route edge IDs |
| `_sample_geom_50m` | rail database builder | Replaced by configurable per-edge sampling |
| EPQS cache/fetch functions | remove from runtime | Replace with predownloaded DEM sampling |
| `build_elevation_profile` | corridor service | Join stored edge samples in route order; do not fetch elevation |
| `smooth_and_constrain` | profile processor | Make method/version explicit and retain raw values |
| `save_outputs` | raw exporter | Export from database IDs and include dataset metadata |
| ALTRIOS/YAML functions | ALTRIOS exporter | Isolate behind authorization and schema tests |
| siding connection functions | ALTRIOS exporter/topology | Keep separate from the base horizontal/elevation database |

Additional topology work:

- [ ] Split LineStrings at true junctions while retaining a mapping to original source geometry.
- [ ] Create stable `node_id`, `from_node`, and `to_node` values.
- [ ] Detect duplicate and reversed duplicate geometries.
- [ ] Snap near-coincident endpoints using a documented tolerance.
- [ ] Store connected component IDs.
- [ ] Record synthetic gap repairs separately from source track.
- [ ] Build a deterministic routing graph from database edge IDs.
- [ ] Add known-corridor regression tests before promoting a dataset.

## Priority 4 — Process a selected route

- [ ] Snap origin, destination, and optional waypoints through the R-tree and exact geometry distance.
- [ ] Reject points outside coverage or beyond the agreed snap limit.
- [ ] Compute three routes by default and no more than five.
- [ ] Deduplicate routes that differ only by tiny service-track alternatives.
- [ ] Return route edge IDs, GeoJSON, distance, operators, interchanges, and quality flags.
- [ ] Join each route's LineStrings in travel order.
- [ ] Reverse edge geometry and sample order when the graph traverses an edge backward.
- [ ] Remove duplicate samples at edge boundaries.
- [ ] Recalculate cumulative route distance and route-level grade consistently.
- [ ] Apply a named/versioned smoothing method without overwriting raw elevation.
- [ ] Produce horizontal profile, elevation profile, simple estimate, and selected-corridor GeoJSON.
- [ ] Include dataset version and quality metadata in every result.

## Priority 5 — Validate and promote dynamic datasets

- [ ] Validate all required tables and columns.
- [ ] Check invalid geometries, zero-length edges, coordinate ranges, and duplicate IDs.
- [ ] Check elevation coverage, nodata clusters, unrealistic spikes, and vertical datum metadata.
- [ ] Compare nodes, edges, components, total track length, and coverage with the previous version.
- [ ] Run fixed OD pairs and compare reachability, route distance, and operators with previous results.
- [ ] Set quality thresholds that block promotion.
- [ ] Publish the SQLite database, manifest, and validation report as one immutable version.
- [ ] Update an `active.json` pointer only after all checks pass.
- [ ] Smoke-test the API against the candidate version.
- [ ] Retain the previous active version for immediate rollback.

## First build commands

Install the focused database dependencies:

```bash
python3 -m pip install -r requirements-data.txt
```

Convert a filtered PBF created by `pbf_data.py`:

```bash
python3 data/rail_database_builder.py prepare-gpkg \
  --input-pbf networks/texas.osm.pbf \
  --output-gpkg backend_data/staging/texas-rail.gpkg
```

Build horizontal samples first, even if DEM files are not ready:

```bash
python3 data/rail_database_builder.py build \
  --input-gpkg backend_data/staging/texas-rail.gpkg \
  --layer lines \
  --output backend_data/tx_rail_v1/rail.sqlite \
  --dataset-id tx_rail_v1 \
  --sample-interval-m 50
```

Build with local elevation rasters:

```bash
python3 data/rail_database_builder.py build \
  --input-gpkg backend_data/staging/texas-rail.gpkg \
  --layer lines \
  --dem-dir data/elevation/texas_dem \
  --output backend_data/tx_rail_v1/rail.sqlite \
  --dataset-id tx_rail_v1 \
  --sample-interval-m 50 \
  --overwrite
```

Validate and inspect:

```bash
python3 data/rail_database_builder.py validate \
  --database backend_data/tx_rail_v1/rail.sqlite

python3 data/rail_database_builder.py inspect \
  --database backend_data/tx_rail_v1/rail.sqlite
```

## Definition of done for the database milestone

- [ ] A real Texas source build completes without runtime elevation API calls.
- [ ] Every stored edge has valid WGS84 LineString WKB, metric length, bounds, source ID, and quality metadata.
- [ ] Every edge has ordered horizontal samples including both endpoints.
- [ ] DEM-covered samples have elevation, grade, raster source, vertical datum, and `ok` quality.
- [ ] Missing elevation is explicit and cannot silently enter an elevation-dependent export.
- [ ] The database passes integrity and schema validation.
- [ ] Fixed OD regression routes remain reachable and within agreed distance tolerances.
- [ ] A manifest and validation report make the build reproducible.
- [ ] The previous production version can be restored without rebuilding.
