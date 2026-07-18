import sqlite3
import tempfile
import unittest
from pathlib import Path

from data.rail_database_builder import (
    BuildConfig,
    EdgeRecord,
    RailDatabase,
    SampleRecord,
    compute_grades,
    connect_database,
    parse_other_tags,
    stable_edge_id,
    validate_database,
)


class RailDatabaseBuilderTests(unittest.TestCase):
    def test_compute_grades_preserves_missing_elevation(self) -> None:
        grades = compute_grades(
            [0.0, 50.0, 100.0, 150.0],
            [100.0, 101.0, None, 102.0],
        )
        self.assertEqual(grades, [None, 2.0, None, None])

    def test_stable_edge_id_is_deterministic(self) -> None:
        self.assertEqual(
            stable_edge_id("123:0", b"geometry"),
            stable_edge_id("123:0", b"geometry"),
        )

    def test_parse_gdal_other_tags(self) -> None:
        parsed = parse_other_tags(
            '"operator"=>"BNSF Railway","usage"=>"main","service"=>"spur"'
        )
        self.assertEqual(
            parsed,
            {"operator": "BNSF Railway", "usage": "main", "service": "spur"},
        )
        self.assertNotEqual(
            stable_edge_id("123:0", b"geometry"),
            stable_edge_id("124:0", b"geometry"),
        )

    def test_schema_round_trip_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rail.sqlite"
            connection = connect_database(path)
            database = RailDatabase(connection)
            config = BuildConfig(dataset_id="test_v1", source_path="source.gpkg")
            database.begin_build(config, source_sha256="abc", source_crs="EPSG:4326")

            edge_pk = database.insert_edge(
                "test_v1",
                EdgeRecord(
                    edge_id="edge_1",
                    source_feature_id="1:0",
                    geometry_wkb=b"test-wkb",
                    length_m=100.0,
                    min_lon=-101.0,
                    min_lat=32.0,
                    max_lon=-100.0,
                    max_lat=33.0,
                    railway="rail",
                ),
            )
            database.insert_samples(
                edge_pk,
                [
                    SampleRecord(0, 0.0, -101.0, 32.0, 100.0, None, "dem.tif", "ok"),
                    SampleRecord(1, 100.0, -100.0, 33.0, 102.0, 2.0, "dem.tif", "ok"),
                ],
            )
            database.finish_build("test_v1")
            summary = database.summary()
            connection.close()

            self.assertEqual(summary["dataset"]["edge_count"], 1)
            self.assertEqual(summary["dataset"]["sample_count"], 2)
            self.assertEqual(summary["dataset"]["elevation_coverage_pct"], 100.0)
            self.assertEqual(validate_database(path), [])

            raw = sqlite3.connect(path)
            self.assertEqual(raw.execute("SELECT COUNT(*) FROM rail_edge_rtree").fetchone()[0], 1)
            raw.close()


if __name__ == "__main__":
    unittest.main()
