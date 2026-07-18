"""
Author: Q Tong

network_builder.py
│
├── INPUT
│   ├── us-260531.osm.pbf       ← tags + raw geometry
│   └── us-260531-rail.gpkg     ← clean LineStrings
│   └── od_pairs.csv            ← extract is_run==1
│
└── OUTPUT → network/corridor_name+_gis/
    ├── sidings            ← filtered siding segments
    ├── locations.csv      ← O-D pairs for ALTRIOS
    ├── Network.yaml       ← corridor config for ALTRIOS
    ├── railway_horiz_graph.png   ← 2D map view
    └── railway_vert_graph.png    ← elevation/grade/speed profile
"""

import os
import re as _re
import time
import sqlite3
import warnings
import yaml
import requests
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd
import geopandas as gpd
import networkx as nx
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
from matplotlib.patches import Patch
from shapely.geometry import Point, LineString as _LS
from shapely.ops import snap as shapely_snap
from pyproj import Transformer

warnings.filterwarnings("ignore")



# ---------------------------------------------------------------------------
# Paths — all GIS inputs live under gis_input/, raw map data under gis_input/data/
# sub-region osm: https://download.geofabrik.de/north-america.html
#   osmium tags-filter <region>.osm.pbf w/railway -o <region>-railway.osm.pbf
#   ogr2ogr -f GPKG <region>-railway.gpkg <region>-railway.osm.pbf lines
# ---------------------------------------------------------------------------
GIS_DIR      = Path(__file__).resolve().parent
DATA_DIR     = GIS_DIR / "gis_input" / "data"
OD_PAIRS_CSV = GIS_DIR / "gis_input" / "od_pairs.csv" # INFORMES od_pairs_test.csv
NE_SHP       = str(DATA_DIR / "ne_50m_admin_1_states_provinces" / "ne_50m_admin_1_states_provinces.shp")

OUTPUT_DIR = str(GIS_DIR / "corridors")

REGION_FILES = {
    "south":   ("us-south-260412.osm.pbf",  "us-south-railway-raw.gpkg"),
    "midwest": ("us-midwest-260506.osm.pbf", "us-midwest-railway.gpkg"),
    "na": ("us-260531.osm.pbf", "us-260531-rail.gpkg")
}


SNAP_TOLERANCE        = 1.0    # metres — endpoint snapping
MIN_SEGMENT_LENGTH    = 10.0   # metres — drop noise
GAP_REPAIR_THRESHOLD  = 150.0  # metres — synthetic connector limit (bridges OSM digitization gaps)
SIDING_BUFFER         = 50.0   # metres — max distance from siding to mainline
METRIC_CRS            = "ESRI:102009"  # N. America LCC — eliminates ~15.5% Web Mercator distortion at 30°N
GEO_CRS               = "EPSG:4326"

RAILWAY_OPERATOR      = "BNSF" # target operator — overridden per-corridor from od_pairs.csv 'ownership'
NON_OPERATOR_PENALTY  = 5.0    # weight multiplier for non-target-operator edges

# Declared limits — written to Network.yaml (ALTRIOS validates against these)
_MAX_GRADE      = 0.06     # fractional
_MAX_CURV_RAD_M = 0.055    # rad/m
_MAX_HEADING    = 0.13     # rad

# Internal clip limits — tighter than declared, leaves headroom for rounding
_MAX_GRADE_BASELINE      = 0.20    # loose clip for baseline — removes EPQS outliers without smoothing
_MAX_GRADE_INTERNAL      = 0.058   # actual np.clip limit for median/median_sg
_MAX_CURV_RAD_M_INTERNAL = 0.05    # actual np.clip limit for curvature
_MAX_HEADING_INTERNAL    = 0.12    # actual threshold used in smooth_and_constrain
_ELEV_WIN       = 41       # 41 × 50 m = 2 050 m elevation rolling mean
_GRADE_WIN      = 11       # secondary grade smoothing window
_CURV_WIN       = 11       # curvature smoothing window
_DEG_TO_RAD_M   = 3.28084 / 5729.578   # deg-of-curve → rad/m

# Filter-mode parameters
_MEDIAN_WIN  = 21     # median filter window in samples (must be odd)
_SG_WIN      = 100    # Savitzky-Golay window length (samples)
_SG_ORDER    = 3      # Savitzky-Golay polynomial order
_SG_SEG_M    = 2.0    # re-sampling interval fed to SG (metres)


# ---------------------------------------------------------------------------
# Corridor config — od_pairs.csv is the entry point and config layer.
# ---------------------------------------------------------------------------
def load_corridors(csv_path=OD_PAIRS_CSV):
    """Build the corridor config dict consumed by the pipeline from od_pairs.csv.

    Only rows with is_run == 1 are included.  Corridor key is
    ``{corridor_begin}+{corridor_end}`` (e.g. ``Bexar County_1+San Patricio County_1``).
    The ``+`` separates origin from destination so that county names which
    themselves contain ``_`` (the GEOID node suffix) remain unambiguous and the
    two Location IDs can be recovered cleanly in locations.csv.  Each
    value is a dict with the keys the pipeline already expects:

        start, end       : (lon, lat) parsed from loc_begin / loc_end
        waypoints        : [] (reserved)
        path_choice      : None (preview) or 1-based int
        buffer_deg       : bbox clip buffer in degrees
        region, operator : routing inputs
        pbf, gpkg        : resolved raw-data paths for the region
    """
    import ast
    df = pd.read_csv(csv_path)
    corridors = {}
    for _, r in df.iterrows():
        if int(r.get("is_run", 0)) != 1:
            continue
        name   = f"{r['corridor_begin']}+{r['corridor_end']}"
        region = str(r["region"]).strip().lower().replace("us-", "")
        if region not in REGION_FILES:
            raise ValueError(f"{name}: unknown region {r['region']!r} "
                             f"(expected one of {list(REGION_FILES)})")
        pbf_name, gpkg_name = REGION_FILES[region]
        start = ast.literal_eval(str(r["loc_begin"]))
        end   = ast.literal_eval(str(r["loc_end"]))
        pc    = r.get("path_choice")
        corridors[name] = {
            "start":       (float(start[0]), float(start[1])),
            "end":         (float(end[0]),   float(end[1])),
            "waypoints":   [],
            "path_choice": None if pd.isna(pc) else int(pc),
            "buffer_deg":  float(r.get("buffer_deg", 0.5)),
            "region":      region,
            "operator":    str(r.get("ownership", "BNSF")).strip(),
            "pbf":         str(DATA_DIR / pbf_name),
            "gpkg":        str(DATA_DIR / gpkg_name),
        }
    return corridors


CORRIDOR_ENDPOINTS = load_corridors()


# ---------------------------------------------------------------------------
# Step 1: Ingest & Merge
# ---------------------------------------------------------------------------
def ingest(gpkg_path: str, pbf_path: str) -> gpd.GeoDataFrame:
    """Load GPKG as primary; optionally enrich from PBF via pyrosm."""
    print("[1] Ingest ...")
    gdf = gpd.read_file(gpkg_path)
    print(f"    GPKG rows: {len(gdf)} | CRS: {gdf.crs}")

    # Attempt PBF enrichment (requires pyrosm)
    try:
        import pyrosm
        osm = pyrosm.OSM(pbf_path)
        pbf_ways = osm.get_network("railway")
        if pbf_ways is not None and "id" in pbf_ways.columns:
            # Select only extra tag columns not already in gdf
            pbf_cols = ["id", "usage", "service", "name", "maxspeed"]
            pbf_cols = [c for c in pbf_cols if c in pbf_ways.columns]
            pbf_sub = pbf_ways[pbf_cols].rename(columns={"id": "osm_id"})
            if "osm_id" in gdf.columns:
                gdf = gdf.merge(pbf_sub, on="osm_id", how="left",
                                suffixes=("", "_pbf"))
                # Fill gaps from PBF
                for col in ["usage", "service", "name", "maxspeed"]:
                    if f"{col}_pbf" in gdf.columns:
                        gdf[col] = gdf[col].fillna(gdf[f"{col}_pbf"])
                        gdf.drop(columns=[f"{col}_pbf"], inplace=True)
            print(f"    PBF enrichment applied.")
        else:
            print("    PBF: no railway network extracted — skipping enrichment.")
    except ImportError:
        print("    pyrosm not installed — skipping PBF enrichment.")
    except Exception as e:
        print(f"    PBF enrichment failed ({e}) — continuing with GPKG only.")

    # Parse operator from other_tags if no standalone column
    if "operator" not in gdf.columns and "other_tags" in gdf.columns:
        import re as _re
        def _parse_operator(tags):
            if pd.isna(tags):
                return None
            m = _re.search(r'"operator"=>"([^"]*)"', str(tags))
            return m.group(1) if m else None
        gdf["operator"] = gdf["other_tags"].apply(_parse_operator)

    # Classify each segment into one of 5 railroad labels + "other"
    def _rr_label(name, op):
        n = str(name).upper() if pd.notna(name) else ""
        o = str(op).upper()   if pd.notna(op)   else ""
        if "BNSF" in n or "BNSF" in o or "BURLINGTON NORTHERN" in o:
            return "BNSF"
        if "UNION PACIFIC" in n or "UNION PACIFIC" in o or " UP " in n:
            return "UP"
        if "CSX" in n or "CSX" in o:
            return "CSX"
        if "NORFOLK SOUTHERN" in o or " NS " in n or "NORFOLK SOUTHERN" in n:
            return "NS"
        if "KANSAS CITY" in n or "KANSAS CITY" in o or " KCS" in n or " KCS" in o:
            return "KCS"
        return "other"

    name_col = gdf["name"]     if "name"     in gdf.columns else pd.Series(dtype=str, index=gdf.index)
    op_col   = gdf["operator"] if "operator" in gdf.columns else pd.Series(dtype=str, index=gdf.index)
    gdf["rr_label"] = [_rr_label(n, o) for n, o in zip(name_col, op_col)]

    # Mark target-operator segments (used later for routing preference)
    gdf["is_target_op"] = gdf["rr_label"] == RAILWAY_OPERATOR.upper()
    n_op = int(gdf["is_target_op"].sum())
    print(f"    {RAILWAY_OPERATOR} segments identified: {n_op} / {len(gdf)} "
          f"({100 * n_op / max(len(gdf), 1):.1f}%)")
    print(f"    rr_label distribution:\n"
          + gdf["rr_label"].value_counts().to_string())

    return gdf


# ---------------------------------------------------------------------------
# Step 2: Filter
# ---------------------------------------------------------------------------
def filter_railway(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Keep only relevant rail LineStrings."""
    print("[2] Filter ...")

    # Must have railway == "rail"
    if "railway" in gdf.columns:
        gdf = gdf[gdf["railway"] == "rail"].copy()
    else:
        print("    WARNING: no 'railway' column found — using all rows.")
        gdf = gdf.copy()

    # Keep only LineString geometries
    gdf = gdf[gdf.geometry.geom_type == "LineString"].copy()

    # Project to metric CRS for length calculation
    gdf_m = gdf.to_crs(METRIC_CRS)
    gdf["length_m"] = gdf_m.geometry.length
    gdf = gdf[gdf["length_m"] >= MIN_SEGMENT_LENGTH].copy()

    # Exclude non-operational statuses
    exclude_railway = {"abandoned", "disused", "razed", "proposed",
                       "construction", "platform", "station", "halt"}
    if "railway" in gdf.columns:
        gdf = gdf[~gdf["railway"].isin(exclude_railway)].copy()

    gdf = gdf.reset_index(drop=True)
    gdf["segment_id"] = gdf.index
    print(f"    Kept {len(gdf)} segments after filter.")
    return gdf


# ---------------------------------------------------------------------------
# Step 3: Classify
# ---------------------------------------------------------------------------
_MAINLINE_USAGE = {"main", "branch"}
_SIDING_USAGE   = {"industrial", "military", "tourism"}
_SIDING_SERVICE = {"siding", "yard", "spur"}


def classify(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Assign segment_type based on OSM tags (usage / service)."""
    print("[3] Classify ...")

    usage   = gdf["usage"]   if "usage"   in gdf.columns else pd.Series(dtype=str, index=gdf.index)
    service = gdf["service"] if "service" in gdf.columns else pd.Series(dtype=str, index=gdf.index)

    def _classify_row(u, s):
        if pd.notna(s) and str(s).strip().lower() in _SIDING_SERVICE:
            return "siding"
        if pd.notna(u):
            u = str(u).strip().lower()
            if u in _MAINLINE_USAGE:
                return "mainline_candidate"
            if u in _SIDING_USAGE:
                return "siding"
        return "unclassified"

    gdf = gdf.copy()
    gdf["segment_type"] = [_classify_row(u, s) for u, s in zip(usage, service)]

    counts = gdf["segment_type"].value_counts()
    print(f"    Classification:\n{counts.to_string()}")
    return gdf


# ---------------------------------------------------------------------------
# Step 4: Clean & Snap
# ---------------------------------------------------------------------------
def _round_coord(coord, precision=1):
    """Round coordinate to metre precision (after projection)."""
    return (round(coord[0], precision), round(coord[1], precision))


def clean_and_snap(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Remove duplicates, snap near-coincident endpoints (STRtree, O(n log n))."""
    from shapely.geometry import LineString as SLS
    from shapely.strtree import STRtree

    print("[4] Clean & Snap ...")
    print(f"    Input: {len(gdf)} segments")

    # 4a — Drop exact geometry duplicates
    before = len(gdf)
    gdf = gdf.drop_duplicates(subset=["geometry"]).copy()
    dropped = before - len(gdf)
    print(f"    4a: dropped {dropped} exact duplicate geometries → {len(gdf)} remain")

    # 4b — Project to metric CRS
    print(f"    4b: projecting to {METRIC_CRS} ...")
    gdf_m = gdf.to_crs(METRIC_CRS).copy()
    geoms_m = list(gdf_m.geometry)
    idx_list = list(gdf_m.index)
    print(f"    4b: projection done")

    # 4c — Collect all endpoints: list of (df_index, role, Point)
    print(f"    4c: building endpoint list ...")
    endpoints = []
    for pos, (df_idx, geom) in enumerate(zip(idx_list, geoms_m)):
        coords = list(geom.coords)
        endpoints.append((df_idx, pos, "start", Point(coords[0])))
        endpoints.append((df_idx, pos, "end",   Point(coords[-1])))
    ep_points = [e[3] for e in endpoints]
    print(f"    4c: {len(ep_points)} endpoints collected")

    # 4d — STRtree-based snap (O(n log n))
    print(f"    4d: building STRtree and snapping within {SNAP_TOLERANCE} m ...")
    tree = STRtree(ep_points)
    snapped = 0
    geoms_out = list(geoms_m)  # mutable copy by position

    for i, (df_idx_i, pos_i, role_i, pt_i) in enumerate(endpoints):
        nearby = tree.query(pt_i.buffer(SNAP_TOLERANCE))
        for j in nearby:
            if j <= i:
                continue
            df_idx_j, pos_j, role_j, pt_j = endpoints[j]
            dist = pt_i.distance(pt_j)
            if 0 < dist <= SNAP_TOLERANCE:
                coords_j = list(geoms_out[pos_j].coords)
                target = (pt_i.x, pt_i.y)
                if role_j == "start":
                    coords_j[0] = target
                else:
                    coords_j[-1] = target
                geoms_out[pos_j] = SLS(coords_j)
                snapped += 1

        if i % 500 == 0 and i > 0:
            print(f"    4d: processed {i}/{len(endpoints)} endpoints, "
                  f"{snapped} snaps so far ...")

    print(f"    4d: snapping done — {snapped} endpoint pair(s) snapped")

    # 4e — Write back and reproject
    print(f"    4e: reprojecting back to {GEO_CRS} ...")
    gdf_m = gdf_m.copy()
    gdf_m["geometry"] = geoms_out
    gdf["geometry"] = gdf_m.to_crs(GEO_CRS)["geometry"].values
    print(f"    4e: done → {len(gdf)} segments")

    return gdf.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Step 5: Build Graph (NetworkX)
# ---------------------------------------------------------------------------
def build_graph(gdf: gpd.GeoDataFrame):
    """Construct NetworkX multigraph; return graph + node-info dicts."""
    print("[5] Build Graph ...")

    gdf_m = gdf.to_crs(METRIC_CRS)
    G = nx.MultiGraph()

    from_nodes = []
    to_nodes   = []

    for idx, row in gdf_m.iterrows():
        coords = list(row.geometry.coords)
        n_start = _round_coord(coords[0])
        n_end   = _round_coord(coords[-1])
        from_nodes.append(n_start)
        to_nodes.append(n_end)

        G.add_edge(n_start, n_end,
                   segment_id=row["segment_id"],
                   geometry=row["geometry"],
                   length_m=row["length_m"],
                   segment_type=row["segment_type"],
                   name=row.get("name", None),
                   usage=row.get("usage", None),
                   service=row.get("service", None),
                   maxspeed=row.get("maxspeed", None),
                   synthetic=False)

    gdf["from_node"] = from_nodes
    gdf["to_node"]   = to_nodes
    gdf["node_degree_from"] = [G.degree(n) for n in from_nodes]
    gdf["node_degree_to"]   = [G.degree(n) for n in to_nodes]

    print(f"    Graph: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges.")
    return G, gdf


# ---------------------------------------------------------------------------
# Step 6: Validate & Repair
# ---------------------------------------------------------------------------
def validate_and_repair(G: nx.MultiGraph, gdf: gpd.GeoDataFrame):
    """Label connected components; add synthetic gap-fillers where needed."""
    print("[6] Validate & Repair ...")

    # Connected components
    components = list(nx.connected_components(G))
    print(f"    Connected components: {len(components)}")

    node_to_comp = {}
    for comp_id, comp in enumerate(components):
        for node in comp:
            node_to_comp[node] = comp_id

    gdf = gdf.copy()
    gdf["component_id"] = [
        node_to_comp.get(fn, -1) for fn in gdf["from_node"]
    ]
    gdf["synthetic"] = False

    # --- Topology-assisted reclassification of 'unclassified' segments ---
    # Dead-end stubs (both endpoints degree ≤ 2, length < 500 m) → siding
    mask_unclass = gdf["segment_type"] == "unclassified"
    mask_short   = gdf["length_m"] < 500.0
    mask_deadend = (gdf["node_degree_from"] <= 2) & (gdf["node_degree_to"] <= 2)
    # Segments that touch a junction (degree ≥ 3) on at least one side
    mask_junction = (gdf["node_degree_from"] >= 3) | (gdf["node_degree_to"] >= 3)

    # Short unclassified dead-ends → siding
    siding_mask = mask_unclass & mask_short & mask_deadend & ~mask_junction
    gdf.loc[siding_mask, "segment_type"] = "siding"

    # Long unclassified through-segments → mainline_candidate
    main_mask = mask_unclass & ~siding_mask
    gdf.loc[main_mask, "segment_type"] = "mainline_candidate"

    reclassified = siding_mask.sum() + main_mask.sum()
    print(f"    Reclassified {reclassified} 'unclassified' segments via topology.")

    # Gap repair: find small inter-component gaps and add synthetic edges
    if len(components) > 1:
        synthetic_rows = _repair_gaps(G, gdf, node_to_comp)
        if synthetic_rows:
            syn_gdf = gpd.GeoDataFrame(synthetic_rows, crs=GEO_CRS)
            gdf = pd.concat([gdf, syn_gdf], ignore_index=True)
            print(f"    Added {len(synthetic_rows)} synthetic connector(s).")

    counts = gdf["segment_type"].value_counts()
    print(f"    Final classification:\n{counts.to_string()}")
    return gdf


def _repair_gaps(G, gdf, node_to_comp):
    """Find small gaps between components and create synthetic connectors.

    Uses STRtree for O(n log n) lookup instead of O(n²) brute force.
    Strategy:
      - Same-operator pairs: bridge gaps up to GAP_REPAIR_THRESHOLD (150 m).
      - Cross-operator pairs: only bridge gaps ≤ 20 m (genuine digitization error).
    """
    from shapely.geometry import LineString as SLS
    from shapely.strtree import STRtree as _STR

    gdf_m = gdf.to_crs(METRIC_CRS)

    # Collect endpoints with their component id and rr_label
    ep_nodes  = []
    ep_cids   = []
    ep_pts    = []
    ep_labels = []

    for _, row in gdf_m.iterrows():
        c   = list(row.geometry.coords)
        cid = node_to_comp.get(row.get("from_node"), -1)
        lbl = str(row.get("rr_label", "other"))
        ep_nodes.append(row.get("from_node")); ep_cids.append(cid)
        ep_pts.append(Point(c[0]));            ep_labels.append(lbl)
        ep_nodes.append(row.get("to_node"));   ep_cids.append(cid)
        ep_pts.append(Point(c[-1]));           ep_labels.append(lbl)

    tree = _STR(ep_pts)

    synthetic     = []
    visited_pairs = set()

    for i, (ni, ci, pi, li) in enumerate(
            zip(ep_nodes, ep_cids, ep_pts, ep_labels)):

        for j in tree.query(pi.buffer(GAP_REPAIR_THRESHOLD)):
            if j <= i:
                continue
            nj, cj, pj, lj = (ep_nodes[j], ep_cids[j],
                                ep_pts[j],   ep_labels[j])
            if ci == cj:
                continue
            pair = frozenset([ci, cj])
            if pair in visited_pairs:
                continue
            dist = pi.distance(pj)
            if dist <= 0 or dist > GAP_REPAIR_THRESHOLD:
                continue
            # Only bridge cross-operator gaps if they are tiny (true digitization errors)
            if li != lj and dist > 20.0:
                continue
            visited_pairs.add(pair)

            geom_m   = SLS([pi.coords[0], pj.coords[0]])
            tmp      = gpd.GeoDataFrame({"geometry": [geom_m]}, crs=METRIC_CRS)
            geom_geo = tmp.to_crs(GEO_CRS).geometry.iloc[0]

            # Inherit rr_label from the target-operator side if one is BNSF
            syn_lbl = (li if li == RAILWAY_OPERATOR
                       else (lj if lj == RAILWAY_OPERATOR else li))

            synthetic.append({
                "segment_id":       -1,
                "geometry":         geom_geo,
                "segment_type":     "mainline_candidate",
                "rr_label":         syn_lbl,
                "is_target_op":     (syn_lbl == RAILWAY_OPERATOR),
                "name":             None,
                "usage":            None,
                "service":          None,
                "maxspeed":         None,
                "length_m":         float(dist),
                "from_node":        ni,
                "to_node":          nj,
                "node_degree_from": G.degree(ni),
                "node_degree_to":   G.degree(nj),
                "component_id":     min(ci, cj),
                "synthetic":        True,
            })

    return synthetic


# ---------------------------------------------------------------------------
# Step 7: OD mainline extraction
# ---------------------------------------------------------------------------
import math as _math

_K_CANDIDATES  = 5     # max candidate paths to generate and display
_PATH_COLORS   = ["steelblue", "crimson", "forestgreen", "darkorange", "purple"]


def _visualize_candidates(gdf, candidate_infos, out_path,
                          corridor_name, o_lonlat, d_lonlat, wpt_lonlats=None):
    """Save a multi-color preview map of all candidate paths."""
    fig, ax = plt.subplots(figsize=(16, 10))
    ax.set_facecolor("#f8f8f8")

    try:
        states = gpd.read_file(NE_SHP)
        texas  = states[states["name"] == "Texas"].to_crs(gdf.crs)
        if not texas.empty:
            texas.boundary.plot(ax=ax, color="#cccccc", linewidth=0.8, zorder=0)
    except Exception:
        pass

    # Draw each candidate in a different colour
    for i, ci in enumerate(candidate_infos):
        color     = _PATH_COLORS[i % len(_PATH_COLORS)]
        path_segs = gdf[gdf["segment_id"].isin(ci["seg_ids"])]
        if not path_segs.empty:
            label = (f"[{i+1}] {ci['length_km']:.0f} km  "
                     f"{RAILWAY_OPERATOR} {ci['bnsf_pct']:.0f}%  "
                     f"{ci['names_str']}")
            path_segs.plot(ax=ax, color=color, linewidth=2.2,
                           zorder=i + 1, label=label)

    # O / D / waypoint markers
    ax.plot(*o_lonlat, marker="*", markersize=16, color="green", zorder=20)
    ax.plot(*d_lonlat, marker="*", markersize=16, color="red",   zorder=20)
    ax.annotate("O", o_lonlat, fontsize=10, fontweight="bold", color="green",
                xytext=(5, 5), textcoords="offset points")
    ax.annotate("D", d_lonlat, fontsize=10, fontweight="bold", color="red",
                xytext=(5, 5), textcoords="offset points")
    for wi, wlonlat in enumerate(wpt_lonlats or []):
        ax.plot(*wlonlat, marker="^", markersize=12, color="gold", zorder=20)
        ax.annotate(f"W{wi+1}", wlonlat, fontsize=9,
                    xytext=(5, 5), textcoords="offset points")

    # Extend bounds to include O / D
    bounds = list(gdf.total_bounds)
    for lon, lat in [o_lonlat, d_lonlat] + (wpt_lonlats or []):
        bounds[0] = min(bounds[0], lon)
        bounds[1] = min(bounds[1], lat)
        bounds[2] = max(bounds[2], lon)
        bounds[3] = max(bounds[3], lat)
    pad = 0.05
    ax.set_xlim(bounds[0] - pad, bounds[2] + pad)
    ax.set_ylim(bounds[1] - pad, bounds[3] + pad)

    ax.legend(loc="upper left", fontsize=8, framealpha=0.9)
    ax.set_title(
        f"Candidate paths — {corridor_name}\n"
        f"Set  'path_choice': N  in CORRIDOR_ENDPOINTS and re-run",
        fontsize=11)
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close()
    print(f"    Preview saved → {out_path}")


def _snap_to_largest(lonlat, G, tf):
    """Project (lon, lat) and snap to nearest node in the largest component of G."""
    largest = max(nx.connected_components(G),
                  key=lambda c: sum(d.get("length_m", 0)
                                    for _, _, d in G.edges(c, data=True)))
    nodes = list(largest)
    px, py = tf.transform(*lonlat)
    node = min(nodes, key=lambda n: _math.hypot(n[0] - px, n[1] - py))
    gap  = _math.hypot(node[0] - px, node[1] - py)
    return node, gap


def extract_od_mainline(gdf: gpd.GeoDataFrame,
                        corridor_name: str,
                        preview_out_path: str = None) -> gpd.GeoDataFrame:
    """
    Extract O→D corridor mainline + attached sidings.

    Workflow
    --------
    1. Build weighted graph (siding ×10, non-target-op ×NON_OPERATOR_PENALTY).
    2. Snap O / waypoints / D to the largest component.
    3. Generate up to _K_CANDIDATES paths via Yen's k-shortest-paths.
    4. If path_choice is None → save preview image, print summary, return unchanged.
    5. If path_choice is set  → use that candidate path.
    6. Order segments O→D, correct geometry direction, verify continuity.
    7. Siding filter: off-path components within SIDING_BUFFER of mainline.
    """
    from pyproj import Transformer
    from shapely.geometry import LineString as _LS
    from networkx.algorithms.simple_paths import shortest_simple_paths

    if corridor_name not in CORRIDOR_ENDPOINTS:
        raise ValueError(f"Unknown corridor '{corridor_name}'.")

    info         = CORRIDOR_ENDPOINTS[corridor_name]
    start_lonlat = info["start"]
    end_lonlat   = info["end"]
    wpt_lonlats  = info.get("waypoints", [])
    path_choice  = info.get("path_choice", None)   # None = preview; 1-based int = use that path

    print(f"[7] OD mainline extraction: {corridor_name}")
    print(f"    O {start_lonlat}  →  D {end_lonlat}"
          + (f"  via {len(wpt_lonlats)} waypoint(s)" if wpt_lonlats else "")
          + (f"  [path_choice={path_choice}]" if path_choice else "  [preview mode]"))

    # ── Build MultiGraph ────────────────────────────────────────────────────
    gdf_m = gdf.to_crs(METRIC_CRS)
    G = nx.MultiGraph()
    for _, row in gdf_m.iterrows():
        coords  = list(row.geometry.coords)
        n_start = _round_coord(coords[0])
        n_end   = _round_coord(coords[-1])
        G.add_edge(n_start, n_end,
                   segment_id=row["segment_id"],
                   length_m=float(row["length_m"]),
                   segment_type=row["segment_type"],
                   is_target_op=bool(row.get("is_target_op", True)))

    n_comps   = nx.number_connected_components(G)
    comp_lens = sorted(
        [sum(d.get("length_m", 0) for _, _, d in G.edges(c, data=True)) / 2
         for c in nx.connected_components(G)],
        reverse=True)
    print(f"    Graph: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges, "
          f"{n_comps} components "
          f"(top-3 km: {', '.join(f'{v/1000:.1f}' for v in comp_lens[:3])})")

    # ── Weighted simple graph (siding + operator penalties) ─────────────────
    G_w = nx.Graph()
    for u, v, d in G.edges(data=True):
        w = d.get("length_m", 1.0)
        if d.get("segment_type") == "siding":
            w *= 10.0
        if not d.get("is_target_op", True):
            w *= NON_OPERATOR_PENALTY
        existing = G_w.get_edge_data(u, v)
        if existing is None or w < existing["weight"]:
            G_w.add_edge(u, v, weight=w,
                         segment_id=d["segment_id"],
                         length_m=d.get("length_m", 0.0))

    # ── Snap O / waypoints / D to largest component ─────────────────────────
    tf = Transformer.from_crs("EPSG:4326", METRIC_CRS, always_xy=True)
    o_node, o_gap = _snap_to_largest(start_lonlat, G, tf)
    d_node, d_gap = _snap_to_largest(end_lonlat,   G, tf)
    print(f"    O snapped: {o_gap:.0f} m gap")
    print(f"    D snapped: {d_gap:.0f} m gap")

    wpt_nodes = []
    for idx, wlonlat in enumerate(wpt_lonlats):
        wn, wg = _snap_to_largest(wlonlat, G, tf)
        wpt_nodes.append(wn)
        print(f"    W{idx+1} {wlonlat} snapped: {wg:.0f} m gap")

    if o_node == d_node:
        print("    ERROR: O and D snapped to same node.")
        return gdf

    all_stops = [o_node] + wpt_nodes + [d_node]
    for a, b in zip(all_stops, all_stops[1:]):
        if not nx.has_path(G_w, a, b):
            print(f"    ERROR: no path between stops — check coordinates or add waypoints.")
            return gdf

    # ── Generate K candidate paths (Yen's algorithm) ────────────────────────
    # Each candidate = chain of shortest simple paths across waypoints
    print(f"    Generating up to {_K_CANDIDATES} candidate path(s) ...")
    raw_candidates = []   # list of node-lists (chained across waypoints)

    # Collect K candidates from the first hop; chain remaining hops
    first_a, first_b = all_stops[0], all_stops[1]
    try:
        for first_seg in shortest_simple_paths(G_w, first_a, first_b, weight="weight"):
            if len(raw_candidates) >= _K_CANDIDATES:
                break
            if len(all_stops) > 2:
                # chain remaining hops with standard shortest_path
                full = list(first_seg)
                ok = True
                for a, b in zip(all_stops[1:], all_stops[2:]):
                    try:
                        tail = nx.shortest_path(G_w, a, b, weight="weight")
                        full.extend(tail[1:])
                    except nx.NetworkXNoPath:
                        ok = False
                        break
                if ok:
                    raw_candidates.append(full)
            else:
                raw_candidates.append(list(first_seg))
    except nx.NetworkXNoPath:
        print("    ERROR: no path found.")
        return gdf

    if not raw_candidates:
        print("    ERROR: no candidate paths generated.")
        return gdf

    # ── Compute info for each candidate ─────────────────────────────────────
    def _candidate_info(path_nodes):
        seg_ids = {G_w[path_nodes[i]][path_nodes[i+1]]["segment_id"]
                   for i in range(len(path_nodes)-1)}
        real_ids = {s for s in seg_ids if s >= 0}
        length_km = sum(G_w[path_nodes[i]][path_nodes[i+1]]["length_m"]
                        for i in range(len(path_nodes)-1)
                        if G_w[path_nodes[i]][path_nodes[i+1]]["segment_id"] >= 0) / 1000
        if "is_target_op" in gdf.columns and real_ids:
            bnsf_km = gdf[gdf["segment_id"].isin(real_ids) &
                          gdf["is_target_op"].fillna(False)]["length_m"].sum() / 1000
        else:
            bnsf_km = length_km
        bnsf_pct = 100.0 * bnsf_km / max(length_km, 0.001)
        names = []
        if "name" in gdf.columns:
            names = gdf[gdf["segment_id"].isin(real_ids)]["name"].dropna().unique().tolist()
        names_str = ", ".join(names[:3]) + ("…" if len(names) > 3 else "")
        return {"path": path_nodes, "seg_ids": real_ids,
                "length_km": length_km, "bnsf_pct": bnsf_pct,
                "names_str": names_str}

    candidate_infos = [_candidate_info(p) for p in raw_candidates]

    # ── Print summary table ──────────────────────────────────────────────────
    print(f"    {'#':<4} {'Length km':>10}  {RAILWAY_OPERATOR+' %':>8}  Subdivisions")
    for i, ci in enumerate(candidate_infos):
        marker = " ◀ selected" if path_choice == i + 1 else ""
        print(f"    [{i+1}]  {ci['length_km']:>9.1f}  {ci['bnsf_pct']:>7.0f}%  "
              f"{ci['names_str']}{marker}")

    # ── Preview mode: save map and return unchanged ──────────────────────────
    if path_choice is None:
        out = preview_out_path or "path_candidates.png"
        _visualize_candidates(gdf, candidate_infos, out,
                              corridor_name, start_lonlat, end_lonlat, wpt_lonlats)
        print(f"    → Set 'path_choice': N  in CORRIDOR_ENDPOINTS['{corridor_name}'] "
              f"and re-run.")
        return gdf   # unchanged — caller can detect by checking path_choice

    # ── Use selected path ────────────────────────────────────────────────────
    if path_choice < 1 or path_choice > len(candidate_infos):
        print(f"    ERROR: path_choice={path_choice} out of range "
              f"(1–{len(candidate_infos)}).")
        return gdf

    chosen     = candidate_infos[path_choice - 1]
    path_nodes = chosen["path"]
    path_node_set = set(path_nodes)

    # ── Collect segment_ids, traversal order, direction ──────────────────────
    seg_dir = {}
    if "from_node" in gdf.columns and "to_node" in gdf.columns:
        seg_dir = {int(r["segment_id"]): (r["from_node"], r["to_node"])
                   for _, r in gdf.iterrows() if r["segment_id"] >= 0}

    path_seg_ids = {}   # segment_id → path_order
    flip_set     = set()
    order_idx    = 0
    for i in range(len(path_nodes) - 1):
        u, v = path_nodes[i], path_nodes[i + 1]
        sid  = G_w[u][v]["segment_id"]
        if sid < 0 or sid in path_seg_ids:
            continue
        path_seg_ids[sid] = order_idx
        order_idx += 1
        fn, _ = seg_dir.get(sid, (None, None))
        if fn is not None and fn != u:
            flip_set.add(sid)

    print(f"    corridor_mainline: {len(path_seg_ids)} segments  "
          f"({chosen['length_km']:.1f} km)")

    # ── Siding filter ────────────────────────────────────────────────────────
    mainline_union_m  = gdf_m[gdf_m["segment_id"].isin(path_seg_ids)].geometry.unary_union
    mainline_buffer_m = mainline_union_m.buffer(SIDING_BUFFER)

    G_off = nx.MultiGraph()
    for u, v, k, d in G.edges(keys=True, data=True):
        if d.get("segment_id", -1) not in path_seg_ids:
            G_off.add_edge(u, v, key=k,
                           segment_id=d["segment_id"],
                           length_m=d.get("length_m", 0.0))

    siding_seg_ids = set()
    n_kept = n_disc = 0
    for comp_set in nx.connected_components(G_off):
        if not (comp_set & path_node_set):
            n_disc += 1
            continue
        comp_sids = {ed["segment_id"]
                     for node in comp_set
                     for nb, edges in G_off[node].items()
                     for _, ed in edges.items()
                     if ed["segment_id"] >= 0}
        if not comp_sids:
            n_disc += 1
            continue
        comp_geom_m = gdf_m[gdf_m["segment_id"].isin(comp_sids)].geometry.unary_union
        if not comp_geom_m.within(mainline_buffer_m):
            n_disc += 1
            continue
        siding_seg_ids |= comp_sids
        n_kept += 1

    print(f"    sidings: {n_kept} kept  |  branch lines: {n_disc} removed")

    # ── Apply labels, path_order, direction, continuity check ────────────────
    def _label(sid):
        if sid in path_seg_ids:   return "corridor_mainline"
        if sid in siding_seg_ids: return "siding"
        return "removed"

    gdf = gdf.copy()
    gdf["segment_type"] = gdf["segment_id"].apply(_label)
    gdf["path_order"]   = gdf["segment_id"].map(path_seg_ids)

    def _maybe_flip(row):
        if row["segment_id"] in flip_set:
            return _LS(list(row.geometry.coords)[::-1])
        return row.geometry

    mask_main = gdf["segment_type"] == "corridor_mainline"
    gdf.loc[mask_main, "geometry"] = gdf[mask_main].apply(_maybe_flip, axis=1)
    gdf = gpd.GeoDataFrame(gdf, crs=GEO_CRS)
    gdf = gdf[gdf["segment_type"] != "removed"].copy().reset_index(drop=True)

    # Continuity check
    main_ordered  = gdf[gdf["segment_type"] == "corridor_mainline"].sort_values("path_order")
    coords_list_m = [list(g.coords)
                     for g in main_ordered.to_crs(METRIC_CRS).geometry]
    gaps_found = 0
    for i in range(len(coords_list_m) - 1):
        gap_m = Point(coords_list_m[i][-1]).distance(Point(coords_list_m[i+1][0]))
        if gap_m > 1.0:
            gaps_found += 1
            if gaps_found <= 3:
                print(f"    GAP at order {i}→{i+1}: {gap_m:.1f} m")
    if gaps_found == 0:
        print(f"    Continuity OK — {len(main_ordered)} segments, no gaps")
    else:
        print(f"    WARNING: {gaps_found} gap(s) — add waypoints or increase "
              f"GAP_REPAIR_THRESHOLD")

    n_main = (gdf["segment_type"] == "corridor_mainline").sum()
    n_sid  = (gdf["segment_type"] == "siding").sum()
    print(f"    Result: {n_main} corridor_mainline + {n_sid} sidings")
    return gdf


# ---------------------------------------------------------------------------
# Step 8: Output subsets
# ---------------------------------------------------------------------------
def extract_subsets(gdf: gpd.GeoDataFrame):
    mainline_candidates = gdf[gdf["segment_type"] == "corridor_mainline"].copy()
    sidings             = gdf[gdf["segment_type"] == "siding"].copy()
    print(f"[8] Subsets: {len(mainline_candidates)} corridor_mainline, "
          f"{len(sidings)} sidings")
    return mainline_candidates, sidings


# ---------------------------------------------------------------------------
# Step 8: Visualize
# ---------------------------------------------------------------------------
def visualize(gdf: gpd.GeoDataFrame, out_path: str,
              title: str = "Railway Graph",
              corridor_name: str = None):
    """
    Four-layer map with O/D markers and km annotations on the mainline.
      z=0  Texas outline
      z=1  corridor_mainline / mainline_candidate (steelblue)
      z=2  siding (darkorange dashed, above mainline)
      z=3  synthetic connectors (red dotted)
      z=4  O marker (green star), D marker (red star), waypoints (yellow triangle)
    """
    print("[8] Visualize ...")

    fig, ax = plt.subplots(figsize=(16, 10))
    ax.set_facecolor("#f8f8f8")

    # z=0 — Texas boundary
    try:
        states = gpd.read_file(NE_SHP)
        texas  = states[states["name"] == "Texas"].to_crs(gdf.crs)
        if not texas.empty:
            texas.boundary.plot(ax=ax, color="#aaaaaa", linewidth=0.8, zorder=0)
    except Exception as e:
        print(f"    WARNING: basemap skipped ({e})")

    # Subset layers
    mainline = gdf[gdf["segment_type"].isin(["corridor_mainline", "mainline_candidate"])]
    sidings  = gdf[gdf["segment_type"] == "siding"]
    synth    = (gdf[gdf.get("synthetic", pd.Series(False, index=gdf.index)).astype(bool)]
                if "synthetic" in gdf.columns else gpd.GeoDataFrame())

    if not mainline.empty:
        mainline.plot(ax=ax, color="steelblue", linewidth=1.5, zorder=1)
    if not sidings.empty:
        sidings.plot(ax=ax, color="darkorange", linewidth=2.2,
                     linestyle="--", zorder=2)
    if not synth.empty:
        synth.plot(ax=ax, color="red", linewidth=1.5, linestyle=":", zorder=3)

    # z=4 — O / D / waypoint markers + km labels on ordered mainline
    if corridor_name and corridor_name in CORRIDOR_ENDPOINTS:
        info = CORRIDOR_ENDPOINTS[corridor_name]
        o_lon, o_lat = info["start"]
        d_lon, d_lat = info["end"]
        wpts         = info.get("waypoints", [])

        ax.plot(o_lon, o_lat, marker="*", markersize=14,
                color="green", zorder=5, label="O (start)")
        ax.plot(d_lon, d_lat, marker="*", markersize=14,
                color="red",   zorder=5, label="D (end)")
        ax.annotate("O", (o_lon, o_lat), fontsize=9, fontweight="bold",
                    color="green", xytext=(4, 4), textcoords="offset points")
        ax.annotate("D", (d_lon, d_lat), fontsize=9, fontweight="bold",
                    color="red",   xytext=(4, 4), textcoords="offset points")

        for wi, (wlon, wlat) in enumerate(wpts):
            ax.plot(wlon, wlat, marker="^", markersize=10,
                    color="gold", zorder=5)
            ax.annotate(f"W{wi+1}", (wlon, wlat), fontsize=8,
                        xytext=(4, 4), textcoords="offset points")

        # km annotations every 20 km along ordered mainline
        if "path_order" in gdf.columns and not mainline.empty:
            ordered = (mainline[mainline["path_order"].notna()]
                       .sort_values("path_order"))
            if not ordered.empty:
                ordered_m = ordered.to_crs(METRIC_CRS)
                cum_km, km_step = 0.0, 20.0
                next_label = km_step
                for _, row in ordered_m.iterrows():
                    coords = list(row.geometry.coords)
                    for j in range(len(coords) - 1):
                        seg_len = Point(coords[j]).distance(Point(coords[j + 1])) / 1000
                        cum_km += seg_len
                        if cum_km >= next_label:
                            # back-project to GEO_CRS for annotation
                            mx, my = coords[j + 1]
                            tmp = gpd.GeoDataFrame({"geometry": [Point(mx, my)]},
                                                   crs=METRIC_CRS).to_crs(GEO_CRS)
                            gx = tmp.geometry.iloc[0].x
                            gy = tmp.geometry.iloc[0].y
                            ax.annotate(f"{int(next_label)} km", (gx, gy),
                                        fontsize=7, color="steelblue",
                                        xytext=(2, 2), textcoords="offset points")
                            next_label += km_step

    # Bounds: extend to include O/D markers so they are never clipped
    bounds = list(gdf.total_bounds)   # [minx, miny, maxx, maxy]
    if corridor_name and corridor_name in CORRIDOR_ENDPOINTS:
        info = CORRIDOR_ENDPOINTS[corridor_name]
        for lon, lat in ([info["start"], info["end"]]
                         + info.get("waypoints", [])):
            bounds[0] = min(bounds[0], lon)
            bounds[1] = min(bounds[1], lat)
            bounds[2] = max(bounds[2], lon)
            bounds[3] = max(bounds[3], lat)
    pad = 0.05
    ax.set_xlim(bounds[0] - pad, bounds[2] + pad)
    ax.set_ylim(bounds[1] - pad, bounds[3] + pad)

    from matplotlib.lines import Line2D
    mainline_label = ("corridor_mainline" if "corridor_mainline" in gdf["segment_type"].values
                      else "mainline_candidate")
    handles = [
        Line2D([0], [0], color="#aaaaaa", linewidth=0.8, label="Boundary"),
        Line2D([0], [0], color="steelblue", linewidth=1.5,
               label=f"{mainline_label} ({len(mainline)})"),
        Line2D([0], [0], color="darkorange", linewidth=2.2, linestyle="--",
               label=f"siding ({len(sidings)})"),
    ]
    if not synth.empty:
        handles.append(Line2D([0], [0], color="red", linewidth=1.5,
                               linestyle=":", label=f"synthetic ({len(synth)})"))
    if corridor_name:
        handles += [
            Line2D([0], [0], marker="*", color="green", linestyle="None",
                   markersize=10, label="O start"),
            Line2D([0], [0], marker="*", color="red",   linestyle="None",
                   markersize=10, label="D end"),
        ]
    ax.legend(handles=handles, loc="upper left", fontsize=9, framealpha=0.85)
    ax.set_title(title, fontsize=13)
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")

    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close()
    print(f"    Saved → {out_path}")


def clip_to_corridor(gdf: gpd.GeoDataFrame, corridor_name: str) -> gpd.GeoDataFrame:
    """Spatially clip gdf to a bounding box around a named corridor."""
    if corridor_name not in CORRIDOR_ENDPOINTS:
        raise ValueError(f"Unknown corridor '{corridor_name}'. "
                         f"Options: {list(CORRIDOR_ENDPOINTS.keys())}")

    info = CORRIDOR_ENDPOINTS[corridor_name]
    buf  = info["buffer_deg"]
    lon0, lat0 = info["start"]
    lon1, lat1 = info["end"]

    minx = min(lon0, lon1) - buf
    maxx = max(lon0, lon1) + buf
    miny = min(lat0, lat1) - buf
    maxy = max(lat0, lat1) + buf

    print(f"    Clipping to bbox: lon [{minx:.3f}, {maxx:.3f}], "
          f"lat [{miny:.3f}, {maxy:.3f}]")
    clipped = gdf.cx[minx:maxx, miny:maxy].copy().reset_index(drop=True)
    print(f"    After clip: {len(clipped)} segments (was {len(gdf)})")
    return clipped


# ---------------------------------------------------------------------------
# Main — full region
# ---------------------------------------------------------------------------
def save_outputs(gdf: gpd.GeoDataFrame,
                 mainline_candidates: gpd.GeoDataFrame,
                 sidings: gpd.GeoDataFrame,
                 corridor_name: str,
                 corridor_dir: str):
    """
    Save to corridor_dir/:
      {corridor}_railway_graph.gpkg  (layers: railway_graph, corridor_mainline, sidings)
      sidings.csv                    (siding segments, geometry dropped)

    The GeoPackage is retained because the Phase C siding-fix tools read its
    corridor_mainline / sidings layers.
    """
    os.makedirs(corridor_dir, exist_ok=True)
    slug     = corridor_name.replace("/", "-")
    gpkg_out = os.path.join(corridor_dir, f"{slug}_railway_graph.gpkg")

    # GeoPackage — all three layers in one file
    gdf.to_file(gpkg_out, layer="railway_graph",    driver="GPKG")
    if not mainline_candidates.empty:
        mainline_candidates.to_file(gpkg_out, layer="corridor_mainline", driver="GPKG")
    if not sidings.empty:
        sidings.to_file(gpkg_out, layer="sidings", driver="GPKG")
    print(f"    GPKG  → {gpkg_out}")

    # sidings.csv — geometry dropped
    sidings.drop(columns=["geometry"], errors="ignore").to_csv(
        os.path.join(corridor_dir, "sidings.csv"), index=False)
    print(f"    sidings.csv → {corridor_dir}/sidings.csv")


def run_corridor(corridor_name: str,
                 base_dir: str = OUTPUT_DIR,
                 filter_mode: str = "median_sg",
                 apply_siding_filter: bool = False):
    """
    Full pipeline for one corridor (a key in CORRIDOR_ENDPOINTS / od_pairs.csv).
    Region, operator, and raw-data paths are read from the corridor's config row.
    Outputs saved to base_dir/{corridor_name}+gis/

    filter_mode          : elevation-profile smoothing mode for Phase B
        "baseline" | "ground" | "median" | "median_sg"
    apply_siding_filter  : if True, drop sidings shorter than 100 cars × 60 ft
        (1828.8 m) before saving outputs.

    Returns (railway_graph_df, mainline_candidates, sidings).
    """
    global RAILWAY_OPERATOR
    if corridor_name not in CORRIDOR_ENDPOINTS:
        raise ValueError(f"Unknown corridor {corridor_name!r}. "
                         f"Options (is_run==1): {list(CORRIDOR_ENDPOINTS)}")
    info             = CORRIDOR_ENDPOINTS[corridor_name]
    RAILWAY_OPERATOR = info.get("operator", RAILWAY_OPERATOR)
    gpkg_path        = info["gpkg"]
    pbf_path         = info["pbf"]

    slug         = corridor_name.replace("/", "-")
    corridor_dir = os.path.join(base_dir, f"{slug}+gis")
    os.makedirs(corridor_dir, exist_ok=True)          # create before visualize
    out_png      = os.path.join(corridor_dir, "railway_horiz_graph.png")
    preview_png  = os.path.join(corridor_dir, "path_candidates.png")

    print("\n" + "=" * 60)
    print(f"CORRIDOR: {corridor_name}  "
          f"[operator={RAILWAY_OPERATOR}, region={info['region']}]")
    print("=" * 60)

    gdf = ingest(gpkg_path, pbf_path)
    gdf = filter_railway(gdf)
    gdf = clip_to_corridor(gdf, corridor_name)
    gdf = classify(gdf)
    gdf = clean_and_snap(gdf)
    G, gdf = build_graph(gdf)
    gdf = validate_and_repair(G, gdf)
    gdf = extract_od_mainline(gdf, corridor_name, preview_out_path=preview_png)

    # Preview mode: path_choice not yet set → stop here
    path_choice = CORRIDOR_ENDPOINTS[corridor_name].get("path_choice")
    if path_choice is None:
        print(f"\n  [PREVIEW] Candidate map saved → {preview_png}")
        print(f"  Set path_choice in od_pairs.csv for '{corridor_name}' and re-run.")
        return gdf, gpd.GeoDataFrame(), gpd.GeoDataFrame()

    mainline_candidates, sidings = extract_subsets(gdf)
    sidings = check_siding_capacity(sidings, apply_filter=apply_siding_filter)
    visualize(gdf, out_png, title=f"Railway Graph — {corridor_name}",
              corridor_name=corridor_name)
    save_outputs(gdf, mainline_candidates, sidings, corridor_name, corridor_dir)

    # Phase B — elevation profile → smooth → vertical profile → ALTRIOS YAML + locations.csv
    if not mainline_candidates.empty:
        run_profile_pipeline(corridor_name, mainline_candidates,
                             corridor_dir, filter_mode=filter_mode)

        # Phase C — wire every siding into Network.yaml (mandatory) and
        # visualise the resulting connectivity with entry→exit link indices.
        print(f"\n[C] Siding connectivity ({corridor_name}) …")
        fix_connections(corridor_name, base_dir=base_dir)
        visualize_siding_connectivity(corridor_name, base_dir=base_dir)

    show_cols = [c for c in ["segment_id", "length_m", "name",
                              "component_id", "segment_type"]
                 if c in gdf.columns]
    print(f"\n  Total: {len(gdf)}  |  mainline: {len(mainline_candidates)}"
          f"  |  sidings: {len(sidings)}")
    if not mainline_candidates.empty:
        print("  Mainline sample:")
        print(mainline_candidates[show_cols].head(5).to_string(index=False))
    if not sidings.empty:
        print("  Siding sample:")
        print(sidings[show_cols].head(5).to_string(index=False))

    return gdf, mainline_candidates, sidings


def run_all_corridors(base_dir: str = OUTPUT_DIR,
                      filter_mode: str = "median_sg",
                      apply_siding_filter: bool = False):
    """Run the full pipeline for every corridor flagged is_run==1 in od_pairs.csv.

    filter_mode          : passed through to run_corridor / run_profile_pipeline.
        "baseline" | "ground" | "median" | "median_sg"
    apply_siding_filter  : passed through to run_corridor.
    """
    results = {}
    failed  = []
    for name in CORRIDOR_ENDPOINTS:
        try:
            gdf, mc, sd = run_corridor(name, base_dir,
                                       filter_mode=filter_mode,
                                       apply_siding_filter=apply_siding_filter)
            results[name] = (gdf, mc, sd)
        except Exception as e:
            print(f"\n  ERROR in {name}: {e}")
            failed.append(name)

    print("\n" + "=" * 60)
    print("ALL CORRIDORS DONE")
    print("=" * 60)
    for name, (gdf, mc, sd) in results.items():
        print(f"  {name:<30}  mainline {len(mc):>4}  sidings {len(sd):>4}")
    if failed:
        print(f"\n  FAILED: {failed}")
    return results


# =============================================================================
# ── STAGE 9: ELEVATION PROFILE (EPQS + 50 m sampling)  ───────────────────────
# =============================================================================

_ELEV_CACHE_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "elevation_cache.sqlite")
_SAMPLE_M      = 50.0
_MAX_EL_WORKERS = 20
_EPQS_URL      = ("https://epqs.nationalmap.gov/v1/json"
                  "?x={lon}&y={lat}&wkid=4326&units=Meters&includeDate=false")
_EPQS_TIMEOUT  = 15
_EPQS_RETRY    = 3
_EPQS_NO_DATA  = -1_000_000
_EP_SNAP       = 1e-5                  # coord snap for siding attachment

_TO_PROJ   = Transformer.from_crs("EPSG:4326", METRIC_CRS, always_xy=True)
_FROM_PROJ = Transformer.from_crs(METRIC_CRS,  "EPSG:4326", always_xy=True)


def _parse_speed_str(s):
    """'60 mph' → 60.0; None if missing."""
    if not s:
        return None
    m = _re.search(r"(\d+\.?\d*)", str(s))
    return float(m.group(1)) if m else None


class ElevationCache:
    """Thread-safe SQLite cache for EPQS results. Key: (lon5, lat5)."""
    PREC = 5

    def __init__(self, db_path=_ELEV_CACHE_DB):
        self._db = db_path
        conn = sqlite3.connect(db_path)
        conn.execute("""CREATE TABLE IF NOT EXISTS elevations (
            lon REAL NOT NULL, lat REAL NOT NULL, elev REAL,
            PRIMARY KEY (lon, lat))""")
        conn.commit(); conn.close()

    def _k(self, lon, lat):
        return round(lon, self.PREC), round(lat, self.PREC)

    def get_many(self, points):
        cached = {}
        conn = sqlite3.connect(self._db)
        for lon, lat in points:
            k = self._k(lon, lat)
            row = conn.execute(
                "SELECT elev FROM elevations WHERE lon=? AND lat=?", k
            ).fetchone()
            if row:
                cached[k] = row[0]
        conn.close()
        return cached

    def put_many(self, mapping):
        conn = sqlite3.connect(self._db)
        conn.executemany("INSERT OR REPLACE INTO elevations VALUES (?,?,?)",
            [(lon, lat, elev) for (lon, lat), elev in mapping.items()])
        conn.commit(); conn.close()


def _fetch_one_elev(lon, lat):
    url = _EPQS_URL.format(lon=lon, lat=lat)
    for attempt in range(_EPQS_RETRY):
        try:
            r = requests.get(url, timeout=_EPQS_TIMEOUT)
            r.raise_for_status()
            val = r.json().get("value")
            if val is not None:
                elev = float(val)
                return lon, lat, (None if elev < _EPQS_NO_DATA + 1 else elev)
        except Exception:
            time.sleep(0.4 * (attempt + 1))
    return lon, lat, None


def fetch_elevations(points, cache):
    """Fetch EPQS elevations for all points, using SQLite cache first."""
    keys    = [cache._k(lon, lat) for lon, lat in points]
    cached  = cache.get_many(points)
    results = dict(cached)
    to_fetch = [k for k in keys if k not in cached]
    if not to_fetch:
        return results

    print(f"    Fetching {len(to_fetch)} elevations ({len(cached)} cached)…",
          flush=True)
    new = {}
    with ThreadPoolExecutor(max_workers=_MAX_EL_WORKERS) as pool:
        futures = {pool.submit(_fetch_one_elev, lon, lat): (lon, lat)
                   for lon, lat in to_fetch}
        done = 0
        for fut in as_completed(futures):
            lon, lat, elev = fut.result()
            k = cache._k(lon, lat)
            new[k] = elev; results[k] = elev
            done += 1
            if done % 500 == 0 or done == len(to_fetch):
                print(f"      … {done}/{len(to_fetch)}", flush=True)
    cache.put_many(new)
    print(f"    Stored {len(new)} new elevations in cache.", flush=True)
    return results


def _sample_geom_50m(geom_wgs84, interval_m=_SAMPLE_M):
    """Interpolate (lon, lat) points every interval_m metres along the geometry."""
    coords_utm = [_TO_PROJ.transform(x, y) for x, y in geom_wgs84.coords]
    geom_utm   = _LS(coords_utm)
    total_m    = geom_utm.length
    pts, dists = [], []
    d = 0.0
    while d <= total_m + 1e-3:
        dc = min(d, total_m)
        pt = geom_utm.interpolate(dc)
        lon, lat = _FROM_PROJ.transform(pt.x, pt.y)
        pts.append((lon, lat)); dists.append(dc)
        d += interval_m
    return pts, dists


def _compute_curvature_deg(lons, lats):
    """Degree-of-curve at each sample via 3-point circumscribed circle."""
    n     = len(lons)
    curvs = np.zeros(n)
    lat_mid = np.radians(np.mean(lats))
    xs = 111_000.0 * np.cos(lat_mid)
    ys = 111_000.0

    def _m(lon, lat):
        return np.array([lon * xs, lat * ys])

    for i in range(1, n - 1):
        p1, p2, p3 = (_m(lons[i-1], lats[i-1]),
                      _m(lons[i],   lats[i]),
                      _m(lons[i+1], lats[i+1]))
        area = 0.5 * abs((p2[0]-p1[0])*(p3[1]-p1[1])
                         - (p3[0]-p1[0])*(p2[1]-p1[1]))
        if area < 1e-3:
            continue
        a = np.linalg.norm(p2-p1)
        b = np.linalg.norm(p3-p2)
        c = np.linalg.norm(p3-p1)
        r_ft = (a * b * c) / (4.0 * area) * 3.28084
        if r_ft > 1.0:
            curvs[i] = 5729.578 / r_ft

    if n >= 2:
        curvs[0] = curvs[1]; curvs[n-1] = curvs[n-2]
    return curvs


def build_elevation_profile(mainline_gdf, cache):
    """
    Sample the ordered mainline every 50 m, fetch EPQS elevations, and
    compute grade (%) and curvature (deg-of-curve).

    Returns DataFrame indexed by (lon, lat) with columns:
        segment_type, path_order, cumulative_dist_m,
        elevation_m, grade_pct, curvature_deg, speed_mph, subdivision_name
    """
    rows     = []
    cum_dist = 0.0

    for _, row in mainline_gdf.sort_values("path_order").iterrows():
        is_conn = bool(row.get("synthetic", False))
        spd     = _parse_speed_str(row.get("maxspeed")) or 40.0
        seg_type = "connector" if is_conn else "mainline"

        pts, dists = _sample_geom_50m(row.geometry)
        for (lon, lat), d_in_seg in zip(pts, dists):
            rows.append({
                "lon":               lon,
                "lat":               lat,
                "segment_type":      seg_type,
                "path_order":        int(row["path_order"]),
                "cumulative_dist_m": cum_dist + d_in_seg,
                "speed_mph":         spd,
                "subdivision_name":  row.get("name") or "",
            })
        cum_dist += float(row["length_m"])

    df = pd.DataFrame(rows)

    # ── Fetch elevations ──────────────────────────────────────────────────────
    all_pts  = list(zip(df["lon"], df["lat"]))
    elev_map = fetch_elevations(all_pts, cache)
    df["elevation_m"] = [elev_map.get(cache._k(lon, lat))
                         for lon, lat in zip(df["lon"], df["lat"])]

    # ── Grade ─────────────────────────────────────────────────────────────────
    df_s = df.sort_values("cumulative_dist_m")
    g    = np.zeros(len(df_s))
    elevs = df_s["elevation_m"].tolist()
    dists = df_s["cumulative_dist_m"].tolist()
    for i in range(1, len(elevs)):
        e0, e1, dd = elevs[i-1], elevs[i], dists[i] - dists[i-1]
        if e0 is not None and e1 is not None and dd > 0:
            g[i] = (e1 - e0) / dd * 100.0
    df.loc[df_s.index, "grade_pct"] = g

    # ── Curvature ─────────────────────────────────────────────────────────────
    curvs = _compute_curvature_deg(df_s["lon"].values, df_s["lat"].values)
    df.loc[df_s.index, "curvature_deg"] = curvs

    df.set_index(["lon", "lat"], inplace=True)
    return df[["segment_type", "path_order", "cumulative_dist_m",
               "elevation_m", "grade_pct", "curvature_deg",
               "speed_mph", "subdivision_name"]]


# =============================================================================
# ── STAGE 10: SMOOTHING + CONSTRAINT CLIPPING  ────────────────────────────────
# =============================================================================

_ALL_FILTER_MODES = ("baseline", "ground", "median", "median_sg")


def _heading_arr(lons, lats):
    """Bearing change (rad) at each interior sample."""
    n = len(lons)
    hc = np.zeros(n)
    cos_lat = np.cos(np.radians(np.mean(lats)))
    for i in range(1, n - 1):
        va = np.array([(lons[i]-lons[i-1])*cos_lat, lats[i]-lats[i-1]])
        vb = np.array([(lons[i+1]-lons[i])*cos_lat, lats[i+1]-lats[i]])
        na, nb = np.linalg.norm(va), np.linalg.norm(vb)
        if na > 1e-12 and nb > 1e-12:
            hc[i] = np.arccos(np.clip(np.dot(va, vb)/(na*nb), -1.0, 1.0))
    if n >= 2:
        hc[0], hc[-1] = hc[1], hc[-2]
    return hc


def _smooth_link_data(offsets, values,
                      window_length=_SG_WIN,
                      order=_SG_ORDER,
                      segment_length=_SG_SEG_M,
                      apply_savgol=True):
    """
    Savitzky-Golay smoothing with endpoint preservation.

    Steps:
      1. Resample to evenly-spaced grid (segment_length metres) via linear interp.
      2. Apply savgol_filter on the uniform grid.
      3. Interpolate result back to the original offsets.
      4. Restore first and last sample to their original values (endpoint clamp).
      5. Fall back to plain re-interpolation if NaNs appear or apply_savgol=False.
    """
    from scipy.signal import savgol_filter as _savgol
    from scipy.interpolate import interp1d as _interp1d

    offsets = np.asarray(offsets, dtype=float)
    values  = np.asarray(values,  dtype=float)

    interp_offsets = np.arange(0, offsets[-1] + segment_length, segment_length)
    interp_offsets = np.clip(interp_offsets, offsets[0], offsets[-1])

    f1             = _interp1d(offsets, values, bounds_error=False,
                               fill_value="extrapolate")
    interp_values  = f1(interp_offsets)

    n   = len(interp_values)
    win = min(n, int(window_length))
    if win % 2 == 0:
        win = max(1, win - 1)          # savgol requires odd window
    ord_ = min(n - 1, int(order))

    if apply_savgol and n > ord_ + 1:
        smoothed = _savgol(interp_values, win, ord_, mode="nearest")
    else:
        smoothed = interp_values

    f2     = _interp1d(interp_offsets, smoothed,
                       bounds_error=False, fill_value="extrapolate")
    result = f2(offsets)

    if np.isnan(result).any():
        print("    WARNING: SG smoothing produced NaN — falling back to median-only.")
        result = f1(offsets)

    # Preserve endpoints
    result[0]  = values[0]
    result[-1] = values[-1]
    return result


def smooth_and_constrain(profile_df, filter_mode="baseline"):
    """
    Elevation → grade smoothing + physical-constraint clipping.

    filter_mode
    -----------
    "baseline"  : no smoothing — raw EPQS elevation, loose grade clip (_MAX_GRADE_BASELINE)
    "ground"    : no smoothing — raw EPQS elevation, strict grade clip (_MAX_GRADE_INTERNAL)
    "median"    : scipy median_filter on elevation, recompute grade, strict clip
    "median_sg" : median_filter → Savitzky-Golay (_smooth_link_data) on elevation,
                  recompute grade, strict clip

    Curvature processing is identical across all three modes (smoothing + clip).

    Returns DataFrame with columns:
        distance_m, elevation_m, grade, curvature_rad_per_m,
        speed_mph, subdivision_name, is_connector
    """
    from scipy.ndimage import median_filter as _median_filter

    if filter_mode not in _ALL_FILTER_MODES:
        raise ValueError(f"filter_mode must be one of {_ALL_FILTER_MODES}, "
                         f"got {filter_mode!r}")

    ml = (profile_df[profile_df["segment_type"].isin(["mainline", "connector"])]
          .sort_values("cumulative_dist_m").copy())
    ml.rename(columns={"cumulative_dist_m": "distance_m"}, inplace=True)
    ml.reset_index(inplace=True)            # lon, lat → regular columns

    elev_raw = ml["elevation_m"].values.copy()
    dist     = ml["distance_m"].values

    # ── Elevation smoothing (mode-specific) ───────────────────────────────────
    if filter_mode in ("baseline", "ground"):
        elev = elev_raw  # no smoothing — preserve original EPQS values

    elif filter_mode == "median":
        elev = _median_filter(elev_raw, size=_MEDIAN_WIN, mode="nearest")

    else:  # median_sg
        elev = _median_filter(elev_raw, size=_MEDIAN_WIN, mode="nearest")
        elev = _smooth_link_data(dist, elev,
                                 window_length=_SG_WIN,
                                 order=_SG_ORDER,
                                 segment_length=_SG_SEG_M)

    ml["elevation_m"] = elev

    # ── Grade: recompute from (smoothed) elev → clip ─────────────────────────
    g = np.zeros(len(elev))
    for i in range(1, len(elev)):
        dd = dist[i] - dist[i - 1]
        if dd > 0 and not (np.isnan(elev[i]) or np.isnan(elev[i - 1])):
            g[i] = (elev[i] - elev[i - 1]) / dd

    if filter_mode == "baseline":
        ml["grade"] = np.clip(g, -_MAX_GRADE_BASELINE, _MAX_GRADE_BASELINE)
    else:  # ground / median / median_sg — strict clip
        ml["grade"] = np.clip(g, -_MAX_GRADE_INTERNAL, _MAX_GRADE_INTERNAL)

    # ── Curvature: smooth → heading-outlier mask → clip (same for all modes) ──
    curv = (pd.Series(ml["curvature_deg"].fillna(0.0).values * _DEG_TO_RAD_M)
            .rolling(_CURV_WIN, center=True, min_periods=1).mean().values)

    lons = ml["lon"].values if "lon" in ml.columns else np.zeros(len(ml))
    lats = ml["lat"].values if "lat" in ml.columns else np.zeros(len(ml))
    hc   = _heading_arr(lons, lats)
    if hc.max() > _MAX_HEADING_INTERNAL:
        curv_bg = (pd.Series(curv)
                   .rolling(_CURV_WIN * 3, center=True, min_periods=1)
                   .mean().values)
        curv[hc > _MAX_HEADING_INTERNAL] = curv_bg[hc > _MAX_HEADING_INTERNAL]

    ml["curvature_rad_per_m"] = np.clip(curv, 0.0, _MAX_CURV_RAD_M_INTERNAL)

    # ── Speed: fill gaps ──────────────────────────────────────────────────────
    ml["speed_mph"]    = ml["speed_mph"].ffill().bfill()
    ml["is_connector"] = ml["segment_type"] == "connector"

    return ml[["distance_m", "elevation_m", "grade", "curvature_rad_per_m",
               "speed_mph", "subdivision_name", "is_connector"]]


# =============================================================================
# ── STAGE 11: PROFILE VISUALIZATION (3-row: speed / grade / elevation)  ───────
# =============================================================================

def plot_profile_3row(df, corridor_name, out_path, raw_grade=None):
    """
    3 × 1 figure, shared x-axis (distance km).
    Row 1 – Speed (mph, step)  |  Row 2 – Grade (fraction)  |  Row 3 – Elevation (m)
    Thicker lines and larger fonts; connector spans shaded orange.
    """
    x_km = df["distance_m"] / 1000.0

    def _find_runs(arr):
        runs, start, in_run = [], 0, False
        for i, v in enumerate(arr):
            if v and not in_run:
                start, in_run = i, True
            elif not v and in_run:
                runs.append((start, i)); in_run = False
        if in_run:
            runs.append((start, len(arr)))
        return runs

    fig, axes = plt.subplots(3, 1, figsize=(18, 13),
                             sharex=True, constrained_layout=True)
    fig.suptitle(
        f"{corridor_name}  —  BNSF Mainline Profile\n"
        f"max grade ±{_MAX_GRADE*100:.1f}%  |  max curvature {_MAX_CURV_RAD_M} rad/m",
        fontsize=16, fontweight="bold")

    panels = [
        ("speed_mph",          "Speed (mph)",       "tab:green",
         None,                    None,                   True),
        ("grade",              "Grade (fraction)",  "tab:red",
         -_MAX_GRADE_INTERNAL, _MAX_GRADE_INTERNAL, False),
        ("elevation_m",        "Elevation (m)",     "tab:blue",
         None,        None,       False),
    ]

    for ax, (col, ylabel, color, lo, hi, is_step) in zip(axes, panels):
        y = df[col]
        if is_step:
            ax.step(x_km, y, where="post", color=color,
                    linewidth=3.0, label=ylabel, alpha=0.95)
        else:
            ax.plot(x_km, y, color=color,
                    linewidth=2.5, alpha=0.95, label=ylabel)

        if col == "elevation_m":
            ax.fill_between(x_km, y, y.min() * 0.99, alpha=0.10, color=color)
        if col == "grade":
            ax.fill_between(x_km, y, 0, alpha=0.10, color=color)
            if raw_grade is not None:
                ax.plot(x_km, raw_grade, color="tab:gray", linewidth=0.8,
                        alpha=0.55, label="raw grade", zorder=1)

        if lo is not None:
            ax.axhline(lo, color="#333333", linewidth=1.4,
                       linestyle="--", alpha=0.75, label=f"limit {lo:+.3f}")
        if hi is not None:
            ax.axhline(hi, color="#333333", linewidth=1.4,
                       linestyle="--", alpha=0.75, label=f"limit +{hi:.3f}")

        if "is_connector" in df.columns:
            for s, e in _find_runs(df["is_connector"].values):
                ax.axvspan(x_km.iloc[s],
                           x_km.iloc[min(e, len(x_km) - 1)],
                           color="orange", alpha=0.18, linewidth=0)

        ax.set_ylabel(ylabel, fontsize=13)
        ax.tick_params(labelsize=12)
        ax.grid(True, linestyle=":", linewidth=0.6, alpha=0.65)
        ax.legend(fontsize=11, loc="upper right", framealpha=0.75)

    axes[-1].set_xlabel("Cumulative distance (km)", fontsize=13)
    axes[-1].xaxis.set_major_formatter(ticker.FormatStrFormatter("%.0f"))

    if "is_connector" in df.columns and df["is_connector"].any():
        axes[0].legend(
            handles=[Patch(facecolor="orange", alpha=0.35,
                           label="Connector (synthetic gap-fill)")],
            fontsize=11, loc="upper left", framealpha=0.8)

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    plt.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"    Profile plot → {out_path}")


# =============================================================================
# ── STAGE 12: ALTRIOS YAML + LOCATION.CSV  ────────────────────────────────────
# =============================================================================

_METER_PER_MILE   = 1609.34
_DUMMY_LINK_M     = 100_000
_DUMMY_OFFSET     = 100_000
_RAD_M_TO_DOC     = 5729.578 / 3.28084   # rad/m → degree-of-curve


def _seg_df_from_profile(profile_df):
    """
    Build one-segment-per-row table from constrained profile.
    Elevation is re-integrated from the clipped grade so every segment's
    (elev_end − elev_begin) / length_m = grade ≤ MAX_GRADE.
    """
    d   = profile_df["distance_m"].values
    g   = profile_df["grade"].values
    c   = profile_df["curvature_rad_per_m"].values
    sp  = profile_df["speed_mph"].values
    e0  = float(profile_df["elevation_m"].values[0])

    e_acc    = np.empty(len(d))
    e_acc[0] = e0
    for i in range(1, len(d)):
        dl = d[i] - d[i-1]
        e_acc[i] = e_acc[i-1] + g[i-1] * dl if dl > 0 else e_acc[i-1]

    rows = []
    for i in range(len(d) - 1):
        length_m = float(d[i+1] - d[i])
        if length_m <= 0:
            continue
        rows.append({
            "BEG MP"        : d[i]     / _METER_PER_MILE,
            "END MP"        : d[i+1]   / _METER_PER_MILE,
            "LENGTH (M)"    : length_m,
            "ELEV_BEGIN (M)": float(e_acc[i]),
            "ELEV (M)"      : float(e_acc[i+1]),
            "DEG OF CURVE"  : float(c[i]) * _RAD_M_TO_DOC,
            "SPEED"         : float(sp[i]),
        })
    return pd.DataFrame(rows)


def _fwd_df(seg):
    """Build forward DataFrame with dummy links."""
    n      = len(seg)
    beg    = seg["BEG MP"].values
    end    = seg["END MP"].values
    length = seg["LENGTH (M)"].values
    el_beg = seg["ELEV_BEGIN (M)"].values
    el_end = seg["ELEV (M)"].values
    sp     = seg["SPEED"].values * 0.447      # mph → m/s

    off_end   = np.cumsum(length) + _DUMMY_OFFSET
    off_beg   = np.roll(off_end, 1); off_beg[0] = _DUMMY_OFFSET
    heading   = np.zeros(n)

    ml = pd.DataFrame({
        "beg_mp": beg, "end_mp": end,
        "offset_begin(m)": off_beg, "offset_end(m)": off_end,
        "elevation_begin(m)": el_beg, "elevation_end(m)": el_end,
        "heading_begin(rad)": heading, "heading_end(rad)": heading,
        "direction": 0, "is_fwd": True,
        "length(m)": length, "speed(m/s)": sp, "is_siding": False,
    })

    last_off = float(off_end[-1])
    dummy_s  = dict(beg_mp=np.nan, end_mp=np.nan,
                    **{"offset_begin(m)": _DUMMY_OFFSET - _DUMMY_LINK_M,
                       "offset_end(m)": _DUMMY_OFFSET},
                    **{"elevation_begin(m)": float(el_beg[0]),
                       "elevation_end(m)": float(el_beg[0])},
                    **{"heading_begin(rad)": 0.0, "heading_end(rad)": 0.0},
                    direction=0, is_fwd=True,
                    **{"length(m)": _DUMMY_LINK_M, "speed(m/s)": float(sp[0])},
                    is_siding=False)
    dummy_e  = dict(beg_mp=np.nan, end_mp=np.nan,
                    **{"offset_begin(m)": last_off,
                       "offset_end(m)": last_off + _DUMMY_LINK_M},
                    **{"elevation_begin(m)": float(el_end[-1]),
                       "elevation_end(m)": float(el_end[-1])},
                    **{"heading_begin(rad)": 0.0, "heading_end(rad)": 0.0},
                    direction=0, is_fwd=True,
                    **{"length(m)": _DUMMY_LINK_M, "speed(m/s)": float(sp[-1])},
                    is_siding=False)

    return pd.concat([pd.DataFrame([dummy_s]), ml, pd.DataFrame([dummy_e])],
                     ignore_index=True)


def _bwd_df(fwd):
    """Reverse forward DataFrame, add π to headings."""
    rev = fwd.iloc[::-1].reset_index(drop=True)
    rev["heading_end(rad)"]   = (rev["heading_begin(rad)"] + np.pi) % (2*np.pi)
    rev["heading_begin(rad)"] = np.roll(rev["heading_end(rad)"], 1)
    rev.loc[0, "heading_begin(rad)"] = rev.loc[0, "heading_end(rad)"]
    return pd.DataFrame({
        "beg_mp"            : rev["end_mp"].values,
        "end_mp"            : rev["beg_mp"].values,
        "offset_begin(m)"   : rev["offset_end(m)"].values,
        "offset_end(m)"     : rev["offset_begin(m)"].values,
        "elevation_begin(m)": rev["elevation_end(m)"].values,
        "elevation_end(m)"  : rev["elevation_begin(m)"].values,
        "heading_begin(rad)": rev["heading_begin(rad)"].values,
        "heading_end(rad)"  : rev["heading_end(rad)"].values,
        "direction"         : -1 * rev["direction"].values,
        "is_fwd"            : False,
        "length(m)"         : rev["length(m)"].values,
        "speed(m/s)"        : rev["speed(m/s)"].values,
        "is_siding"         : False,
    })


def _add_idx(df):
    n = len(df); idx = list(range(1, n+1)); df = df.copy()
    df["idx_curr"]     = idx
    df["idx_next"]     = [0 if i == n-1 else idx[i+1] for i in range(n)]
    df["idx_prev"]     = [0 if i == 0   else idx[i-1] for i in range(n)]
    df["idx_flip"]     = 0; df["idx_next_alt"] = 0; df["idx_prev_alt"] = 0
    return df


def _wire_flips(fwd, bwd):
    """Positional flip matching — no floating-point equality required."""
    fwd = fwd.copy(); fwd["siding_idx"] = 0
    bwd = bwd.copy(); bwd["siding_idx"] = 0
    combined = pd.concat([fwd, bwd], ignore_index=True)
    combined = _add_idx(combined)

    fwd_main = (combined[~combined["is_siding"] &  combined["is_fwd"]
                         & combined["beg_mp"].notna()]
                .sort_values("beg_mp"))
    bwd_main = (combined[~combined["is_siding"] & ~combined["is_fwd"]
                         & combined["end_mp"].notna()]
                .sort_values("end_mp"))

    if len(fwd_main) != len(bwd_main):
        raise ValueError(f"Mainline count mismatch: "
                         f"{len(fwd_main)} fwd vs {len(bwd_main)} bwd")

    for (fi, fr), (bi, br) in zip(fwd_main.iterrows(), bwd_main.iterrows()):
        combined.loc[fi, "idx_flip"] = int(br["idx_curr"])
        combined.loc[bi, "idx_flip"] = int(fr["idx_curr"])

    fwd_dum = combined[~combined["is_siding"] &  combined["is_fwd"]  & combined["beg_mp"].isna()]
    bwd_dum = combined[~combined["is_siding"] & ~combined["is_fwd"]  & combined["end_mp"].isna()]
    if len(fwd_dum) >= 2 and len(bwd_dum) >= 2:
        ff, fl = fwd_dum.iloc[0], fwd_dum.iloc[-1]
        bf, bl = bwd_dum.iloc[0], bwd_dum.iloc[-1]
        combined.loc[ff.name, "idx_flip"] = int(bl["idx_curr"])
        combined.loc[bl.name, "idx_flip"] = int(ff["idx_curr"])
        combined.loc[fl.name, "idx_flip"] = int(bf["idx_curr"])
        combined.loc[bf.name, "idx_flip"] = int(fl["idx_curr"])
        combined.loc[fl.name, "idx_next"] = 0
        combined.loc[bf.name, "idx_prev"] = 0
        combined.loc[bl.name, "idx_next"] = 0

    return combined


def _enforce_elevation_constraints(bidir: pd.DataFrame,
                                   max_grade: float = _MAX_GRADE_INTERNAL) -> pd.DataFrame:
    """
    Guarantee two invariants before writing to YAML:

    1. Continuity — at every idx_next boundary the shared node has one elevation:
           link_A.elevation_end  ==  link_B.elevation_begin
       Enforced by propagating A's rounded end-elevation to B's begin.

    2. Grade — every link satisfies:
           |elevation_end − elevation_begin| / length  <=  max_grade
       If violated, elevation_end is clamped and the clamped value is propagated
       to the next link's elevation_begin so invariant (1) stays intact.

    Both invariants are enforced in a single forward sweep.  The bidir DataFrame
    is ordered by idx_curr which follows the idx_next chain, so propagation is
    correct in one pass.
    """
    df       = bidir.copy()
    curr_map = {int(r["idx_curr"]): i for i, r in df.iterrows()}

    for i in df.index:
        lg   = round(float(df.at[i, "length(m)"]), 2)
        el_b = round(float(df.at[i, "elevation_begin(m)"]), 2)
        el_e = round(float(df.at[i, "elevation_end(m)"]), 2)

        # Clamp grade within the link
        if lg > 0:
            max_de = max_grade * lg
            de     = el_e - el_b
            if abs(de) > max_de:
                el_e = round(el_b + (max_de if de > 0 else -max_de), 2)
                df.at[i, "elevation_end(m)"] = el_e

        # Propagate end-elevation to next link's begin (continuity)
        nxt = int(df.at[i, "idx_next"])
        if nxt > 0 and nxt in curr_map:
            df.at[curr_map[nxt], "elevation_begin(m)"] = el_e

    return df


def _write_network_yaml(bidir, out_path,
                        max_grade: float = _MAX_GRADE,
                        max_curv:  float = _MAX_CURV_RAD_M):
    bidir  = _enforce_elevation_constraints(bidir, max_grade=max_grade)
    config = {
        "max_grade"                 : round(max_grade, 6),
        "max_curv_radians_per_meter": round(max_curv,  6),
        "max_heading_step_radians"  : _MAX_HEADING,
        "max_elev_step_meters"      : 0.0,
    }
    initial = {"idx_curr": 0, "idx_next": 0, "idx_next_alt": 0,
               "idx_prev": 0, "idx_prev_alt": 0, "idx_flip": 0,
               "elevs": [], "headings": [], "length": 0.0}
    segments = [initial]
    for _, row in bidir.iterrows():
        lg = round(float(row["length(m)"]), 2)
        segments.append({
            "idx_curr"    : int(row["idx_curr"]),
            "idx_next"    : int(row["idx_next"]),
            "idx_prev"    : int(row["idx_prev"]),
            "idx_next_alt": int(row["idx_next_alt"]),
            "idx_prev_alt": int(row["idx_prev_alt"]),
            "idx_flip"    : int(row["idx_flip"]),
            "elevs": [
                {"offset_meters": 0.0,
                 "elev_meters"  : round(float(row["elevation_begin(m)"]), 2)},
                {"offset_meters": lg,
                 "elev_meters"  : round(float(row["elevation_end(m)"]), 2)},
            ],
            "headings": [
                {"offset_meters"  : 0.0,
                 "heading_radians": round(float(row["heading_begin(rad)"]), 5)},
                {"offset_meters"  : lg,
                 "heading_radians": round(float(row["heading_end(rad)"]), 5)},
            ],
            "speed_set": {
                "speed_limits": [{
                    "offset_start_meters"    : 0.0,
                    "offset_end_meters"      : lg,
                    "speed_meters_per_second": round(float(row["speed(m/s)"]), 2),
                }],
                "is_head_end": False,
            },
            "length_meters": lg,
        })
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        yaml.dump([config, segments], f, sort_keys=False, explicit_start=True)
    print(f"    YAML      → {out_path}")


def _write_location_csv(bidir, corridor, out_dir):
    # corridor key is "{corridor_begin}+{corridor_end}"; split on '+' so that
    # county names containing '_' (the GEOID node suffix) stay intact as Location IDs
    parts     = corridor.split("+")
    start_loc = parts[0]; end_loc = parts[-1]
    non_sid   = bidir[~bidir["is_siding"]].sort_values("idx_curr").reset_index(drop=True)
    fwd       = non_sid[ non_sid["is_fwd"]]
    bwd       = non_sid[~non_sid["is_fwd"]]
    if len(fwd) < 2 or len(bwd) < 2:
        print("  WARNING: not enough segments for location.csv"); return
    cols  = ["Location ID", "Link Index", "Offset (m)", "Is Front End",
             "Grid Emissions Region", "Electricity Price Region",
             "Liquid Fuel Price Region"]
    fixed = (0, "FALSE", "MROWc", "TX", "TX")
    # Place BOTH the start and end locations on the outermost dummy links so a
    # departing train's tail hangs off a dead end (idx_prev == 0) instead of
    # extending into a real upstream link. Using the inner mainline links for
    # the end location (fwd.iloc[-2] / bwd.iloc[1]) makes the reverse-direction
    # (end -> start) departure fail in make_est_times with
    # "Offset in reverse direction smaller than first slice offset at idx: 0".
    rows  = [
        [start_loc, int(fwd.iloc[0] ["idx_curr"]), *fixed],
        [end_loc,   int(fwd.iloc[-1]["idx_curr"]), *fixed],
        [end_loc,   int(bwd.iloc[0] ["idx_curr"]), *fixed],
        [start_loc, int(bwd.iloc[-1]["idx_curr"]), *fixed],
    ]
    out_path = os.path.join(out_dir, "locations.csv")
    pd.DataFrame(rows, columns=cols).to_csv(out_path, index=False)
    print(f"    Locations → {out_path}")


def build_altrios_outputs(corridor_name, constrained_df, out_dir,
                          filter_mode="median"):
    """Generate Network.yaml + location.csv from constrained profile."""
    seg = _seg_df_from_profile(constrained_df)
    if seg.empty:
        print("  No valid segments — skipping YAML"); return pd.DataFrame()
    fwd   = _fwd_df(seg)
    bwd   = _bwd_df(fwd)
    bidir = _wire_flips(fwd, bwd)

    # baseline: derive limits from actual data (loose clip, actual max varies)
    # all other modes use the declared physical limits
    if filter_mode == "baseline":
        max_grade = float(constrained_df["grade"].abs().max())
        max_curv  = float(constrained_df["curvature_rad_per_m"].max())
    else:  # ground / median / median_sg
        max_grade = _MAX_GRADE
        max_curv  = _MAX_CURV_RAD_M

    _write_network_yaml(bidir, os.path.join(out_dir, "Network.yaml"),
                        max_grade=max_grade, max_curv=max_curv)
    _write_location_csv(bidir, corridor_name, out_dir)
    return bidir


# =============================================================================
# ── SIDING CAPACITY CHECK  ────────────────────────────────────────────────────
# =============================================================================

_SIDING_CAR_LENGTH_FT = 60.0
_SIDING_CAR_LENGTH_M  = _SIDING_CAR_LENGTH_FT * 0.3048   # 18.288 m per car


def check_siding_capacity(sidings_gdf: gpd.GeoDataFrame,
                           n_cars: int = 100,
                           car_length_ft: float = _SIDING_CAR_LENGTH_FT,
                           apply_filter: bool = False) -> gpd.GeoDataFrame:
    """
    Report sidings by whether they can hold n_cars × car_length_ft train consists.
    Connected siding segments are grouped before summing length.

    apply_filter : if True, drop siding segments whose component total < min length.
    Returns the (possibly filtered) sidings GeoDataFrame.
    """
    import networkx as nx

    min_m = n_cars * car_length_ft * 0.3048
    print(f"\n  Siding capacity check  "
          f"({n_cars} cars × {car_length_ft:.0f} ft = {min_m:.0f} m minimum):")

    if sidings_gdf.empty:
        print("    No sidings found.")
        return sidings_gdf

    # Build connectivity graph: edges between segments that share an endpoint
    G   = nx.Graph()
    G.add_nodes_from(sidings_gdf.index)
    eps = 1e-5
    coords = {i: (row.geometry.coords[0], row.geometry.coords[-1])
              for i, row in sidings_gdf.iterrows()}
    idx_list = list(sidings_gdf.index)
    for k, i in enumerate(idx_list):
        s_i, e_i = coords[i]
        for j in idx_list[k + 1:]:
            s_j, e_j = coords[j]
            if (abs(e_i[0] - s_j[0]) < eps and abs(e_i[1] - s_j[1]) < eps) or \
               (abs(e_i[0] - e_j[0]) < eps and abs(e_i[1] - e_j[1]) < eps) or \
               (abs(s_i[0] - s_j[0]) < eps and abs(s_i[1] - s_j[1]) < eps) or \
               (abs(s_i[0] - e_j[0]) < eps and abs(s_i[1] - e_j[1]) < eps):
                G.add_edge(i, j)

    drop_idx = set()
    components = sorted(nx.connected_components(G),
                        key=lambda c: -sum(sidings_gdf.at[i, "length_m"] for i in c))
    for comp in components:
        total_m = sum(sidings_gdf.at[i, "length_m"] for i in comp)
        ok      = total_m >= min_m
        print(f"    {len(comp):2d} seg  {total_m:7.0f} m — {'OK' if ok else 'SHORT'}")
        if apply_filter and not ok:
            drop_idx.update(comp)

    if apply_filter and drop_idx:
        n_dropped = len(drop_idx)
        sidings_gdf = sidings_gdf.drop(index=list(drop_idx)).copy()
        print(f"    Dropped {n_dropped} segments from short sidings.")

    return sidings_gdf


# =============================================================================
# ── FULL PROFILE PIPELINE (Stages 9 – 12 combined)  ──────────────────────────
# =============================================================================

def run_profile_pipeline(corridor_name, mainline_gdf, corridor_dir,
                         cache=None, filter_mode="median_sg"):
    """
    Phase B (Stages 9-12) for one corridor, written flat into corridor_dir/:
        profile.csv               raw 50 m elevation / grade / curvature samples
        constrained_profile.csv   smoothed + physically-clipped profile
        railway_vert_graph.png    speed / grade / elevation vs distance
        Network.yaml              ALTRIOS network
        locations.csv             ALTRIOS O-D locations

    filter_mode : "baseline" | "ground" | "median" | "median_sg"
        baseline   → raw EPQS, loose grade clip (_MAX_GRADE_BASELINE)
        ground     → raw EPQS, strict grade clip (_MAX_GRADE_INTERNAL)
        median     → EPQS + median filter, strict clip
        median_sg  → EPQS + median + Savitzky-Golay filter, strict clip
    """
    if filter_mode not in _ALL_FILTER_MODES:
        raise ValueError(f"Unknown filter mode {filter_mode!r}. "
                         f"Valid: {_ALL_FILTER_MODES}")

    if cache is None:
        cache_dir = os.path.join(corridor_dir, "caches")
        os.makedirs(cache_dir, exist_ok=True)
        cache = ElevationCache(db_path=os.path.join(cache_dir, "elevation_cache.sqlite"))

    # ── Stage 9: elevation profile ────────────────────────────────────────────
    print(f"\n[9] Elevation profile ({corridor_name}) …")
    profile_df = build_elevation_profile(mainline_gdf, cache)
    profile_csv = os.path.join(corridor_dir, "profile.csv")
    profile_df.to_csv(profile_csv)
    print(f"    Profile CSV → {profile_csv}  ({len(profile_df)} rows)")

    # Raw grade from unsmoothed elevation (debug overlay in the vertical profile)
    _ml_raw = (profile_df[profile_df["segment_type"].isin(["mainline", "connector"])]
               .sort_values("cumulative_dist_m").copy())
    _d_raw  = _ml_raw["cumulative_dist_m"].values
    _e_raw  = _ml_raw["elevation_m"].values
    _g_raw  = np.zeros(len(_e_raw))
    for _i in range(1, len(_e_raw)):
        _dd = _d_raw[_i] - _d_raw[_i - 1]
        if _dd > 0 and not (np.isnan(_e_raw[_i]) or np.isnan(_e_raw[_i - 1])):
            _g_raw[_i] = (_e_raw[_i] - _e_raw[_i - 1]) / _dd

    # ── Stage 10: smooth & constrain ──────────────────────────────────────────
    print(f"\n[10] Smooth & constrain  [{filter_mode}] …")
    constrained = smooth_and_constrain(profile_df, filter_mode=filter_mode)
    c_csv = os.path.join(corridor_dir, "constrained_profile.csv")
    constrained.to_csv(c_csv, index=False)
    n_g = int((constrained["grade"].abs() >= _MAX_GRADE_INTERNAL * 0.99).sum())
    n_c = int((constrained["curvature_rad_per_m"] >= _MAX_CURV_RAD_M_INTERNAL * 0.99).sum())
    print(f"    {len(constrained)} pts  "
          f"dist 0–{constrained['distance_m'].max()/1000:.1f} km  "
          f"elev {constrained['elevation_m'].min():.0f}–"
          f"{constrained['elevation_m'].max():.0f} m")
    print(f"    grade clipped: {n_g} pts  |  curv clipped: {n_c} pts")
    print(f"    Constrained CSV → {c_csv}")

    # ── Stage 11: vertical profile plot ───────────────────────────────────────
    print(f"\n[11] Profile visualisation  [{filter_mode}] …")
    plot_profile_3row(
        constrained,
        f"{corridor_name}  [{filter_mode}]",
        os.path.join(corridor_dir, "railway_vert_graph.png"),
        raw_grade=_g_raw,
    )

    # ── Stage 12: ALTRIOS Network.yaml + locations.csv ────────────────────────
    print(f"\n[12] ALTRIOS Network.yaml + locations.csv  [{filter_mode}] …")
    build_altrios_outputs(corridor_name, constrained, corridor_dir,
                          filter_mode=filter_mode)


# =============================================================================
# ── PHASE C: SIDING CONNECTIVITY (mandatory — runs at the end of run_corridor) ─
# =============================================================================
# After Stage 12 writes Network.yaml + locations.csv, every siding in the
# corridor geopackage is wired into the network so trains can actually enter and
# leave it:
#   1. Project each siding's endpoints onto the mainline → cumulative distances.
#   2. Map those distances to forward-chain YAML link indices (entry / exit).
#   3. Discretise the siding into ~50 m links and append forward + reverse links.
#   4. Set idx_next_alt / idx_prev_alt switches on the mainline links so the
#      siding is reachable in both directions, then rewrite Network.yaml.
# fix_connections() rewrites Network.yaml in place and is idempotent (already-
# wired sidings are skipped).  visualize_siding_connectivity() renders the result
# with the entry→exit link indices labelled on each siding.

import argparse

import fiona
import altrios as alt


GISDATA_ROOT = Path(OUTPUT_DIR)   # corridors live in OUTPUT_DIR/{corridor}+gis/
SIDING_SEG_LEN = 50.0   # meters per discretised siding link


# ---------------------------------------------------------------------------
# Helpers shared by diagnose / visualize / fix
# ---------------------------------------------------------------------------

def _build_forward_cum_table(network_yaml: Path):
    """Return list of (cum_start_m, cum_end_m, link_idx, link_dict) for the forward chain."""
    n = alt.Network.from_file(str(network_yaml))
    links = n.to_pydict()[1]
    link_by_idx = {lk["idx_curr"]: lk for lk in links}

    cum, table = 0.0, []
    idx = 1
    while idx != 0:
        lk = link_by_idx[idx]
        length = lk["length_meters"]
        table.append((cum, cum + length, idx, lk))
        cum += length
        idx = lk["idx_next"]
    return table


def _find_link_at_distance(cum_table, dist_m):
    for entry in cum_table:
        if entry[0] <= dist_m < entry[1]:
            return entry
    return cum_table[-1]


def _project_siding(sid_geom, ml):
    """
    Project siding endpoint coords onto the mainline.

    Returns (cum_entry, cum_exit, gap_entry_m, gap_exit_m, geom_aligned)
    where geom_aligned is the siding geometry oriented so that its start is
    at the entry (lower cumulative) end.
    """
    coords = list(sid_geom.coords)
    pt_a = Point(coords[0][0],  coords[0][1])
    pt_b = Point(coords[-1][0], coords[-1][1])

    ml = ml.copy()
    ml["d_a"] = ml.geometry.distance(pt_a)
    ml["d_b"] = ml.geometry.distance(pt_b)
    seg_a = ml.loc[ml["d_a"].idxmin()]
    seg_b = ml.loc[ml["d_b"].idxmin()]

    def proj_cum(seg_row, pt, dist_col):
        frac = seg_row.geometry.project(pt, normalized=True)
        return seg_row.cum_start + frac * seg_row.length_m, seg_row[dist_col]

    cum_a, gap_a = proj_cum(seg_a, pt_a, "d_a")
    cum_b, gap_b = proj_cum(seg_b, pt_b, "d_b")

    # entry = lower cumulative distance
    if cum_a <= cum_b:
        return cum_a, cum_b, gap_a, gap_b, sid_geom
    else:
        from shapely.geometry import LineString
        return cum_b, cum_a, gap_b, gap_a, LineString(list(reversed(coords)))


def _mainline_speed(link):
    limits = link.get("speed_set", {}).get("speed_limits", [])
    return limits[0]["speed_meters_per_second"] if limits else 17.88


def _discretize(geom, seg_len=SIDING_SEG_LEN):
    """Return list of (p_start, p_end, length_m) for segments of ~seg_len."""
    total = geom.length
    n     = max(1, round(total / seg_len))
    pts   = [geom.interpolate(i / n, normalized=True) for i in range(n + 1)]
    return [(pts[i], pts[i + 1], pts[i].distance(pts[i + 1])) for i in range(n)]


def _make_link(idx_curr, idx_flip, idx_next, idx_prev,
               idx_next_alt, idx_prev_alt,
               length_m, elev_s, elev_e, heading, speed_mps):
    return {
        "idx_curr":     idx_curr,
        "idx_flip":     idx_flip,
        "idx_next":     idx_next,
        "idx_next_alt": idx_next_alt,
        "idx_prev":     idx_prev,
        "idx_prev_alt": idx_prev_alt,
        "osm_id":       None,
        "length_meters": length_m,
        "elevs": [
            {"offset_meters": 0.0,       "elev_meters": elev_s},
            {"offset_meters": length_m,  "elev_meters": elev_e},
        ],
        "headings": [
            {"offset_meters": 0.0,      "heading_radians": heading, "lat": None, "lon": None},
            {"offset_meters": length_m, "heading_radians": heading, "lat": None, "lon": None},
        ],
        "speed_sets": {},
        "speed_set": {
            "speed_limits": [{
                "offset_start_meters":      0.0,
                "offset_end_meters":        length_m,
                "speed_meters_per_second":  speed_mps,
            }],
            "speed_params":  [],
            "is_head_end":   False,
        },
        "cat_power_limits":  [],
        "link_idxs_lockout": [],
    }


# ---------------------------------------------------------------------------
# Shared data loader
# ---------------------------------------------------------------------------

def _load_corridor(corridor, base_dir=GISDATA_ROOT):
    cdir      = Path(base_dir) / f"{corridor}+gis"
    gpkg_path = cdir / f"{corridor}_railway_graph.gpkg"
    yaml_path = cdir / "Network.yaml"

    # Network.yaml + locations.csv are mandatory inputs to the siding fix.
    loc_csv = cdir / "locations.csv"
    for p in (gpkg_path, yaml_path, loc_csv):
        if not p.exists():
            raise FileNotFoundError(
                f"Required Phase B output not found: {p}. "
                f"Run the build pipeline (Stages 1-12) before the siding fix.")

    layers = fiona.listlayers(str(gpkg_path))
    if "sidings" not in layers or "corridor_mainline" not in layers:
        raise ValueError(f"geopackage missing required layers. Found: {layers}")

    ml = (gpd.read_file(str(gpkg_path), layer="corridor_mainline")
          .to_crs("ESRI:102009")
          .sort_values("path_order")
          .reset_index(drop=True))
    ml["cum_start"] = ml["length_m"].cumsum().shift(fill_value=0)
    ml["cum_end"]   = ml["length_m"].cumsum()

    sidings   = gpd.read_file(str(gpkg_path), layer="sidings").to_crs("ESRI:102009")
    cum_table = _build_forward_cum_table(yaml_path)

    return gpkg_path, yaml_path, ml, sidings, cum_table


# ---------------------------------------------------------------------------
# Visualize — siding connectivity with entry/exit link indices
# ---------------------------------------------------------------------------

def visualize_siding_connectivity(corridor: str, base_dir=GISDATA_ROOT,
                                  out_png: Path = None):
    """Render the mainline + sidings, colour-coded by connectivity status, with
    the entry→exit YAML link indices labelled on each siding."""
    import matplotlib.pyplot as plt
    import matplotlib.patches as mpatches

    gpkg_path, yaml_path, ml, sidings, cum_table = _load_corridor(corridor, base_dir)

    if out_png is None:
        out_png = yaml_path.parent / "siding_connectivity.png"

    fig, ax = plt.subplots(figsize=(18, 6))

    # Mainline
    ml.plot(ax=ax, color="steelblue", linewidth=2, zorder=2)

    # Mark mainline entry/exit projected points and colour each siding
    status_colour = {"ok": "green", "missing_alt": "red", "same_link": "orange"}

    for _, sid in sidings.iterrows():
        cum_entry, cum_exit, gap_entry, gap_exit, geom_aligned = _project_siding(
            sid.geometry, ml)

        yaml_entry = _find_link_at_distance(cum_table, cum_entry)
        yaml_exit  = _find_link_at_distance(cum_table, cum_exit)
        entry_lk   = yaml_entry[3]
        exit_lk    = yaml_exit[3]

        if yaml_entry[2] == yaml_exit[2]:
            colour = status_colour["same_link"]
        elif entry_lk["idx_next_alt"] != 0 and exit_lk["idx_prev_alt"] != 0:
            colour = status_colour["ok"]
        else:
            colour = status_colour["missing_alt"]

        sid_gs = gpd.GeoSeries([sid.geometry], crs="ESRI:102009")
        sid_gs.plot(ax=ax, color=colour, linewidth=2, zorder=3)

        # Label the siding with its entry→exit YAML link indices at its midpoint
        midpt = sid.geometry.interpolate(0.5, normalized=True)
        ax.annotate(f"{yaml_entry[2]}→{yaml_exit[2]}", (midpt.x, midpt.y),
                    fontsize=7, color=colour, fontweight="bold",
                    xytext=(3, 3), textcoords="offset points", zorder=5)

        # Entry/exit projected dots on mainline
        for cum_m in (cum_entry, cum_exit):
            seg_rows = ml[(ml["cum_start"] <= cum_m) & (ml["cum_end"] >= cum_m)]
            if not seg_rows.empty:
                seg_row = seg_rows.iloc[0]
                frac = (cum_m - seg_row["cum_start"]) / seg_row["length_m"] if seg_row["length_m"] > 0 else 0
                pt = seg_row.geometry.interpolate(frac, normalized=True)
                ax.plot(pt.x, pt.y, "k.", markersize=5, zorder=4)

    legend_patches = [
        mpatches.Patch(color="steelblue", label="Mainline"),
        mpatches.Patch(color="green",     label="Siding connected (entry/exit switches wired)"),
        mpatches.Patch(color="red",       label="Siding missing alt connection"),
        mpatches.Patch(color="orange",    label="Siding in same link (too coarse)"),
    ]
    ax.legend(handles=legend_patches, loc="upper right", fontsize=9)
    ax.set_title(f"{corridor} — siding connectivity (entry→exit link idx)", fontsize=13)
    ax.set_xlabel("Easting (m, ESRI:102009)")
    ax.set_ylabel("Northing (m, ESRI:102009)")
    ax.set_aspect("equal")

    plt.tight_layout()
    fig.savefig(str(out_png), dpi=150)
    plt.close(fig)
    print(f"    Siding connectivity map → {out_png}")


# ---------------------------------------------------------------------------
# Fix — wire every siding into Network.yaml (rewrites the file in place)
# ---------------------------------------------------------------------------

def fix_connections(corridor: str, base_dir=GISDATA_ROOT, out_yaml: Path = None):
    """Wire each siding into Network.yaml so it is reachable in both directions.

    Rewrites Network.yaml in place by default (idempotent — already-wired sidings
    are skipped).  Returns the number of sidings newly fixed.
    """
    gpkg_path, yaml_path, ml, sidings, cum_table = _load_corridor(corridor, base_dir)

    if out_yaml is None:
        out_yaml = yaml_path            # rewrite Network.yaml in place

    # Load network into a mutable dict
    net           = alt.Network.from_file(str(yaml_path))
    net_pydict    = net.to_pydict()          # [meta_dict, [link_dict, ...]]
    links_list    = net_pydict[1]
    link_by_idx   = {lk["idx_curr"]: lk for lk in links_list}
    max_idx       = max(lk["idx_curr"] for lk in links_list)

    new_links = []
    n_fixed   = 0

    for _, sid in sidings.iterrows():
        cum_entry, cum_exit, _, _, geom_aligned = _project_siding(sid.geometry, ml)

        yaml_entry = _find_link_at_distance(cum_table, cum_entry)
        yaml_exit  = _find_link_at_distance(cum_table, cum_exit)
        entry_lk   = yaml_entry[3]
        exit_lk    = yaml_exit[3]
        entry_ml_idx = yaml_entry[2]
        exit_ml_idx  = yaml_exit[2]

        if yaml_entry[2] == yaml_exit[2]:
            print(f"SKIP siding {sid.osm_id}: both endpoints in same link {yaml_entry[2]} "
                  f"(rebuild with finer granularity)")
            continue

        if entry_lk["idx_next"] == exit_ml_idx or exit_lk["idx_prev"] == entry_ml_idx:
            print(f"SKIP siding {sid.osm_id}: entry link {entry_ml_idx} and exit link "
                  f"{exit_ml_idx} are consecutive — switches would be coincident. "
                  f"Siding likely too short (~{sid.length_m:.0f}m) relative to link granularity.")
            continue

        if entry_lk["idx_next_alt"] != 0 and exit_lk["idx_prev_alt"] != 0:
            print(f"OK   siding {sid.osm_id}: already connected")
            continue

        segments = _discretize(geom_aligned)
        n_segs   = len(segments)
        speed    = _mainline_speed(entry_lk)

        entry_flip_idx = link_by_idx[entry_ml_idx]["idx_flip"]
        exit_flip_idx  = link_by_idx[exit_ml_idx]["idx_flip"]
        entry_flip_lk  = link_by_idx[entry_flip_idx]
        exit_flip_lk   = link_by_idx[exit_flip_idx]

        # Boundary elevation & heading from mainline link endpoints so that the
        # siding's first/last link exactly matches the switch connection point.
        fwd_elev_start = entry_lk["elevs"][-1]["elev_meters"]
        fwd_elev_end   = exit_lk["elevs"][0]["elev_meters"]
        fwd_head       = entry_lk["headings"][-1]["heading_radians"]
        rev_elev_start = exit_flip_lk["elevs"][-1]["elev_meters"]
        rev_elev_end   = entry_flip_lk["elevs"][0]["elev_meters"]
        rev_head       = exit_flip_lk["headings"][-1]["heading_radians"]

        fwd_start  = max_idx + 1
        rev_start  = max_idx + n_segs + 1
        max_idx   += 2 * n_segs
        fwd_idxs   = list(range(fwd_start, fwd_start + n_segs))
        rev_idxs   = list(range(rev_start, rev_start + n_segs))

        # --- Forward links: fwd_idxs[0] (entry) … fwd_idxs[n_segs-1] (exit) ---
        # Use mainline heading throughout (sidings run roughly parallel) and
        # interpolate elevation linearly so adjacent link boundaries match exactly.
        for i in range(n_segs):
            seg_len = segments[i][2]
            frac_s  = i / n_segs
            frac_e  = (i + 1) / n_segs
            elev_s  = fwd_elev_start + frac_s * (fwd_elev_end - fwd_elev_start)
            elev_e  = fwd_elev_start + frac_e * (fwd_elev_end - fwd_elev_start)

            idx_next = fwd_idxs[i + 1] if i < n_segs - 1 else exit_ml_idx
            idx_prev = fwd_idxs[i - 1] if i > 0 else entry_ml_idx
            idx_flip = rev_idxs[n_segs - 1 - i]

            new_links.append(_make_link(
                fwd_idxs[i], idx_flip, idx_next, idx_prev, 0, 0,
                seg_len, elev_s, elev_e, fwd_head, speed,
            ))

        # --- Reverse links: rev_idxs[0] (exit side) … rev_idxs[n_segs-1] (entry side) ---
        for i in range(n_segs):
            fwd_i   = n_segs - 1 - i
            seg_len = segments[fwd_i][2]
            frac_s  = i / n_segs
            frac_e  = (i + 1) / n_segs
            elev_s  = rev_elev_start + frac_s * (rev_elev_end - rev_elev_start)
            elev_e  = rev_elev_start + frac_e * (rev_elev_end - rev_elev_start)

            idx_next = rev_idxs[i + 1] if i < n_segs - 1 else entry_flip_idx
            idx_prev = rev_idxs[i - 1] if i > 0 else exit_flip_idx
            idx_flip = fwd_idxs[fwd_i]

            new_links.append(_make_link(
                rev_idxs[i], idx_flip, idx_next, idx_prev, 0, 0,
                seg_len, elev_s, elev_e, rev_head, speed,
            ))

        # --- Wire mainline connections ---
        link_by_idx[entry_ml_idx]["idx_next_alt"]   = fwd_idxs[0]
        link_by_idx[exit_ml_idx]["idx_prev_alt"]    = fwd_idxs[n_segs - 1]
        link_by_idx[exit_flip_idx]["idx_next_alt"]  = rev_idxs[0]
        link_by_idx[entry_flip_idx]["idx_prev_alt"] = rev_idxs[n_segs - 1]

        n_fixed += 1
        print(f"FIXED siding {sid.osm_id}: {2*n_segs} new links, "
              f"mainline entry={entry_ml_idx} exit={exit_ml_idx}")

    # --- Reassemble and save ---
    all_links = list(link_by_idx.values()) + new_links
    all_links.sort(key=lambda lk: lk["idx_curr"])

    net2 = alt.Network.from_pydict([net_pydict[0], all_links])
    net2.to_file(str(out_yaml))
    print(f"    Sidings wired: {n_fixed} fixed, {len(new_links)} new links → {out_yaml}")
    return n_fixed



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="GIS → ALTRIOS network builder")
    parser.add_argument("--corridor", default=None,
                        help="Build only this corridor key, e.g. Galveston_Rosenburg"
                             "(default: build every is_run==1 row in od_pairs.csv)")
    parser.add_argument("--filter-mode", default="median_sg",
                        choices=_ALL_FILTER_MODES,
                        help="Elevation-profile smoothing mode (default: median_sg)")
    args = parser.parse_args()

    if args.corridor:
        run_corridor(args.corridor, filter_mode=args.filter_mode)
    else:
        run_all_corridors(filter_mode=args.filter_mode)