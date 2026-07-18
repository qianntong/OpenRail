"""Build a versioned rail geometry and elevation database.

This module is the offline boundary between source-data extraction and runtime
routing. ``pbf_data.py`` produces a corridor/region PBF. That PBF is converted
to a GeoPackage, normalized here, sampled against local DEM rasters, and stored
in one SQLite database.

The database intentionally stores authoritative WGS84 LineStrings as WKB and
elevation samples in a separate one-to-many table. Route construction can then
join ordered edge IDs to exact horizontal geometry and elevation without
calling an elevation web API.

Required only for the geospatial ``build`` command:
    geopandas, shapely, pyproj

Required only when ``--dem-dir`` is used:
    rasterio

Schema creation, inspection, and validation use only the Python standard
library so database artifacts remain easy to test and inspect.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Protocol, Sequence


SCHEMA_VERSION = "1.0.0"
DEFAULT_METRIC_CRS = "ESRI:102009"
DEFAULT_SAMPLE_INTERVAL_M = 50.0
EXCLUDED_RAIL_STATUSES = {
    "abandoned",
    "construction",
    "disused",
    "platform",
    "proposed",
    "razed",
}
EDGE_ATTRIBUTE_FIELDS = (
    "name",
    "railway",
    "operator",
    "usage",
    "service",
    "maxspeed",
    "other_tags",
)
OTHER_TAG_PATTERN = re.compile(r'"((?:\\.|[^"\\])*)"=>"((?:\\.|[^"\\])*)"')


@dataclass(frozen=True)
class BuildConfig:
    dataset_id: str
    source_path: str
    source_layer: str = "lines"
    metric_crs: str = DEFAULT_METRIC_CRS
    sample_interval_m: float = DEFAULT_SAMPLE_INTERVAL_M
    minimum_edge_length_m: float = 10.0
    include_inactive: bool = False

    def validate(self) -> None:
        if not self.dataset_id.strip():
            raise ValueError("dataset_id must not be empty")
        if self.sample_interval_m <= 0:
            raise ValueError("sample_interval_m must be greater than zero")
        if self.minimum_edge_length_m < 0:
            raise ValueError("minimum_edge_length_m must not be negative")


@dataclass(frozen=True)
class ElevationResult:
    elevation_m: float | None
    source_name: str | None
    quality_flag: str


@dataclass(frozen=True)
class EdgeRecord:
    edge_id: str
    source_feature_id: str | None
    geometry_wkb: bytes
    length_m: float
    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float
    railway: str | None = None
    operator: str | None = None
    usage: str | None = None
    service: str | None = None
    status: str | None = None
    synthetic: bool = False
    attributes: dict[str, Any] | None = None


@dataclass(frozen=True)
class SampleRecord:
    sample_index: int
    s_m: float
    lon: float
    lat: float
    elevation_m: float | None
    grade_pct: float | None
    elevation_source: str | None
    quality_flag: str


class ElevationSampler(Protocol):
    def sample(self, lon: float, lat: float) -> ElevationResult:
        """Return elevation and provenance for one WGS84 point."""

    def close(self) -> None:
        """Release any raster resources."""


class MissingElevationSampler:
    """Sampler used when DEM data is unavailable.

    It still writes horizontal samples. Missing values are explicit and can be
    rejected later when an elevation-dependent export is requested.
    """

    def sample(self, lon: float, lat: float) -> ElevationResult:
        del lon, lat
        return ElevationResult(None, None, "missing_dem")

    def close(self) -> None:
        return None


class RasterElevationSampler:
    """Sample one or more local DEM rasters in priority order."""

    def __init__(self, raster_paths: Sequence[Path]) -> None:
        if not raster_paths:
            raise ValueError("at least one raster path is required")
        try:
            import rasterio
            from pyproj import Transformer
        except ImportError as exc:
            raise RuntimeError(
                "DEM sampling requires rasterio and pyproj"
            ) from exc

        self._transformer_type = Transformer
        self._datasets = [rasterio.open(path) for path in raster_paths]
        self._transformers: dict[str, Any] = {}

    def _transformer(self, crs: Any) -> Any:
        key = str(crs)
        if key not in self._transformers:
            self._transformers[key] = self._transformer_type.from_crs(
                "EPSG:4326", crs, always_xy=True
            )
        return self._transformers[key]

    def sample(self, lon: float, lat: float) -> ElevationResult:
        for dataset in self._datasets:
            x, y = self._transformer(dataset.crs).transform(lon, lat)
            bounds = dataset.bounds
            if not (bounds.left <= x <= bounds.right and bounds.bottom <= y <= bounds.top):
                continue

            value = next(dataset.sample([(x, y)], indexes=1, masked=True))[0]
            if getattr(value, "mask", False):
                return ElevationResult(None, Path(dataset.name).name, "dem_nodata")

            elevation = float(value)
            if dataset.nodata is not None and math.isclose(elevation, float(dataset.nodata)):
                return ElevationResult(None, Path(dataset.name).name, "dem_nodata")
            if not math.isfinite(elevation):
                return ElevationResult(None, Path(dataset.name).name, "dem_nodata")
            return ElevationResult(elevation, Path(dataset.name).name, "ok")

        return ElevationResult(None, None, "outside_dem_coverage")

    def close(self) -> None:
        for dataset in self._datasets:
            dataset.close()


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS dataset_versions (
    dataset_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('building', 'ready', 'failed')),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    source_path TEXT NOT NULL,
    source_layer TEXT NOT NULL,
    source_sha256 TEXT,
    source_crs TEXT,
    geometry_crs TEXT NOT NULL DEFAULT 'EPSG:4326',
    metric_crs TEXT NOT NULL,
    sample_interval_m REAL NOT NULL,
    build_config_json TEXT NOT NULL,
    edge_count INTEGER NOT NULL DEFAULT 0,
    sample_count INTEGER NOT NULL DEFAULT 0,
    elevation_coverage_pct REAL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS rail_edges (
    edge_pk INTEGER PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES dataset_versions(dataset_id) ON DELETE CASCADE,
    edge_id TEXT NOT NULL,
    source_feature_id TEXT,
    geometry_wkb BLOB NOT NULL,
    geometry_type TEXT NOT NULL DEFAULT 'LineString',
    geometry_crs TEXT NOT NULL DEFAULT 'EPSG:4326',
    length_m REAL NOT NULL CHECK (length_m >= 0),
    min_lon REAL NOT NULL,
    min_lat REAL NOT NULL,
    max_lon REAL NOT NULL,
    max_lat REAL NOT NULL,
    railway TEXT,
    operator TEXT,
    usage TEXT,
    service TEXT,
    status TEXT,
    synthetic INTEGER NOT NULL DEFAULT 0 CHECK (synthetic IN (0, 1)),
    attributes_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (dataset_id, edge_id)
);

CREATE INDEX IF NOT EXISTS idx_rail_edges_dataset
    ON rail_edges(dataset_id);
CREATE INDEX IF NOT EXISTS idx_rail_edges_source
    ON rail_edges(dataset_id, source_feature_id);

CREATE VIRTUAL TABLE IF NOT EXISTS rail_edge_rtree USING rtree(
    edge_pk,
    min_lon,
    max_lon,
    min_lat,
    max_lat
);

CREATE TABLE IF NOT EXISTS elevation_samples (
    edge_pk INTEGER NOT NULL REFERENCES rail_edges(edge_pk) ON DELETE CASCADE,
    sample_index INTEGER NOT NULL CHECK (sample_index >= 0),
    s_m REAL NOT NULL CHECK (s_m >= 0),
    lon REAL NOT NULL,
    lat REAL NOT NULL,
    elevation_m REAL,
    grade_pct REAL,
    elevation_source TEXT,
    quality_flag TEXT NOT NULL,
    PRIMARY KEY (edge_pk, sample_index)
);

CREATE INDEX IF NOT EXISTS idx_elevation_samples_edge_distance
    ON elevation_samples(edge_pk, s_m);
CREATE INDEX IF NOT EXISTS idx_elevation_samples_quality
    ON elevation_samples(quality_flag);

CREATE TABLE IF NOT EXISTS build_issues (
    issue_pk INTEGER PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES dataset_versions(dataset_id) ON DELETE CASCADE,
    edge_id TEXT,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
    issue_code TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}'
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def connect_database(path: Path | str) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    return connection


def initialize_database(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA_SQL)
    connection.commit()


class RailDatabase:
    """Small repository layer for a single versioned rail database."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        initialize_database(connection)

    def begin_build(
        self,
        config: BuildConfig,
        *,
        source_sha256: str | None,
        source_crs: str | None,
    ) -> None:
        config.validate()
        self.connection.execute(
            """
            INSERT INTO dataset_versions (
                dataset_id, schema_version, status, created_at, source_path,
                source_layer, source_sha256, source_crs, metric_crs,
                sample_interval_m, build_config_json
            ) VALUES (?, ?, 'building', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                config.dataset_id,
                SCHEMA_VERSION,
                utc_now(),
                config.source_path,
                config.source_layer,
                source_sha256,
                source_crs,
                config.metric_crs,
                config.sample_interval_m,
                json.dumps(asdict(config), sort_keys=True),
            ),
        )
        self.connection.commit()

    def insert_edge(self, dataset_id: str, edge: EdgeRecord) -> int:
        cursor = self.connection.execute(
            """
            INSERT INTO rail_edges (
                dataset_id, edge_id, source_feature_id, geometry_wkb, length_m,
                min_lon, min_lat, max_lon, max_lat, railway, operator, usage,
                service, status, synthetic, attributes_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dataset_id,
                edge.edge_id,
                edge.source_feature_id,
                sqlite3.Binary(edge.geometry_wkb),
                edge.length_m,
                edge.min_lon,
                edge.min_lat,
                edge.max_lon,
                edge.max_lat,
                edge.railway,
                edge.operator,
                edge.usage,
                edge.service,
                edge.status,
                int(edge.synthetic),
                json.dumps(edge.attributes or {}, sort_keys=True, default=str),
            ),
        )
        edge_pk = int(cursor.lastrowid)
        self.connection.execute(
            "INSERT INTO rail_edge_rtree VALUES (?, ?, ?, ?, ?)",
            (edge_pk, edge.min_lon, edge.max_lon, edge.min_lat, edge.max_lat),
        )
        return edge_pk

    def insert_samples(self, edge_pk: int, samples: Iterable[SampleRecord]) -> None:
        self.connection.executemany(
            """
            INSERT INTO elevation_samples (
                edge_pk, sample_index, s_m, lon, lat, elevation_m, grade_pct,
                elevation_source, quality_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    edge_pk,
                    sample.sample_index,
                    sample.s_m,
                    sample.lon,
                    sample.lat,
                    sample.elevation_m,
                    sample.grade_pct,
                    sample.elevation_source,
                    sample.quality_flag,
                )
                for sample in samples
            ),
        )

    def record_issue(
        self,
        dataset_id: str,
        severity: str,
        issue_code: str,
        message: str,
        *,
        edge_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO build_issues (
                dataset_id, edge_id, severity, issue_code, message, details_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                dataset_id,
                edge_id,
                severity,
                issue_code,
                message,
                json.dumps(details or {}, sort_keys=True, default=str),
            ),
        )

    def finish_build(self, dataset_id: str, *, notes: str | None = None) -> None:
        counts = self.connection.execute(
            """
            SELECT
                COUNT(DISTINCT e.edge_pk) AS edge_count,
                COUNT(s.sample_index) AS sample_count,
                SUM(CASE WHEN s.elevation_m IS NOT NULL THEN 1 ELSE 0 END) AS covered
            FROM rail_edges e
            LEFT JOIN elevation_samples s ON s.edge_pk = e.edge_pk
            WHERE e.dataset_id = ?
            """,
            (dataset_id,),
        ).fetchone()
        sample_count = int(counts["sample_count"] or 0)
        covered = int(counts["covered"] or 0)
        coverage = (100.0 * covered / sample_count) if sample_count else 0.0
        self.connection.execute(
            """
            UPDATE dataset_versions
            SET status = 'ready', completed_at = ?, edge_count = ?,
                sample_count = ?, elevation_coverage_pct = ?, notes = ?
            WHERE dataset_id = ?
            """,
            (
                utc_now(),
                int(counts["edge_count"] or 0),
                sample_count,
                coverage,
                notes,
                dataset_id,
            ),
        )
        self.connection.commit()

    def fail_build(self, dataset_id: str, message: str) -> None:
        self.connection.execute(
            """
            UPDATE dataset_versions
            SET status = 'failed', completed_at = ?, notes = ?
            WHERE dataset_id = ?
            """,
            (utc_now(), message, dataset_id),
        )
        self.connection.commit()

    def summary(self) -> dict[str, Any]:
        dataset = self.connection.execute(
            "SELECT * FROM dataset_versions ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if dataset is None:
            return {"schema_version": SCHEMA_VERSION, "dataset": None}
        issue_counts = {
            row["severity"]: row["count"]
            for row in self.connection.execute(
                """
                SELECT severity, COUNT(*) AS count
                FROM build_issues WHERE dataset_id = ? GROUP BY severity
                """,
                (dataset["dataset_id"],),
            )
        }
        return {
            "schema_version": SCHEMA_VERSION,
            "dataset": dict(dataset),
            "issue_counts": issue_counts,
        }


def compute_grades(
    distances_m: Sequence[float], elevations_m: Sequence[float | None]
) -> list[float | None]:
    if len(distances_m) != len(elevations_m):
        raise ValueError("distance and elevation sequences must have equal length")
    grades: list[float | None] = [None] * len(distances_m)
    for index in range(1, len(distances_m)):
        previous = elevations_m[index - 1]
        current = elevations_m[index]
        delta_distance = distances_m[index] - distances_m[index - 1]
        if previous is None or current is None or delta_distance <= 0:
            continue
        grades[index] = 100.0 * (current - previous) / delta_distance
    return grades


def stable_edge_id(source_feature_id: str | None, geometry_wkb: bytes) -> str:
    digest = hashlib.sha256()
    digest.update((source_feature_id or "unknown").encode("utf-8"))
    digest.update(b"\0")
    digest.update(geometry_wkb)
    return f"edge_{digest.hexdigest()[:24]}"


def _require_geospatial_stack() -> tuple[Any, Any, Any, Any]:
    try:
        import geopandas as gpd
        from pyproj import Transformer
        from shapely.geometry import LineString, MultiLineString
        from shapely.ops import transform
    except ImportError as exc:
        raise RuntimeError(
            "Building rail geometry requires geopandas, shapely, and pyproj"
        ) from exc
    return gpd, Transformer, (LineString, MultiLineString), transform


def iter_line_parts(geometry: Any, line_types: tuple[Any, Any]) -> Iterator[Any]:
    line_string, multi_line_string = line_types
    if isinstance(geometry, line_string):
        yield geometry
    elif isinstance(geometry, multi_line_string):
        yield from geometry.geoms


def sample_line_geometry(
    geometry_wgs84: Any,
    *,
    metric_crs: str,
    sample_interval_m: float,
    sampler: ElevationSampler,
) -> tuple[float, list[SampleRecord]]:
    _, transformer_type, line_types, transform_geometry = _require_geospatial_stack()
    line_string, _ = line_types
    to_metric = transformer_type.from_crs("EPSG:4326", metric_crs, always_xy=True)
    to_wgs84 = transformer_type.from_crs(metric_crs, "EPSG:4326", always_xy=True)
    geometry_metric = transform_geometry(to_metric.transform, geometry_wgs84)
    length_m = float(geometry_metric.length)

    sample_count = int(math.floor(length_m / sample_interval_m))
    distances = [index * sample_interval_m for index in range(sample_count + 1)]
    if not distances or not math.isclose(distances[-1], length_m, abs_tol=1e-6):
        distances.append(length_m)

    coordinates: list[tuple[float, float]] = []
    elevations: list[ElevationResult] = []
    for distance in distances:
        point_metric = geometry_metric.interpolate(min(distance, length_m))
        lon, lat = to_wgs84.transform(point_metric.x, point_metric.y)
        coordinates.append((float(lon), float(lat)))
        elevations.append(sampler.sample(float(lon), float(lat)))

    grades = compute_grades(distances, [result.elevation_m for result in elevations])
    samples = [
        SampleRecord(
            sample_index=index,
            s_m=distance,
            lon=coordinates[index][0],
            lat=coordinates[index][1],
            elevation_m=elevations[index].elevation_m,
            grade_pct=grades[index],
            elevation_source=elevations[index].source_name,
            quality_flag=elevations[index].quality_flag,
        )
        for index, distance in enumerate(distances)
    ]
    del line_string
    return length_m, samples


def normalize_optional(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if value != value:  # NaN without importing pandas.
            return None
    except TypeError:
        pass
    text = str(value).strip()
    return text or None


def parse_other_tags(value: Any) -> dict[str, str]:
    """Parse GDAL's OSM ``other_tags`` hstore-like representation."""

    text = normalize_optional(value)
    if text is None:
        return {}

    def unescape(item: str) -> str:
        return item.replace(r'\"', '"').replace(r"\\", "\\")

    return {unescape(key): unescape(tag_value) for key, tag_value in OTHER_TAG_PATTERN.findall(text)}


def normalized_tag(row: Any, key: str, parsed_other_tags: dict[str, str]) -> str | None:
    direct = normalize_optional(row.get(key))
    return direct if direct is not None else normalize_optional(parsed_other_tags.get(key))


def build_database_from_gpkg(
    input_path: Path,
    output_path: Path,
    config: BuildConfig,
    *,
    dem_paths: Sequence[Path] = (),
    overwrite: bool = False,
) -> dict[str, Any]:
    """Build one database atomically from a railway GeoPackage layer."""

    config.validate()
    if not input_path.exists():
        raise FileNotFoundError(input_path)
    if output_path.exists() and not overwrite:
        raise FileExistsError(f"output already exists: {output_path}")

    gpd, _, line_types, _ = _require_geospatial_stack()
    frame = gpd.read_file(input_path, layer=config.source_layer)
    source_crs = str(frame.crs) if frame.crs else None
    if frame.crs is None:
        raise ValueError("source layer has no CRS")
    frame = frame.to_crs("EPSG:4326")

    sampler: ElevationSampler
    sampler = RasterElevationSampler(dem_paths) if dem_paths else MissingElevationSampler()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_handle = tempfile.NamedTemporaryFile(
        prefix=f".{output_path.stem}.", suffix=".sqlite", dir=output_path.parent, delete=False
    )
    temp_path = Path(temp_handle.name)
    temp_handle.close()

    connection: sqlite3.Connection | None = None
    try:
        connection = connect_database(temp_path)
        database = RailDatabase(connection)
        database.begin_build(
            config,
            source_sha256=file_sha256(input_path),
            source_crs=source_crs,
        )

        for row_index, row in frame.iterrows():
            parsed_other_tags = parse_other_tags(row.get("other_tags"))
            status = normalized_tag(row, "railway", parsed_other_tags)
            if not config.include_inactive and status in EXCLUDED_RAIL_STATUSES:
                continue

            parts = list(iter_line_parts(row.geometry, line_types))
            if not parts:
                database.record_issue(
                    config.dataset_id,
                    "warning",
                    "unsupported_geometry",
                    f"Feature {row_index} is not a LineString or MultiLineString",
                )
                continue

            source_id = normalize_optional(row.get("osm_id")) or str(row_index)
            for part_index, geometry in enumerate(parts):
                length_m, samples = sample_line_geometry(
                    geometry,
                    metric_crs=config.metric_crs,
                    sample_interval_m=config.sample_interval_m,
                    sampler=sampler,
                )
                if length_m < config.minimum_edge_length_m:
                    continue

                geometry_wkb = bytes(geometry.wkb)
                part_source_id = f"{source_id}:{part_index}"
                edge_id = stable_edge_id(part_source_id, geometry_wkb)
                min_lon, min_lat, max_lon, max_lat = geometry.bounds
                attributes = {
                    key: normalized_tag(row, key, parsed_other_tags)
                    for key in EDGE_ATTRIBUTE_FIELDS
                    if key != "other_tags"
                }
                attributes["other_tags"] = parsed_other_tags
                edge = EdgeRecord(
                    edge_id=edge_id,
                    source_feature_id=part_source_id,
                    geometry_wkb=geometry_wkb,
                    length_m=length_m,
                    min_lon=float(min_lon),
                    min_lat=float(min_lat),
                    max_lon=float(max_lon),
                    max_lat=float(max_lat),
                    railway=status,
                    operator=normalized_tag(row, "operator", parsed_other_tags),
                    usage=normalized_tag(row, "usage", parsed_other_tags),
                    service=normalized_tag(row, "service", parsed_other_tags),
                    status=status,
                    attributes=attributes,
                )
                edge_pk = database.insert_edge(config.dataset_id, edge)
                database.insert_samples(edge_pk, samples)

        database.finish_build(
            config.dataset_id,
            notes=(
                "Elevation sampled from local DEM rasters."
                if dem_paths
                else "Horizontal samples complete; elevation is missing until DEM rasters are supplied."
            ),
        )
        summary = database.summary()
        connection.close()
        connection = None

        if output_path.exists():
            output_path.unlink()
        os.replace(temp_path, output_path)
        write_manifest(output_path, summary)
        return summary
    except Exception as exc:
        if connection is not None:
            try:
                RailDatabase(connection).fail_build(config.dataset_id, str(exc))
            except sqlite3.Error:
                pass
            connection.close()
        temp_path.unlink(missing_ok=True)
        raise
    finally:
        sampler.close()


def write_manifest(database_path: Path, summary: dict[str, Any]) -> Path:
    manifest_path = database_path.with_suffix(".manifest.json")
    temporary = manifest_path.with_suffix(".manifest.json.tmp")
    temporary.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, manifest_path)
    return manifest_path


def validate_database(path: Path) -> list[str]:
    errors: list[str] = []
    if not path.exists():
        return [f"database does not exist: {path}"]

    connection = connect_database(path)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append(f"SQLite integrity check failed: {integrity}")

        dataset = connection.execute(
            "SELECT * FROM dataset_versions ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if dataset is None:
            errors.append("dataset_versions is empty")
            return errors
        if dataset["status"] != "ready":
            errors.append(f"dataset status is {dataset['status']!r}, expected 'ready'")

        actual_edges = connection.execute("SELECT COUNT(*) FROM rail_edges").fetchone()[0]
        actual_samples = connection.execute(
            "SELECT COUNT(*) FROM elevation_samples"
        ).fetchone()[0]
        if actual_edges != dataset["edge_count"]:
            errors.append(
                f"edge count mismatch: manifest={dataset['edge_count']} actual={actual_edges}"
            )
        if actual_samples != dataset["sample_count"]:
            errors.append(
                f"sample count mismatch: manifest={dataset['sample_count']} actual={actual_samples}"
            )

        rtree_edges = connection.execute("SELECT COUNT(*) FROM rail_edge_rtree").fetchone()[0]
        if rtree_edges != actual_edges:
            errors.append(f"R-tree count mismatch: rtree={rtree_edges} edges={actual_edges}")

        orphan_samples = connection.execute(
            """
            SELECT COUNT(*) FROM elevation_samples s
            LEFT JOIN rail_edges e ON e.edge_pk = s.edge_pk
            WHERE e.edge_pk IS NULL
            """
        ).fetchone()[0]
        if orphan_samples:
            errors.append(f"found {orphan_samples} orphan elevation samples")

        invalid_distances = connection.execute(
            """
            SELECT COUNT(*) FROM elevation_samples s
            JOIN rail_edges e ON e.edge_pk = s.edge_pk
            WHERE s.s_m < 0 OR s.s_m > e.length_m + 0.01
            """
        ).fetchone()[0]
        if invalid_distances:
            errors.append(f"found {invalid_distances} samples outside edge length")
    except sqlite3.Error as exc:
        errors.append(f"database schema/query failed: {exc}")
    finally:
        connection.close()
    return errors


def convert_pbf_to_gpkg(
    input_pbf: Path,
    output_gpkg: Path,
    *,
    overwrite: bool = False,
) -> None:
    """Convert the filtered PBF produced by pbf_data.py into a line layer."""

    if not input_pbf.exists():
        raise FileNotFoundError(input_pbf)
    if shutil.which("ogr2ogr") is None:
        raise RuntimeError("ogr2ogr is required to convert PBF to GeoPackage")
    if output_gpkg.exists() and not overwrite:
        raise FileExistsError(f"output already exists: {output_gpkg}")

    output_gpkg.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ogr2ogr",
        "-f",
        "GPKG",
        str(output_gpkg),
        str(input_pbf),
        "lines",
        "-where",
        "railway='rail'",
    ]
    if overwrite:
        command.append("-overwrite")
    subprocess.run(command, check=True)


def discover_dem_files(directory: Path | None) -> list[Path]:
    if directory is None:
        return []
    if not directory.exists():
        raise FileNotFoundError(directory)
    return sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix.lower() in {".tif", ".tiff"}
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build and validate a versioned rail geometry/elevation SQLite database"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    convert = subparsers.add_parser(
        "prepare-gpkg", help="convert the filtered PBF from pbf_data.py to GeoPackage"
    )
    convert.add_argument("--input-pbf", type=Path, required=True)
    convert.add_argument("--output-gpkg", type=Path, required=True)
    convert.add_argument("--overwrite", action="store_true")

    build = subparsers.add_parser(
        "build", help="store authoritative LineStrings and matched elevation samples"
    )
    build.add_argument("--input-gpkg", type=Path, required=True)
    build.add_argument("--layer", default="lines")
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--dataset-id", required=True)
    build.add_argument("--dem-dir", type=Path)
    build.add_argument("--metric-crs", default=DEFAULT_METRIC_CRS)
    build.add_argument("--sample-interval-m", type=float, default=DEFAULT_SAMPLE_INTERVAL_M)
    build.add_argument("--minimum-edge-length-m", type=float, default=10.0)
    build.add_argument("--include-inactive", action="store_true")
    build.add_argument("--overwrite", action="store_true")

    validate = subparsers.add_parser("validate", help="validate database integrity")
    validate.add_argument("--database", type=Path, required=True)

    inspect = subparsers.add_parser("inspect", help="print dataset metadata")
    inspect.add_argument("--database", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "prepare-gpkg":
        convert_pbf_to_gpkg(args.input_pbf, args.output_gpkg, overwrite=args.overwrite)
        print(args.output_gpkg)
        return 0

    if args.command == "build":
        config = BuildConfig(
            dataset_id=args.dataset_id,
            source_path=str(args.input_gpkg),
            source_layer=args.layer,
            metric_crs=args.metric_crs,
            sample_interval_m=args.sample_interval_m,
            minimum_edge_length_m=args.minimum_edge_length_m,
            include_inactive=args.include_inactive,
        )
        summary = build_database_from_gpkg(
            args.input_gpkg,
            args.output,
            config,
            dem_paths=discover_dem_files(args.dem_dir),
            overwrite=args.overwrite,
        )
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0

    if args.command == "validate":
        errors = validate_database(args.database)
        if errors:
            for error in errors:
                print(f"ERROR: {error}")
            return 1
        print(f"OK: {args.database}")
        return 0

    if args.command == "inspect":
        if not args.database.exists():
            print(f"ERROR: database does not exist: {args.database}")
            return 1
        connection = connect_database(args.database)
        try:
            print(json.dumps(RailDatabase(connection).summary(), indent=2, sort_keys=True))
        finally:
            connection.close()
        return 0

    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
