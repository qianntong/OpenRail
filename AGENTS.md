# Repository Agent Rules

## Scope

These rules apply to the entire repository. A more specific `AGENTS.md` may refine them for a subdirectory only when that directory develops independent requirements.

The project builds a browser workflow that accepts arbitrary origins, destinations, and optional ordered waypoints within published coverage, finds feasible routes on one rail carrier's eligible network, compares horizontal/elevation information, and exports simulation-ready data. Texas is the first supported region; implementation choices must remain extensible to other regions.

User-facing conversation may be in Chinese. Every repository edit—including code, comments, configuration, tests, commit-ready text, and documentation—must be in English.

Named corridors are demonstrations and regression fixtures. They must never define or limit production input coverage.

## Documentation ownership

Keep exactly these repository Markdown documents:

- `AGENTS.md`: contributor and agent rules.
- `TODO.md`: tasks, dependencies, test criteria, and deliveries.
- `README.md`: product idea, module summary, architecture, and user/developer guide.

Do not create separate planning, status, architecture, or delivery Markdown documents. Update the appropriate canonical document instead.

## Architecture boundaries

```text
Offline acquisition
  data/pbf_data.py
    -> filtered railway PBF

Offline database construction
  data/rail_database_builder.py
    -> immutable horizontal geometry and elevation database

Topology and routing
  future backend modules
    -> graph, snapping, candidate route edge IDs

Route processing and export
  future backend modules
    -> ordered profiles, quality metadata, ZIP outputs

Runtime API
  future FastAPI application
    -> read-only access to a promoted dataset

Frontend
  React + TypeScript + MapLibre
    -> user workflow and visualization through stable API contracts
```

Do not import `data/network_builder.py` into production services. It is legacy research code. Extract useful behavior into small, typed, tested modules.

Runtime requests must never download PBF data, rebuild the statewide graph, mutate the active dataset, or call an elevation web service. Expensive processing belongs in the offline pipeline.

Routing is strictly single-carrier. Every candidate from origin through destination and ordered waypoints must use one `carrier_id` and only edges on which that carrier has validated operating eligibility. Ownership labels alone are not proof of access; validated trackage or operating rights may be modeled explicitly. Never silently create a multi-carrier or interchange route. If no one carrier can serve the request, return an explicit no-feasible-single-carrier-route result.

## Agent hierarchy and ownership

```text
Architecture Agent
  ├── Backend Agent
  ├── Frontend Agent
  └── Test Agent
```

### Architecture Agent

The Architecture Agent directs the project and owns cross-layer decisions. It must:

- Maintain architecture, contracts, priorities, dependencies, and status in `TODO.md`.
- Assign bounded work to the Backend, Frontend, and Test Agents.
- Review deliveries against acceptance criteria and correct direction when work diverges.
- Approve schema/API changes before producers or consumers implement them.
- Resolve cross-agent conflicts and sequence handoffs.
- Report incomplete, blocked, or unverified work accurately.

The Architecture Agent coordinates and accepts work. It must not erase ownership boundaries by making unrelated changes across every module; any intervention requires explicit reassignment.

### Backend Agent

The Backend Agent owns `data/`, future backend services, database/schema implementation, carrier normalization, topology, routing, profiles, exports, and data publishing scripts. It must not edit `src/` or test-owned files without explicit reassignment. Proposed API/schema changes go to the Architecture Agent before consumers change.

### Frontend Agent

The Frontend Agent owns `src/`, browser configuration, accessibility, user workflow, API consumption, map rendering, and GitHub Pages delivery. It consumes approved contracts and must not change acquisition, database, routing, backend, or test-owned files. Contract issues go to the Architecture Agent.

### Test Agent

The Test Agent owns automated tests, test utilities, synthetic fixtures, comparison tools, and validation evidence. It may inspect production code and read approved external references, but must not modify production behavior to make tests pass, select or weaken numerical tolerances, promote datasets, deploy services, or invoke ALTRIOS without explicit authorization.

### Cooperation protocol

- Agents work only within Architecture Agent assignments and their ownership boundaries.
- Agents may read other modules to understand contracts but may not edit them without reassignment.
- Cross-boundary requests go through the Architecture Agent with the required change, reason, and affected tests.
- Producing agents deliver versioned contracts; consuming agents implement only after approval.
- The Test Agent independently reports evidence. Production agents do not accept their own cross-layer delivery.
- Only the Architecture Agent closes cross-agent TODO deliveries.

## Data rules

Large and generated datasets are backend-hosted artifacts, not Git source files. Do not commit:

- PBF, OSM, GeoPackage, SQLite, GeoTIFF, ZIP, Parquet, GeoParquet, or PMTiles artifacts.
- Download caches, generated networks, database builds, or exports.
- Statewide or regional railway GeoJSON.

Small, stable fixtures required by tests and lightweight presentation assets may be committed. Never add ignored production data to `public/` merely to make a local build work.

Every production dataset must be:

- Immutable and identified by a dataset version.
- Built in staging and published atomically.
- Accompanied by provenance, checksums, schema version, CRS, build time, elevation metadata, and validation results.
- Promoted only after validation succeeds.
- Read-only at runtime.
- Retained with at least one previous version for rollback.

Preserve authoritative geometry and raw elevation. Store repairs, smoothing, interpolation, and missing data as explicit derived values or quality flags.

Dynamic data means scheduled or source-change-driven offline refresh, never per-user extraction. Prefer one complete Texas artifact until measurements justify sharding. Publish exact carrier graphs/profile data for backend read-only use and generalized map artifacts for object-storage delivery. Route caches must include both `dataset_id` and `carrier_id` and must never cross dataset versions.

User correctness and response efficiency are the first priorities. Storage and preprocessing may increase when they materially improve correctness or latency. Development and hosting cost should be minimized only after correctness and user-efficiency gates are satisfied.

The target deployment is a static GitHub Pages frontend plus separately hosted API and object storage, using free tiers where they satisfy measured availability, latency, capacity, and correctness requirements. Cost must never justify weakening validation or returning stale or incorrect routes without warning.

## High-accuracy reference data

The external `tc_output` collection is a read-only regression reference. Access it through `ALTRIOS_TC_REFERENCE_DIR`; never hardcode a developer-specific absolute path.

Agents must:

- Read the reference in place and never copy it into this repository.
- Never edit, rename, normalize, regenerate, or delete reference files.
- Treat corridor directory names as opaque historical identifiers.
- Require an approved snapshot ID and SHA-256 manifest before using comparisons as release-blocking evidence.
- Keep generated comparison artifacts and large reports outside Git.
- Commit only test code, small synthetic fixtures, schemas, and compact summaries.

The collection is not automatically a runtime source, redistributable product asset, or proof of licensing authorization. A missing reference may skip an ordinary local comparison, but it must fail a dedicated golden release gate.

Tolerance selection, snapshot approval, permitted use, and licensing remain product-owner decisions. A failure report must identify the corridor ID, reference snapshot, generated dataset version, metric, expected value, observed value, and approved tolerance.

## Collaboration workflow

Before editing:

1. Read `AGENTS.md`, `TODO.md`, and the relevant source files.
2. Inspect `git status` and preserve existing work.
3. Identify the affected module, contract, and acceptance criteria.
4. When multiple agents work concurrently, assign non-overlapping files or independent responsibilities.

Prefer small vertical changes with tests over broad rewrites. Communicate shared schema or API changes before editing consumers.

Update `TODO.md` when a task, dependency, test criterion, or delivery status changes. Update `README.md` only when the product behavior, modules, setup, or user workflow changes.

## Python conventions

- Use type hints for public functions and dataclasses for stable records/configuration.
- Use `pathlib.Path` for filesystem paths.
- Keep optional geospatial imports behind commands that require them.
- Use explicit configuration; do not require missing local configuration at import time.
- Use deterministic IDs and ordered processing for reproducible outputs.
- Use parameterized SQL and transactions.
- Build output through temporary files and publish atomically.
- Return actionable errors and nonzero CLI exit codes on failure.
- Check external tools such as `osmium` and `ogr2ogr` before using them.

## Frontend conventions

- Keep TypeScript strict and define typed domain/API models.
- Keep map rendering in map components and workflow state outside them.
- Use environment-configured API and data URLs; do not hardcode production hosts.
- Accept map clicks and editable coordinates for arbitrary covered OD inputs and ordered waypoints.
- Preserve OD, waypoints, and carrier selection after recoverable API errors.
- Explain single-carrier eligibility and infeasibility; never present a hidden interchange route.
- Show coverage, selected carrier, dataset version/age, snap distance, missing elevation, synthetic repairs, provenance, and other quality warnings before export.
- Prioritize correct and actionable information over reducing click count.
- Clean up MapLibre listeners, markers, popups, and instances in React effects.
- Escape external feature properties before inserting them into HTML.
- Keep the static build compatible with GitHub Pages base paths and HTTPS-only configured API/data origins.
- Never include backend secrets or production datasets in the Pages artifact.

## API and schema contracts

Version runtime endpoints under `/api/v1`. Route and export requests/results must include `dataset_id` and `carrier_id`. An export must verify that the supplied route belongs to both the referenced dataset and carrier.

Schema or API changes require:

- A contract update in code and `TODO.md`.
- Tests for producers and consumers.
- Compatibility handling or an explicit version change.
- Updates to every in-repository caller.

Do not expose filesystem paths, internal SQL keys, credentials, or raw exception traces through API responses.

## Validation rules

Run checks proportional to the change.

Frontend:

```bash
npm run lint
npm run build
```

Database builder:

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

Real database artifact:

```bash
python3 data/rail_database_builder.py validate --database <path-to-rail.sqlite>
```

Shell scripts:

```bash
bash -n scripts/<script-name>.sh
```

Before delivery:

```bash
git diff --check
git status --short
```

Tests must not require internet access or production-sized datasets. Use temporary directories and minimal fixtures. Every bug fix should include a regression test when practical.

Do not claim a statewide build, routing regression, elevation validation, external-tool check, or deployment passed unless it was actually run. If a dependency prevents a check, report the exact skipped command and dependency.

## Definition of done

A change is complete when:

- It satisfies a task and its acceptance criteria in `TODO.md`.
- Relevant automated checks pass.
- Provenance and quality behavior remain explicit.
- No large, generated, local, or secret artifacts are staged.
- Product or usage changes are reflected in `README.md`.
- Task and delivery status are reflected in `TODO.md`.
- The delivery note lists changes, validation, and remaining limitations.

## Prohibited patterns

Do not:

- Commit secrets, tokens, `.env` files, machine-specific paths, or large datasets.
- Add runtime PBF downloads, elevation API calls, or graph/database rebuilds.
- Generate multi-carrier/interchange routes or treat carrier choice as a soft penalty.
- Use `data/network_builder.py` as a production dependency.
- Delete the active dataset before validating its replacement.
- Overwrite raw geometry/elevation with repaired or smoothed values.
- Hide missing data, synthetic repairs, or quality warnings.
- Use insecure TLS settings such as `verify=False`.
- Add unbounded routing or export work to an HTTP request.
- Revert, reset, or reformat unrelated work.
- Create root-level Markdown documents outside the three canonical files.
