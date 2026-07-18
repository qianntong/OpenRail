import { useEffect, useRef } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";

export type MapLayerVisibility = {
  states: boolean;
  counties: boolean;
  railways: boolean;
  pilotCorridor: boolean;
};

export type SelectedMapPoint = {
  role: "origin" | "destination";
  lon: number;
  lat: number;
  name: string;
  ownership: string;
  osmId: string;
};

export type PickedRailPoint = Omit<SelectedMapPoint, "role">;

type MapViewProps = {
  layerVisibility: MapLayerVisibility;
  selectedPilotRouteRank: number;
  selectedPoints: Partial<Record<SelectedMapPoint["role"], SelectedMapPoint>>;
  onSelectRailPoint: (point: PickedRailPoint) => void;
};

const STATE_LAYER_IDS = ["state-fill", "state-borders", "state-labels"];
const COUNTY_LAYER_IDS = ["county-borders"];
const RAILWAY_LAYER_IDS = ["railway-casing", "railway-lines"];
const PILOT_CORRIDOR_LAYER_IDS = [
  "pilot-corridor-candidates",
  "pilot-corridor-selected-casing",
  "pilot-corridor-selected",
  "pilot-corridor-points",
];

const LAYER_GROUPS: Record<keyof MapLayerVisibility, string[]> = {
  states: STATE_LAYER_IDS,
  counties: COUNTY_LAYER_IDS,
  railways: RAILWAY_LAYER_IDS,
  pilotCorridor: PILOT_CORRIDOR_LAYER_IDS,
};

const mapDataUrl = (filename: string) => `${import.meta.env.BASE_URL}${filename}`;

const RAIL_OWNERSHIP_COLORS = [
  "match",
  ["get", "ownership"],
  "BNSF",
  "#f97316",
  "Union Pacific",
  "#facc15",
  "CPKC / KCS",
  "#ef4444",
  "Amtrak",
  "#2563eb",
  "DART",
  "#22c55e",
  "North Texas Passenger",
  "#0ea5e9",
  "Fort Worth & Western",
  "#a855f7",
  "#94a3b8",
];

function escapeHtml(value: unknown) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function applyLayerVisibility(
  map: maplibregl.Map,
  layerVisibility: MapLayerVisibility,
) {
  Object.entries(LAYER_GROUPS).forEach(([group, layerIds]) => {
    const visibility =
      layerVisibility[group as keyof MapLayerVisibility] ? "visible" : "none";

    layerIds.forEach((layerId) => {
      if (map.getLayer(layerId)) {
        map.setLayoutProperty(layerId, "visibility", visibility);
      }
    });
  });
}

function applyPilotRouteRank(map: maplibregl.Map, rank: number) {
  const lineFilter: maplibregl.FilterSpecification = [
    "==",
    ["geometry-type"],
    "LineString",
  ];
  const candidateFilter: maplibregl.FilterSpecification = [
    "all",
    lineFilter,
    ["!=", ["get", "rank"], rank],
  ];
  const selectedFilter: maplibregl.FilterSpecification = [
    "all",
    lineFilter,
    ["==", ["get", "rank"], rank],
  ];

  if (map.getLayer("pilot-corridor-candidates")) {
    map.setFilter("pilot-corridor-candidates", candidateFilter);
  }
  if (map.getLayer("pilot-corridor-selected-casing")) {
    map.setFilter("pilot-corridor-selected-casing", selectedFilter);
  }
  if (map.getLayer("pilot-corridor-selected")) {
    map.setFilter("pilot-corridor-selected", selectedFilter);
  }
}

function MapView({
  layerVisibility,
  onSelectRailPoint,
  selectedPilotRouteRank,
  selectedPoints,
}: MapViewProps) {
  const mapContainer = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const markersRef = useRef<maplibregl.Marker[]>([]);
  const layerVisibilityRef = useRef(layerVisibility);
  const onSelectRailPointRef = useRef(onSelectRailPoint);
  const selectedPilotRouteRankRef = useRef(selectedPilotRouteRank);

  useEffect(() => {
    layerVisibilityRef.current = layerVisibility;
  }, [layerVisibility]);

  useEffect(() => {
    onSelectRailPointRef.current = onSelectRailPoint;
  }, [onSelectRailPoint]);

  useEffect(() => {
    selectedPilotRouteRankRef.current = selectedPilotRouteRank;
  }, [selectedPilotRouteRank]);

  useEffect(() => {
    if (!mapContainer.current || mapRef.current) return;

    mapRef.current = new maplibregl.Map({
      container: mapContainer.current,
      style: {
        version: 8,
        glyphs: "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf",
        sources: {
          osm: {
            type: "raster",
            tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
            tileSize: 256,
            attribution:
              '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
          },
          states: {
            type: "geojson",
            data: mapDataUrl("data/us-states.geojson"),
          },
          counties: {
            type: "geojson",
            data: mapDataUrl("data/us-counties.geojson"),
          },
          railways: {
            type: "geojson",
            data: mapDataUrl("data/us-south-railways.geojson"),
          },
          pilotCorridor: {
            type: "geojson",
            data: mapDataUrl("data/amarillo-fort-worth-bnsf-corridor.geojson"),
          },
        },
        layers: [
          {
            id: "osm",
            type: "raster",
            source: "osm",
          },
          {
            id: "state-fill",
            type: "fill",
            source: "states",
            paint: {
              "fill-color": "#0f766e",
              "fill-opacity": 0.14,
            },
          },
          {
            id: "state-borders",
            type: "line",
            source: "states",
            paint: {
              "line-color": "#0f766e",
              "line-opacity": 0.82,
              "line-width": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                1.1,
                8,
                2.1,
              ],
            },
          },
          {
            id: "county-borders",
            type: "line",
            source: "counties",
            minzoom: 5,
            paint: {
              "line-color": "#475569",
              "line-opacity": [
                "interpolate",
                ["linear"],
                ["zoom"],
                5,
                0.22,
                8,
                0.55,
              ],
              "line-width": [
                "interpolate",
                ["linear"],
                ["zoom"],
                5,
                0.35,
                9,
                0.85,
              ],
            },
          },
          {
            id: "state-labels",
            type: "symbol",
            source: "states",
            minzoom: 4,
            layout: {
              "text-field": ["coalesce", ["get", "postal"], ["get", "name"]],
              "text-font": ["Open Sans Semibold", "Arial Unicode MS Bold"],
              "text-size": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                10,
                7,
                13,
              ],
              "text-transform": "uppercase",
            },
            paint: {
              "text-color": "#0f172a",
              "text-halo-color": "#f8fafc",
              "text-halo-width": 1.2,
            },
          },
          {
            id: "railway-casing",
            type: "line",
            source: "railways",
            minzoom: 4,
            paint: {
              "line-color": "#020617",
              "line-opacity": 0.64,
              "line-width": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                1.2,
                8,
                2.6,
                12,
                5,
              ],
            },
          },
          {
            id: "railway-lines",
            type: "line",
            source: "railways",
            minzoom: 4,
            paint: {
              "line-color": RAIL_OWNERSHIP_COLORS,
              "line-opacity": [
                "match",
                ["get", "railway"],
                "disused",
                0.54,
                "abandoned",
                0.38,
                0.88,
              ],
              "line-width": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                0.55,
                8,
                1.25,
                12,
                3.2,
              ],
            },
          },
          {
            id: "pilot-corridor-candidates",
            type: "line",
            source: "pilotCorridor",
            filter: [
              "all",
              ["==", ["geometry-type"], "LineString"],
              ["!=", ["get", "rank"], selectedPilotRouteRankRef.current],
            ],
            paint: {
              "line-color": "#2563eb",
              "line-opacity": 0.42,
              "line-width": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                1.2,
                8,
                2.4,
                12,
                4.2,
              ],
            },
          },
          {
            id: "pilot-corridor-selected-casing",
            type: "line",
            source: "pilotCorridor",
            filter: [
              "all",
              ["==", ["geometry-type"], "LineString"],
              ["==", ["get", "rank"], selectedPilotRouteRankRef.current],
            ],
            paint: {
              "line-color": "#111827",
              "line-opacity": 0.88,
              "line-width": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                3.4,
                8,
                5.5,
                12,
                8.2,
              ],
            },
          },
          {
            id: "pilot-corridor-selected",
            type: "line",
            source: "pilotCorridor",
            filter: [
              "all",
              ["==", ["geometry-type"], "LineString"],
              ["==", ["get", "rank"], selectedPilotRouteRankRef.current],
            ],
            paint: {
              "line-color": "#dc2626",
              "line-opacity": 0.96,
              "line-width": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                1.9,
                8,
                3.4,
                12,
                5.2,
              ],
            },
          },
          {
            id: "pilot-corridor-points",
            type: "circle",
            source: "pilotCorridor",
            filter: ["==", ["geometry-type"], "Point"],
            paint: {
              "circle-color": [
                "match",
                ["get", "role"],
                "input_origin",
                "#7c3aed",
                "input_destination",
                "#7c3aed",
                "snapped_origin",
                "#16a34a",
                "snapped_destination",
                "#16a34a",
                "#0f172a",
              ],
              "circle-radius": [
                "interpolate",
                ["linear"],
                ["zoom"],
                4,
                4,
                8,
                7,
              ],
              "circle-stroke-color": "#ffffff",
              "circle-stroke-width": 1.6,
            },
          },
        ],
      } as maplibregl.StyleSpecification,
      center: [-99.6, 34.0],
      zoom: 5.25,
    });

    const map = mapRef.current;

    map.addControl(new maplibregl.NavigationControl(), "top-right");

    map.on("load", () => {
      applyLayerVisibility(map, layerVisibilityRef.current);
      applyPilotRouteRank(map, selectedPilotRouteRankRef.current);

      map.on("mouseenter", "railway-lines", () => {
        map.getCanvas().style.cursor = "pointer";
      });

      map.on("mouseleave", "railway-lines", () => {
        map.getCanvas().style.cursor = "";
      });

      map.on("click", "railway-lines", (event) => {
        const feature = event.features?.[0];
        if (!feature) return;

        const props = feature.properties ?? {};
        const name = props.name ? escapeHtml(props.name) : "Unnamed segment";
        const railway = escapeHtml(props.railway ?? "rail");
        const osmId = escapeHtml(props.osm_id ?? "n/a");
        const ownership = escapeHtml(props.ownership ?? "Other / Unknown");

        onSelectRailPointRef.current({
          lat: event.lngLat.lat,
          lon: event.lngLat.lng,
          name: String(props.name || "Unnamed segment"),
          osmId: String(props.osm_id || "n/a"),
          ownership: String(props.ownership || "Other / Unknown"),
        });

        new maplibregl.Popup({ closeButton: true, closeOnClick: true })
          .setLngLat(event.lngLat)
          .setHTML(
            `<strong>${name}</strong><dl><dt>Railway</dt><dd>${railway}</dd><dt>Ownership</dt><dd>${ownership}</dd><dt>OSM ID</dt><dd>${osmId}</dd></dl>`,
          )
          .addTo(map);
      });

      map.on("mouseenter", "pilot-corridor-selected", () => {
        map.getCanvas().style.cursor = "pointer";
      });

      map.on("mouseleave", "pilot-corridor-selected", () => {
        map.getCanvas().style.cursor = "";
      });

      map.on("click", "pilot-corridor-selected", (event) => {
        const feature = event.features?.[0];
        if (!feature) return;

        const props = feature.properties ?? {};
        const distanceMi = escapeHtml(props.distance_mi ?? "n/a");
        const subdivisions = escapeHtml(props.subdivisions ?? "BNSF corridor");

        new maplibregl.Popup({ closeButton: true, closeOnClick: true })
          .setLngLat(event.lngLat)
          .setHTML(
            `<strong>Amarillo to Fort Worth BNSF</strong><dl><dt>Distance</dt><dd>${distanceMi} mi</dd><dt>Subdivisions</dt><dd>${subdivisions}</dd></dl>`,
          )
          .addTo(map);
      });
    });

    return () => {
      mapRef.current?.remove();
      mapRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    if (map.isStyleLoaded()) {
      applyLayerVisibility(map, layerVisibility);
      return;
    }

    map.once("load", () => {
      applyLayerVisibility(map, layerVisibility);
    });
  }, [layerVisibility]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    if (map.isStyleLoaded()) {
      applyPilotRouteRank(map, selectedPilotRouteRank);
      return;
    }

    map.once("load", () => {
      applyPilotRouteRank(map, selectedPilotRouteRank);
    });
  }, [selectedPilotRouteRank]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    markersRef.current.forEach((marker) => marker.remove());
    markersRef.current = [];

    Object.values(selectedPoints).forEach((point) => {
      if (!point) return;

      const color = point.role === "origin" ? "#7c3aed" : "#16a34a";
      const marker = new maplibregl.Marker({ color })
        .setLngLat([point.lon, point.lat])
        .setPopup(
          new maplibregl.Popup({ closeButton: true }).setHTML(
            `<strong>${point.role === "origin" ? "Origin" : "Destination"}</strong><dl><dt>Ownership</dt><dd>${escapeHtml(point.ownership)}</dd><dt>Segment</dt><dd>${escapeHtml(point.name)}</dd></dl>`,
          ),
        )
        .addTo(map);

      markersRef.current.push(marker);
    });

    return () => {
      markersRef.current.forEach((marker) => marker.remove());
      markersRef.current = [];
    };
  }, [selectedPoints]);

  return <div className="map-container" ref={mapContainer} />;
}

export default MapView;
