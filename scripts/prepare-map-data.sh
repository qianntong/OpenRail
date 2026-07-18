#!/usr/bin/env bash
set -euo pipefail

mkdir -p public/data

ogr2ogr \
  -f GeoJSON public/data/us-states.geojson \
  data/ne_50m_admin_1_states_provinces/ne_50m_admin_1_states_provinces.shp \
  -where "adm0_a3='USA' AND postal='TX'" \
  -select name,postal,abbrev,region \
  -simplify 0.01 \
  -lco RFC7946=YES \
  -lco COORDINATE_PRECISION=5

ogr2ogr \
  -f GeoJSON public/data/us-counties.geojson \
  /vsizip/data/cb_2022_us_county_5m.zip/cb_2022_us_county_5m.shp \
  -t_srs EPSG:4326 \
  -where "STUSPS='TX'" \
  -select GEOID,NAME,NAMELSAD,STUSPS,STATE_NAME \
  -simplify 0.003 \
  -lco RFC7946=YES \
  -lco COORDINATE_PRECISION=5

ogr2ogr \
  -f GeoJSON public/data/us-south-railways.geojson \
  data/us-south-railway-raw.gpkg lines \
  -spat -107 25 -93 37 \
  -dialect SQLite \
  -sql "SELECT geom, osm_id, name, railway, z_order, CASE
    WHEN other_tags LIKE '%BNSF%' OR name LIKE '%BNSF%' THEN 'BNSF'
    WHEN other_tags LIKE '%Union Pacific%' OR other_tags LIKE '%\"operator\"=>\"UP\"%' OR name LIKE '%Union Pacific%' THEN 'Union Pacific'
    WHEN other_tags LIKE '%Kansas City Southern%' OR other_tags LIKE '%CPKC%' OR other_tags LIKE '%KCS%' THEN 'CPKC / KCS'
    WHEN other_tags LIKE '%Amtrak%' THEN 'Amtrak'
    WHEN other_tags LIKE '%Dallas Area Rapid Transit%' OR other_tags LIKE '%DART%' THEN 'DART'
    WHEN other_tags LIKE '%Trinity Railway Express%' OR other_tags LIKE '%TEXRail%' OR other_tags LIKE '%TexRail%' THEN 'North Texas Passenger'
    WHEN other_tags LIKE '%Fort Worth & Western%' OR other_tags LIKE '%Fort Worth and Western%' THEN 'Fort Worth & Western'
    ELSE 'Other / Unknown'
  END AS ownership
  FROM lines
  WHERE railway IN ('rail','light_rail','subway','tram','narrow_gauge','disused','abandoned','preserved','construction')
    AND ST_MinX(geom) <= -93
    AND ST_MaxX(geom) >= -107
    AND ST_MinY(geom) <= 37
    AND ST_MaxY(geom) >= 25" \
  -simplify 0.00035 \
  -lco RFC7946=YES \
  -lco COORDINATE_PRECISION=5
