# Texas Rail Corridor Dashboard

The Texas Rail Corridor Dashboard is a hackathon prototype for generating simulation-ready railway corridors without requiring desktop GIS software. A user selects a study region, defines an origin and destination, compares two-dimensional rail routes and three-dimensional elevation profiles, and downloads a corridor package for research or simulation.

Texas is the first supported study area. The long-term design allows additional North American regions, user-provided railway layers, and cross-border corridors.

## Product goal

The dashboard should let a user:

1. Select one or more North American study regions.
2. Enter origin and destination coordinates or choose points on the map.
3. Optionally select a railroad/operator and intermediate waypoints.
4. Snap those points to the authoritative railway network.
5. Generate three candidate routes by default, with a maximum of five.
6. Compare route distance, operators, interchanges, data quality, elevation, and grade.
7. Confirm one corridor and choose output formats.
8. Download a ZIP containing raw data, profiles, an ALTRIOS-compatible input package, and/or a simple travel-time and energy estimate.

The application may generate ALTRIOS-compatible input files, but it must not run or distribute ALTRIOS without the required authorization. The built-in travel-time and energy calculation is an independent, simplified estimate.

## Why this project matters

- Agencies and researchers can create a corridor dataset through a browser instead of installing and learning a desktop GIS application.
- Versioned OpenStreetMap-derived rail data can be refreshed regularly while connectivity and quality metrics are recorded over time.
- One reproducible workflow produces route geometry, elevation, grade, metadata, and simulation inputs.
- The same pipeline can expand from the Texas pilot to other regions without rewriting the application.

## Current repository status

### Available now

- React, TypeScript, and Vite frontend.
- MapLibre map with Texas state, county, and railway layers.
- Layer visibility controls and railway coloring by inferred owner/operator.
- Map clicks can select an origin and destination on visible rail lines.
- A precomputed Amarillo–Fort Worth BNSF pilot with five candidate routes.
- Route cards that highlight the selected pilot route.
- Pilot GeoJSON, CSV, manifest, and ZIP artifacts under `backend_data/`.
- `data/pbf_data.py`, a research utility that downloads regional PBF files, clips them to a corridor, and filters `railway=rail` with `osmium`.
- `data/network_builder.py`, an existing research-oriented GIS-to-ALTRIOS pipeline.

### Not available yet

- A supported FastAPI backend.
- Dynamic routing for points selected in the browser.
- A validated and versioned statewide Texas routing graph.
- Production scheduling for fresh PBF datasets.
- A precomputed elevation database from local DEM files.
- Frontend output selection and ZIP download.
- A tested ALTRIOS exporter connected to the web workflow.
- Multi-user load protection, monitoring, and production deployment.

The two Python scripts in `data/` are reference implementations, not the current web backend. Their useful logic should be separated, tested, and placed behind stable service interfaces.

### Current database-builder milestone

The first standalone offline database step now lives in `data/rail_database_builder.py`. It converts the filtered PBF output from `data/pbf_data.py` into a normalized GeoPackage, stores authoritative horizontal LineStrings in a versioned SQLite database, densifies each edge, and attaches elevation/grade samples from local DEM rasters. Horizontal samples are still stored with explicit `missing_dem` flags when DEM files are not available.

The prioritized implementation and alignment checklist is in `DATA_PIPELINE_TODO.md`. This checklist is the working contract for separating data acquisition, database construction, topology/routing, route processing, and ALTRIOS export.

## User workflow

The interface should present one linear workflow:

```text
Select region
  -> Choose origin, destination, and optional waypoints
  -> Review snapped rail points
  -> Generate candidate routes
  -> Compare and select one route
  -> Choose output files
  -> Generate and download ZIP
```

At every step, the UI must expose relevant data-quality information. Examples include a large snap distance, a synthetic topology repair, missing elevation coverage, an operator change, or a disconnected route.

## Backend-to-frontend system design

Use a modular monolith for the prototype: one offline data pipeline, one FastAPI application, one React application, and one active dataset version.

```text
OFFLINE DATA PIPELINE

Geofabrik/latest.osm.pbf    Texas/region boundaries    DEM GeoTIFFs
            \                       |                      /
             \                      |                     /
              -> ingest -> normalize -> build -> validate
                                      |
                                      v
                         Versioned rail dataset
                  graph + geometry + elevation + manifest
                                      |
                              promote after validation
                                      |
                                      v
RUNTIME APPLICATION

React + MapLibre  <---- HTTPS: JSON, GeoJSON, ZIP ---->  FastAPI
       |                                                   |
 UI workflow/state                              snap -> route -> export
                                                           |
                                                           v
                                              Active dataset (read-only)
```

The offline pipeline can be computationally expensive. Runtime requests must only read a prebuilt dataset; they must never download PBFs or rebuild the statewide graph.

## Backend design

### 1. Dataset update pipeline

`data/pbf_data.py` provides a starting point for regional PBF acquisition, but production updates need an explicit lifecycle:

1. Download the newest source into a staging directory.
2. Record source URL, timestamp, checksum, and license metadata.
3. Extract railway features and normalize tags.
4. Build nodes, edges, unsimplified geometry, and a spatial index.
5. Sample predownloaded DEM data and compute elevation and grade profiles.
6. Run schema, geometry, connectivity, route-regression, and quality checks.
7. Publish an immutable dataset version.
8. Promote it as `active` only when validation succeeds.
9. Retain at least one previous version for rollback before removing old data.

Do not delete the currently active dataset before a replacement has passed validation. Daily source checks are reasonable; a new production dataset should be published only when the source changed and all checks pass.

Suggested dataset layout:

```text
backend_data/tx_rail_YYYYMMDD/
  manifest.json
  nodes.parquet
  edges.parquet
  edge_geometries.parquet
  edge_elevation_profiles.parquet
  graph.pkl
  validation_report.json
```

The manifest should contain the dataset ID, schema version, coverage, CRS, source versions, build time, checksums, connectivity metrics, and elevation coverage.

### 2. Runtime services

The FastAPI application should contain these internal services:

- **Dataset service:** loads the active manifest, graph, geometry, and indexes once at startup.
- **Snap service:** validates coordinates and finds the nearest eligible rail edge.
- **Routing service:** inserts temporary endpoint nodes and calculates up to five distinct routes.
- **Corridor service:** orders route edges and creates horizontal and elevation profiles.
- **Estimation service:** calculates simplified travel time and energy with documented assumptions.
- **Export service:** validates selected outputs, writes the run manifest, and streams a ZIP.

Start with an explainable route cost:

```text
route_cost =
    distance_m
  + inactive_track_penalty
  + service_track_penalty
  + interchange_penalty
  + synthetic_gap_penalty
  + optional_operator_penalty
```

Abandoned or disused track should be excluded by default. Synthetic gap repairs must be marked explicitly and receive a strong penalty.

### 3. Minimal API

The first web API needs four endpoints:

```text
GET  /api/v1/health
GET  /api/v1/dataset
POST /api/v1/routes
POST /api/v1/exports
```

`GET /api/v1/dataset` returns the active dataset version, coverage, build time, supported outputs, connectivity summary, and elevation availability.

`POST /api/v1/routes` accepts:

```json
{
  "region_ids": ["texas"],
  "origin": { "lon": -101.8313, "lat": 35.2220 },
  "destination": { "lon": -97.3308, "lat": 32.7555 },
  "waypoints": [],
  "k": 3,
  "options": {
    "operator": "BNSF",
    "avoid_inactive": true
  }
}
```

It returns the dataset ID, snapped endpoints, warnings, and candidate route summaries with GeoJSON geometry. Each candidate has an opaque `route_id`, distance, operators, interchange count, quality flags, and available elevation statistics.

`POST /api/v1/exports` accepts a `dataset_id`, `route_id`, and output list. It verifies that the route still belongs to the active dataset, creates the requested files, and streams a ZIP.

Keep route and export requests synchronous for the prototype. Add a queue and job-status endpoints only if measured response times require them.

### 4. Multi-user reliability

For the hackathon prototype:

- Load the graph once instead of once per request.
- Keep datasets read-only during runtime.
- Limit `k` to five, waypoint count, request size, and export size.
- Apply request timeouts and per-client rate limits.
- Generate exports in isolated temporary directories.
- Cache route results by dataset version and normalized request.
- Return structured errors rather than partial successful outputs.

Later, multiple API workers can share immutable dataset files and object storage. A distributed task queue is not required until profiling shows that exports cannot complete within the HTTP time limit.

## Frontend design

### 1. Application state

The React application should model the workflow explicitly:

```text
selecting_region
  -> selecting_points
  -> snapping_and_routing
  -> comparing_routes
  -> configuring_export
  -> exporting
  -> ready_to_download
```

Any API failure moves the current step to an error state without discarding valid user input.

### 2. Main interface

Use one map and one workflow panel:

- **Region:** Texas for the MVP; future multi-region selection uses the same control.
- **Endpoints:** editable longitude/latitude fields plus map selection.
- **Waypoints:** optional ordered points added from the map.
- **Preferences:** route count, operator, and inactive-track behavior.
- **Candidate routes:** cards with distance, operators, interchanges, elevation/grade summary, and warnings.
- **Output options:** raw data, horizontal profile, elevation profile, simple estimate, and ALTRIOS-compatible input.
- **Run status:** routing/export progress, errors, and download action.

The map should display the original clicked points, snapped points, all candidate routes, the selected corridor, and visible warning locations. Display geometry may be simplified, but profile and export data must come from the backend's authoritative geometry.

### 3. API-to-UI mapping

| Backend result | Frontend behavior |
| --- | --- |
| Dataset is ready | Enable endpoint selection and show the dataset date |
| Dataset update is unavailable | Continue with the active version and show its age |
| Point is outside coverage | Mark the field and prevent route generation |
| Snap succeeds | Show clicked-to-snapped connector and distance |
| Snap distance exceeds the limit | Ask the user to choose a closer point |
| Routes succeed | Draw candidates and open the comparison step |
| Route contains quality warnings | Show warning badges on its card and map |
| Elevation is unavailable | Disable elevation-dependent outputs with an explanation |
| Export succeeds | Show the ZIP filename, size, and download button |
| Request fails | Keep the inputs and show an actionable retry message |

### 4. End-to-end request sequence

```text
Browser              FastAPI                    Active dataset
   |                     |                              |
   |--- GET /dataset --->|--- read manifest ---------->|
   |<-- readiness -------|                              |
   |                     |                              |
   |--- POST /routes --->|--- snap + route + summarize>|
   |<-- candidates ------|                              |
   |                     |                              |
   |--- POST /exports -->|--- verify + profiles ------>|
   |                     |--- estimate + package       |
   |<------ ZIP ----------|                              |
```

## Output package

Every ZIP should include:

```text
manifest.json
route_summary.json
selected_corridor.geojson
raw_edges.csv
horizontal_profile.csv
elevation_profile.csv
```

Optional outputs:

```text
simple_estimation.json
altrios/
  Network.yaml
  locations.csv
  additional validated input files
```

The run manifest records the request, selected route, dataset version, source and quality flags, estimation assumptions, schemas, and file checksums.

## Proposed code organization

```text
backend/
  app/
    api.py
    schemas.py
    settings.py
    dataset.py
    snap.py
    routing.py
    corridor.py
    estimation.py
    exporters/
      raw.py
      altrios.py
  cli.py
  tests/

data/
  pbf_data.py
  network_builder.py
  source GIS data

backend_data/
  immutable built datasets and pilot artifacts

src/
  React dashboard

public/data/
  display-only map layers
```

`backend/cli.py` should expose build, validate, promote, and route-smoke-test commands. The API imports the same service modules; it must not execute the CLI through subprocesses.

## Implementation plan

### Phase 1 — Hackathon vertical slice

- Extract pilot snapping and routing into tested backend modules.
- Add the dataset and route endpoints.
- Connect existing map selections to the route endpoint.
- Replace the static pilot cards with API candidates.
- Implement raw corridor export and ZIP download.

**Complete when:** a user selects two supported Texas points, compares real backend routes, and downloads a reproducible raw corridor ZIP.

### Phase 2 — Profiles and simple estimation

- Build the Texas engineering geometry dataset.
- Download and sample DEM GeoTIFFs offline.
- Produce horizontal, elevation, and grade profiles.
- Implement documented travel-time and energy estimates.
- Add profile and quality summaries to route cards.

**Complete when:** the ZIP contains non-placeholder elevation data and the UI explains all estimation assumptions.

### Phase 3 — ALTRIOS-compatible export

- Isolate compatible logic from `data/network_builder.py`.
- Define the exact output schema and licensing boundary.
- Add schema validation and golden-corridor regression tests.
- Add the ALTRIOS-compatible option to the export endpoint.

**Complete when:** the generated input package passes the authorized target loader without the dashboard invoking ALTRIOS.

### Phase 4 — Automated data updates and deployment

- Schedule source checks and versioned dataset builds.
- Add validation reports, promotion, rollback, and retention rules.
- Containerize and deploy the FastAPI service.
- Deploy the React application over HTTPS.
- Add rate limits, monitoring, caching, and load tests.

**Complete when:** a failed data build cannot affect the active application and concurrent users meet the defined response-time target.

### Phase 5 — Regional expansion

- Replace Texas-specific configuration with region manifests.
- Support multiple adjacent regions and cross-border source metadata.
- Add a documented importer contract for user-provided rail layers.
- Validate consistent IDs, CRS, topology, and quality reporting across regions.

**Complete when:** a second region runs through the same build, route, frontend, and export workflow without region-specific application code.

## Local frontend development

Install dependencies and start Vite:

```bash
npm install
npm run dev
```

Build and lint:

```bash
npm run build
npm run lint
```

Rebuild display-only GeoJSON files with GDAL/`ogr2ogr`:

```bash
bash scripts/prepare-map-data.sh
```

The current UI reads the static pilot preview from `public/data/amarillo-fort-worth-bnsf-corridor.geojson`. There is no supported dashboard backend command until Phase 1 is implemented.

## Design principles

- Keep the hackathon path small: one frontend, one backend, and one active dataset.
- Separate display geometry from high-accuracy routing and engineering geometry.
- Version graph, geometry, elevation, validation, and output schemas together.
- Validate a new dataset before promotion and preserve a rollback version.
- Make noisy source data and synthetic repairs visible through quality flags.
- Use offline DEM processing; do not depend on runtime elevation APIs.
- Keep ALTRIOS integration at the authorized file-export boundary.
- Measure performance before adding queues, microservices, or specialized infrastructure.
