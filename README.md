# Texas Rail Corridor Dashboard

The Texas Rail Corridor Dashboard is a browser-based prototype for exploring railway corridors and preparing simulation-ready data without desktop GIS software. It combines an interactive rail map with an offline pipeline that converts OpenStreetMap railway geometry and local elevation rasters into a reusable, versioned database.

Texas is the first study area. The architecture is intended to expand to other North American regions, cross-border corridors, and validated user-provided railway layers.

## Product workflow

```text
Acquire regional railway data
  -> normalize horizontal geometry
  -> attach local elevation data
  -> validate and publish a dataset version
  -> select endpoints in the browser
  -> generate and compare candidate routes
  -> export the selected corridor
```

Expensive construction runs offline. The runtime application reads a validated dataset and never rebuilds the network for a user request.

## Product modules

### Web dashboard

The React and MapLibre frontend provides:

- A Texas-focused interactive map.
- State, county, railway, and pilot-corridor layers.
- Railway coloring by inferred operator/ownership.
- Origin and destination selection from visible rail segments.
- A comparison view for five precomputed Amarillo–Fort Worth routes.

The current route cards are a static pilot preview. Selected map points do not yet trigger backend routing.

### PBF acquisition

`data/pbf_data.py` is the research-stage acquisition utility. It downloads regional OpenStreetMap PBF files, merges adjacent regions, clips data to a buffered corridor, and filters it to railway features.

It still requires reliability and CLI work before it becomes the supported dynamic update process.

### Rail database builder

`data/rail_database_builder.py` is the supported database milestone. It can:

- Convert a filtered railway PBF to GeoPackage.
- Store WGS84 LineString geometry and railway attributes in SQLite.
- Create an R-tree index for future point snapping.
- Sample every edge at a configurable metric interval.
- Attach elevation from local DEM GeoTIFFs.
- Calculate raw grade and preserve missing-data quality flags.
- Write build metadata and a manifest.
- Validate and inspect a database artifact.

The resulting database is intended to become the source of truth for topology, routing, profiles, and exports.

### Legacy network research

`data/network_builder.py` contains exploratory filtering, topology repair, route generation, elevation processing, siding, visualization, and ALTRIOS-compatible output logic.

It is reference code, not a production backend. Useful behavior will be moved into focused services that read the versioned database.

### Future runtime backend

The planned application backend will:

- Load the active read-only dataset.
- Snap selected points to eligible rail.
- Calculate up to five candidate routes.
- Build ordered horizontal and elevation profiles.
- Report data-quality warnings.
- Generate a simple travel-time/energy estimate.
- Package selected outputs for download.

The project may generate ALTRIOS-compatible input files, but it must not run or distribute ALTRIOS without authorization.

## Architecture

```text
OFFLINE DATA PIPELINE

OpenStreetMap PBF       Region boundary       Local DEM rasters
        \                     |                     /
         -> acquire -> normalize -> sample -> validate
                                |
                                v
                    Versioned rail database
             geometry + attributes + elevation + quality
                                |
                         publish immutable version
                                |
                                v
RUNTIME APPLICATION

React + MapLibre  <---------- HTTPS ---------->  Application API
       |                                             |
 map and workflow                         snap, route, profile, export
                                                     |
                                                     v
                                           Active read-only dataset
```

Large generated datasets are hosted by the backend or object storage and are not committed to Git. The repository contains application code, configuration, tests, documentation, and small presentation assets.

## Current status

Available now:

- React, TypeScript, Vite, and MapLibre dashboard.
- Texas state and county display layers.
- Click-based origin and destination selection.
- Five precomputed Amarillo–Fort Worth pilot routes.
- PBF corridor acquisition research utility.
- SQLite horizontal/elevation database builder.
- Database integrity and schema tests.

Not yet available:

- FastAPI or another runtime web API.
- Dynamic routing from browser-selected points.
- A validated statewide routing graph and promoted dataset.
- Live elevation/grade comparison.
- Corridor export and ZIP download through the UI.
- Automated dataset publishing and production deployment.

Detailed tasks, dependencies, test criteria, and deliveries are maintained in `TODO.md`.

## User guide

### Run the dashboard

```bash
npm install
npm run dev
```

Open the local address printed by Vite.

### Explore the current pilot

1. Use the layer controls to show or hide map layers.
2. Click a visible railway segment to set the origin.
3. Click another railway segment to set the destination.
4. Select a precomputed route card to highlight that candidate.
5. Use **Reset Stations** to clear both points.

The selected points currently demonstrate the intended interaction only. They do not change the precomputed pilot routes, and output options are not functional yet.

The large railway display GeoJSON is intentionally not stored in Git. Until the frontend uses a configured backend data URL, a fresh clone must generate or locally provide that layer before it can be displayed.

## Developer guide

### Frontend commands

```bash
npm run dev
npm run lint
npm run build
npm run preview
```

Primary files:

```text
src/App.tsx
src/components/MapView.tsx
src/App.css
src/index.css
```

Rebuild lightweight map files when the required local GIS sources are available:

```bash
bash scripts/prepare-map-data.sh
```

### Database commands

Install focused Python packages:

```bash
python3 -m pip install -r requirements-data.txt
```

System dependencies `ogr2ogr` and `osmium` must also be installed.

Convert a filtered railway PBF:

```bash
python3 data/rail_database_builder.py prepare-gpkg \
  --input-pbf networks/texas.osm.pbf \
  --output-gpkg backend_data/staging/texas-rail.gpkg
```

Build a database with local DEM rasters:

```bash
python3 data/rail_database_builder.py build \
  --input-gpkg backend_data/staging/texas-rail.gpkg \
  --layer lines \
  --dem-dir data/elevation/texas_dem \
  --output backend_data/tx_rail_v1/rail.sqlite \
  --dataset-id tx_rail_v1 \
  --sample-interval-m 50
```

Inspect and validate:

```bash
python3 data/rail_database_builder.py inspect \
  --database backend_data/tx_rail_v1/rail.sqlite

python3 data/rail_database_builder.py validate \
  --database backend_data/tx_rail_v1/rail.sqlite
```

Generated PBF, GeoPackage, DEM, SQLite, Parquet, ZIP, PMTiles, and large GeoJSON artifacts belong in backend-managed storage, not Git.

## Documentation

- `AGENTS.md` — repository rules and collaboration guidance.
- `TODO.md` — tasks, dependencies, test criteria, and deliveries.
- `README.md` — product overview, modules, architecture, and usage.
