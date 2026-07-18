# Project Tasks, Dependencies, Tests, and Deliveries

This is the canonical execution plan for the Texas Rail Corridor Dashboard. Update checkboxes only when the implementation and listed test criteria are complete.

Priority order is: user-visible correctness, user response efficiency, data/storage efficiency, then development and hosting cost. Free-tier deployment and minimal operational complexity are requirements only when they do not weaken correctness, availability, or measured latency.

## Agent work board

The Architecture Agent owns this board, assigns work, approves contracts, tracks dependencies/status, corrects direction, and accepts deliveries after independent Test Agent evidence.

| Agent | Owned work | Current focus | Boundary |
| --- | --- | --- | --- |
| Architecture Agent | Product/data/API contracts, sequencing, TODO status, cross-agent acceptance | P0 decisions and delivery coordination | Does not bypass module ownership without explicit reassignment |
| Backend Agent | `data/`, future backend, schemas, acquisition, database, carrier topology/routing, profiles, exports, publishing | P1–P4 | Does not edit `src/` or test-owned files |
| Frontend Agent | `src/`, browser/API client, map UX, accessibility, GitHub Pages build | P5 and frontend portion of P6 | Does not edit backend/data or test-owned files |
| Test Agent | `tests/`, test utilities, synthetic fixtures, golden comparison, release evidence | Cross-phase criteria and P7 | Does not change production behavior, tolerances, promotion, or deployment |

Cross-boundary changes require an Architecture Agent handoff. Production agents deliver implementation; the Test Agent delivers evidence; the Architecture Agent alone marks a cross-agent delivery complete.

## Current baseline

Implemented:

- [x] React, TypeScript, Vite, and MapLibre dashboard shell.
- [x] Texas state/county layers and a precomputed Amarillo–Fort Worth route preview.
- [x] Click-based origin and destination selection.
- [x] PBF acquisition research utility in `data/pbf_data.py`.
- [x] Versioned SQLite horizontal/elevation database builder in `data/rail_database_builder.py`.
- [x] Database schema, grade, tag parsing, R-tree, and validation unit tests.
- [x] Large/generated data exclusions in `.gitignore`.

Known limitations:

- [ ] No FastAPI backend exists.
- [ ] Browser-selected points do not trigger routing.
- [ ] Route cards use a static pilot file.
- [ ] Output controls cannot generate or download files.
- [ ] `public/data/us-south-railways.geojson` is ignored and absent after a fresh clone, but the frontend still references it.
- [ ] `pbf_data.py` disables TLS verification, skips existing downloads, and imports a missing `builder_config` in `main()`.
- [ ] `network_builder.py` mixes research stages and depends on unavailable local configuration/data.
- [ ] A real statewide database build and DEM validation have not been run.
- [ ] The legacy router only penalizes non-target operators; it does not enforce a strict single-carrier route.
- [ ] Current named corridors are fixtures only and do not demonstrate arbitrary production OD support.
- [ ] The external high-accuracy `tc_output` corpus is not yet registered as an immutable checksum-identified snapshot.

## P0 — Lock product, data, carrier, and test contracts

**Owner:** Architecture Agent. **Contributors:** Backend and Frontend Agents. **Verifier:** Test Agent.

Tasks:

- [ ] Confirm initial coverage: recommended Texas plus a boundary buffer.
- [ ] Define arbitrary origin, destination, and ordered waypoint limits within published coverage.
- [ ] Confirm horizontal sampling interval: recommended 25 m for the production dataset and 50 m for fast prototype builds.
- [ ] Confirm local DEM source, resolution, vertical datum, and units.
- [ ] Define maximum endpoint snap distance.
- [ ] Store inactive rail with status flags and exclude it from routing by default.
- [ ] Define canonical `carrier_id`, alias normalization, and unknown/unmapped behavior.
- [ ] Define edge eligibility independently from ownership using a versioned carrier-access model for direct operation and validated trackage/operating rights.
- [ ] Define carrier discovery: determine carriers eligible at every OD/waypoint, require one selected carrier for routing, and return explicit infeasibility when no single carrier serves the complete request.
- [ ] Explicitly prohibit carrier switching and interchange routes.
- [ ] Define dataset promotion thresholds and rollback retention.
- [ ] Write schema/API version constants and compatibility policy.
- [ ] Define user-facing correctness, route latency, map latency, and availability targets before choosing storage/hosting tradeoffs.
- [ ] Define `ALTRIOS_TC_REFERENCE_DIR` as the read-only external regression mount.
- [ ] Obtain product-owner permission/licensing confirmation for reference use.
- [ ] Freeze or identify an immutable `tc_output` snapshot and generate a SHA-256 manifest without copying its files.
- [ ] Approve an initial Texas regression subset; corridor names remain opaque fixture IDs.
- [ ] Approve numerical tolerance policy with units, rationale, approver, and date.

Test criteria:

- [ ] A sample manifest validates all required provenance and CRS fields.
- [ ] A fixture demonstrates active, inactive, missing-elevation, and synthetic-edge quality states.
- [ ] Contract fixtures demonstrate one eligible carrier, multiple eligible carrier choices, no common carrier, and forbidden carrier switching.
- [ ] Every selected external reference file matches the approved checksum manifest.

Delivery:

- [ ] Approved product/data/carrier/API contract, reference snapshot ID, checksum manifest, and tolerance policy represented in code/tests where applicable.

## P1 — Reliable dynamic acquisition

**Owner:** Backend Agent. **Contract approval:** Architecture Agent. **Verification:** Test Agent.

Tasks:

- [ ] Add an explicit CLI to `data/pbf_data.py`; remove the missing `builder_config` dependency.
- [ ] Replace corridor-specific production acquisition with a versioned region/source registry; user OD requests never trigger extraction.
- [ ] Restore TLS verification.
- [ ] Add request timeout, bounded retries, and atomic downloads.
- [ ] Detect changes with ETag, Last-Modified, or checksum instead of blindly reusing cached files.
- [ ] Record source URL, region, time, checksum, and license metadata.
- [ ] Buffer study areas in a projected CRS using meters.
- [ ] Write acquisition output into an immutable staging directory.
- [ ] Preserve the active and previous dataset until a new build is validated.
- [ ] Use unique per-build paths, a process lock, and idempotent commands so concurrent schedules cannot collide.
- [ ] Schedule source checks and make unchanged sources a no-op.
- [ ] Keep XML output only for legacy compatibility; production continues filtered PBF → GeoPackage → database.

Test criteria:

- [ ] Unit tests mock downloads and cover fresh, unchanged, retry, partial, and failed requests.
- [ ] CLI tests verify single-region and cross-region command construction without network access.
- [ ] Invalid source configuration fails before invoking `osmium`.
- [ ] Two overlapping scheduled runs cannot corrupt staging or the active pointer.

Delivery:

- [ ] Reproducible filtered railway PBF plus acquisition manifest.

## P2 — Horizontal geometry and elevation database

**Owner:** Backend Agent. **Contract approval:** Architecture Agent. **Verification:** Test Agent.

Implemented in `data/rail_database_builder.py`:

- [x] `prepare-gpkg`, `build`, `validate`, and `inspect` commands.
- [x] Versioned SQLite schema with dataset, edge, elevation sample, issue, and R-tree tables.
- [x] WGS84 LineString WKB, metric lengths, bounds, source IDs, and normalized tags.
- [x] Configurable metric densification and ordered `s_m` samples.
- [x] Local DEM sampling with source and quality flags.
- [x] Raw adjacent-sample grade calculation.
- [x] Explicit `missing_dem` samples when DEM files are unavailable.
- [x] Atomic database publication and JSON manifest.
- [x] SQLite integrity, count, R-tree, orphan, and distance validation.

Remaining tasks:

- [ ] Install the data dependencies and run a small real fixture build.
- [ ] Add DEM vertical datum, resolution, acquisition time, and raster checksums.
- [ ] Batch/window raster reads for statewide performance.
- [ ] Add exact nearest-edge queries using the R-tree candidate set.
- [ ] Benchmark database size/time at 50 m, 25 m, and 10 m intervals.
- [ ] Retain raw elevation and add versioned derived smoothing fields/tables.
- [ ] Record invalid geometry, duplicate geometry, and source-tag quality metrics.
- [ ] Preserve raw OSM owner/operator tags and normalization provenance.
- [ ] Add versioned `carriers` and `edge_carrier_access` data with access basis, confidence, source, and routable status.
- [ ] Exclude uncertain/unmapped carrier access from routing by default and report its coverage impact.

Test criteria:

- [x] Standard-library schema and processing tests pass.
- [ ] Fixture GeoPackage produces deterministic edge IDs and sample counts.
- [ ] Carrier normalization fixtures preserve raw tags and produce deterministic carrier/access records.
- [ ] Fixture DEM produces expected elevation and grade within tolerance.
- [ ] Missing/nodata/outside-coverage rasters produce the correct quality flags.
- [ ] Interrupted build never replaces the prior database.
- [ ] A real artifact passes the `validate` command.

Delivery:

- [ ] `tx_rail_<version>/rail.sqlite`, manifest, and validation report in backend storage.

## P3 — Topology and routing graph

**Owner:** Backend Agent. **Contract approval:** Architecture Agent. **Verification:** Test Agent.

Tasks:

- [ ] Extract filtering/classification rules from `network_builder.py` into configuration-driven modules.
- [ ] Split LineStrings at true junctions while preserving source-edge mappings.
- [ ] Detect exact/reversed duplicates.
- [ ] Snap near-coincident endpoints with a documented tolerance and audit record.
- [ ] Create stable node IDs, `from_node`, and `to_node` relationships.
- [ ] Calculate connected components and connectivity metrics.
- [ ] Store synthetic repairs as separate strongly penalized edges.
- [ ] Build one deterministic eligible graph per `(dataset_id, carrier_id)` from database edge IDs.
- [ ] Prevent synthetic repairs and traversal from crossing carriers.
- [ ] Implement nearest-edge snapping only within the selected carrier graph.
- [ ] Support arbitrary covered OD coordinates and ordered optional waypoints; named corridors remain regression fixtures only.
- [ ] Generate three candidate routes by default and enforce a maximum of five.
- [ ] Deduplicate insignificant service-track route variants.
- [ ] Replace the legacy global-largest-component and non-target-carrier penalty behavior.
- [ ] Return structured `unsupported_carrier`, `outside_coverage`, `snap_too_far`, and `no_single_carrier_route` failures.

Test criteria:

- [ ] Minimal topology fixtures cover junctions, parallel lines, disconnected components, inactive track, and synthetic repairs.
- [ ] Stable input produces stable IDs and route ordering.
- [ ] Fixed OD regression pairs remain reachable within agreed distance tolerances.
- [ ] Every candidate edge is eligible for the requested `carrier_id`; carrier switching is impossible.
- [ ] Points beyond the snap limit and disconnected OD pairs return explicit failures.

Delivery:

- [ ] Versioned carrier-specific routing graphs, topology report, and fixture-corridor regression report.

## P4 — Runtime backend API

**Owner:** Backend Agent. **Contract approval:** Architecture Agent. **Verification:** Test Agent.

Dependencies to add when this phase starts:

- FastAPI, Uvicorn, Pydantic, and an HTTP/API test client.

Tasks:

- [ ] Create a modular backend package; do not import the legacy builder.
- [ ] Load one promoted dataset once at application startup.
- [ ] Implement `GET /api/v1/health` and `GET /api/v1/dataset`.
- [ ] Implement carrier-eligibility discovery for supplied OD/waypoints.
- [ ] Implement `POST /api/v1/routes` with typed request/response models.
- [ ] Build ordered horizontal/elevation profiles from selected route edge IDs.
- [ ] Implement a documented independent travel-time/energy estimate.
- [ ] Implement `POST /api/v1/exports` and stream a validated ZIP.
- [ ] Verify route ID and dataset ID ownership before export.
- [ ] Require `carrier_id` for route generation and bind every route/profile/export to both `dataset_id` and `carrier_id`.
- [ ] Add request limits, timeouts, structured errors, and cache keys.
- [ ] Cache immutable results by dataset, carrier, snapped edge/position, ordered waypoints, and route options; never share cache entries across versions.

Test criteria:

- [ ] Contract tests cover readiness, valid routes, validation errors, no-route cases, stale dataset IDs, and exports.
- [ ] Contract tests cover eligible-carrier discovery, strict same-carrier routing, unsupported carrier, and no common carrier.
- [ ] Runtime tests do not access the network or mutate the active dataset.
- [ ] ZIP manifest lists request, dataset version, quality flags, schemas, and checksums.
- [ ] ALTRIOS-compatible export remains behind the authorized file boundary.

Delivery:

- [ ] Container-ready API serving routes and exports from a read-only promoted dataset.

## P5 — Frontend/backend integration

**Owner:** Frontend Agent. **Contract approval:** Architecture Agent. **Verification:** Test Agent.

Tasks:

- [ ] Add `VITE_API_BASE_URL` and `VITE_DATA_BASE_URL` configuration.
- [ ] Stop depending on ignored local production railway GeoJSON.
- [ ] Define TypeScript models matching `/api/v1` contracts.
- [ ] Add arbitrary editable OD coordinates, ordered optional waypoints, and route count.
- [ ] Display eligible single-carrier choices; auto-select only when the approved contract makes the choice unambiguous.
- [ ] Require carrier confirmation before routing when multiple carriers are eligible.
- [ ] Show original points, snapped points, snap distances, and connectors.
- [ ] Replace static route cards with API candidates.
- [ ] Label every route with the selected carrier and show distance, access notes, elevation/grade summary, provenance, and warnings.
- [ ] Show explicit no-eligible-carrier and no-feasible-single-carrier-route states; never suggest an interchange route.
- [ ] Implement loading, empty, retry, and recoverable error states.
- [ ] Preserve OD, waypoint order, and carrier selection on retry or temporary backend failure.
- [ ] Notify users when a newer promoted dataset is available without silently replacing active work.
- [ ] Add output selection, export progress, and ZIP download.
- [ ] Display active dataset version and age.
- [ ] Preserve the static pilot as an optional offline demo, not the dynamic production path.
- [ ] Lazy-load or split MapLibre code; the current production JavaScript chunk is approximately 1.23 MB and triggers Vite's 500 kB warning.

Test criteria:

- [ ] Component tests cover the workflow from endpoint input through download.
- [ ] API mocks cover typed/clicked inputs, waypoint ordering, carrier choice, cross-carrier rejection, outside coverage, large snap distance, no route, missing DEM, dataset refresh, retry, and export failure.
- [ ] Map interactions clean up listeners/markers across rerenders.
- [ ] `npm run lint` and `npm run build` pass.
- [ ] Define and enforce a production bundle-size target.

Delivery:

- [ ] Browser workflow connected to a configurable backend without committed large data.

## P6 — Deployment and dynamic publishing

**Owner:** Architecture Agent. **Deliverers:** Backend Agent for API/data and Frontend Agent for GitHub Pages. **Verification:** Test Agent.

Tasks:

- [ ] Benchmark and choose free-tier backend compute and object-storage providers against correctness, availability, latency, storage, and build limits.
- [ ] Upload immutable database/map artifacts and lightweight manifests.
- [ ] Keep exact carrier routing/profile artifacts backend-local/read-only and serve generalized map artifacts separately from object storage.
- [ ] Publish `active.json` only after build and regression validation.
- [ ] Add rollback to the prior active version.
- [ ] Deploy frontend and API over HTTPS with CORS restricted to approved origins.
- [ ] Deploy the static frontend through GitHub Pages with repository-safe Vite base paths and build-time API/data URLs.
- [ ] Provide explicit unavailable/waking/retry states for free-tier backend cold starts.
- [ ] Add rate limits, temporary export isolation, logs, metrics, and health checks.
- [ ] Run multi-user route/export load tests.
- [ ] Document backup, retention, recovery, and secret management.

Test criteria:

- [ ] Failed builds cannot change the active dataset.
- [ ] Rollback restores the prior version without rebuilding.
- [ ] Fresh frontend deployment fetches map data from configured storage/backend.
- [ ] The GitHub Pages artifact contains no backend secret or production dataset.
- [ ] Free-tier cold-start/capacity behavior meets approved user-efficiency targets or blocks release/provider selection.
- [ ] Defined concurrent-user and response-time targets pass.

Delivery:

- [ ] Public prototype with monitored API and versioned backend-hosted datasets.

## Dependencies

Frontend:

- Node.js and npm.
- React, TypeScript, Vite, and MapLibre from `package.json`.

Offline data pipeline:

- Python 3.
- Python packages in `requirements-data.txt`: GeoPandas, Shapely, PyProj, and Rasterio.
- System commands: GDAL/`ogr2ogr` and `osmium-tool`.
- Source data: regional OSM PBF, study-area boundary, and local DEM GeoTIFFs.

Future backend:

- FastAPI, Uvicorn, and Pydantic; versions will be locked when P4 begins.
- Backend compute and object storage; provider selection remains open.

## Required validation before delivery

```bash
npm run lint
npm run build
python3 -m unittest discover -s tests -p 'test_*.py'
git diff --check
git status --short
```

Run when relevant:

```bash
bash -n scripts/prepare-map-data.sh
python3 data/rail_database_builder.py validate --database <path-to-rail.sqlite>
```

## Delivery checklist

- [ ] Implementation and acceptance criteria are complete.
- [ ] Relevant validation commands pass and skipped checks are reported.
- [ ] No secret, local environment file, or large/generated artifact is staged.
- [ ] Dataset/API/schema versions and quality metadata are correct.
- [ ] `README.md` reflects user-visible behavior and setup.
- [ ] This TODO reflects the completed and remaining work.
- [ ] Delivery notes identify changed modules, tests run, and limitations.
