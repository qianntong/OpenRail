import "./App.css";
import { useEffect, useState } from "react";
import MapView, {
  type MapLayerVisibility,
  type PickedRailPoint,
  type SelectedMapPoint,
} from "./components/MapView";

type RouteCandidate = {
  rank: number;
  distanceMi: number;
  distanceM: number;
  cost: number;
  subdivisions: string;
};

const layerControls: Array<{
  id: keyof MapLayerVisibility;
  label: string;
  detail: string;
  color: string;
}> = [
  {
    id: "states",
    label: "State polygons",
    detail: "Natural Earth admin-1 state boundaries",
    color: "#0f766e",
  },
  {
    id: "counties",
    label: "County boundaries",
    detail: "US Census county polygons, simplified for display",
    color: "#64748b",
  },
  {
    id: "railways",
    label: "Southern railways",
    detail: "OSM railway lines from the local GeoPackage",
    color: "#f59e0b",
  },
  {
    id: "pilotCorridor",
    label: "Pilot corridor",
    detail: "Amarillo to Fort Worth BNSF k-shortest route preview",
    color: "#dc2626",
  },
];

const ownershipLegend = [
  ["BNSF", "#f97316"],
  ["Union Pacific", "#facc15"],
  ["CPKC / KCS", "#ef4444"],
  ["Amtrak", "#2563eb"],
  ["Passenger", "#0ea5e9"],
  ["Other", "#94a3b8"],
];

function App() {
  const [layerVisibility, setLayerVisibility] = useState<MapLayerVisibility>({
    states: true,
    counties: true,
    railways: true,
    pilotCorridor: true,
  });
  const [selectedPoints, setSelectedPoints] = useState<
    Partial<Record<SelectedMapPoint["role"], SelectedMapPoint>>
  >({});
  const [routeCandidates, setRouteCandidates] = useState<RouteCandidate[]>([]);
  const [selectedPilotRouteRank, setSelectedPilotRouteRank] = useState(1);
  const [showCandidateRoutes, setShowCandidateRoutes] = useState(true);

  useEffect(() => {
    fetch(`${import.meta.env.BASE_URL}data/amarillo-fort-worth-bnsf-corridor.geojson`)
      .then((response) => response.json())
      .then((collection) => {
        const candidates = collection.features
          .filter(
            (feature: { geometry?: { type?: string } }) =>
              feature.geometry?.type === "LineString",
          )
          .map(
            (feature: {
              properties?: Record<string, string | number | boolean | null>;
            }) => {
            const props = feature.properties ?? {};
            return {
              cost: Number(props.cost ?? 0),
              distanceM: Number(props.distance_m ?? 0),
              distanceMi: Number(props.distance_mi ?? 0),
              rank: Number(props.rank ?? 0),
              subdivisions: String(props.subdivisions ?? "BNSF corridor"),
            };
            },
          )
          .filter((candidate: RouteCandidate) => candidate.rank > 0)
          .sort((a: RouteCandidate, b: RouteCandidate) => a.rank - b.rank);

        setRouteCandidates(candidates);
      })
      .catch(() => {
        setRouteCandidates([]);
      });
  }, []);

  const toggleLayer = (layerId: keyof MapLayerVisibility) => {
    setLayerVisibility((current) => ({
      ...current,
      [layerId]: !current[layerId],
    }));
  };

  const handleSelectRailPoint = (point: PickedRailPoint) => {
    setSelectedPoints((current) => {
      const role: SelectedMapPoint["role"] =
        !current.origin || current.destination ? "origin" : "destination";

      return role === "origin"
        ? {
            origin: { ...point, role },
          }
        : {
            ...current,
            destination: { ...point, role },
          };
    });
  };

  const resetSelectedPoints = () => {
    setSelectedPoints({});
  };

  const formatPoint = (point?: SelectedMapPoint) => {
    if (!point) return "";
    return `${point.lon.toFixed(5)}, ${point.lat.toFixed(5)}`;
  };

  const canRequestRoutes = Boolean(selectedPoints.origin && selectedPoints.destination);

  return (
    <main className="dashboard">
      <aside className="sidebar">
        <div className="brand">
          <p className="eyebrow">Texas Railway Data Dashboard</p>
          <h1>Rail Corridor Explorer v1.0</h1>
        </div>

        <section className="panel">
          <h2>Origin / Destination</h2>

          <label>
            Origin lon, lat
            <input
              placeholder="Click a rail segment on the map"
              readOnly
              value={formatPoint(selectedPoints.origin)}
            />
          </label>

          <label>
            Destination lon, lat
            <input
              placeholder="Click a second rail segment"
              readOnly
              value={formatPoint(selectedPoints.destination)}
            />
          </label>

          <div className="station-summary">
            <div>
              <span>Origin</span>
              <strong>{selectedPoints.origin?.ownership ?? "Not selected"}</strong>
            </div>
            <div>
              <span>Destination</span>
              <strong>{selectedPoints.destination?.ownership ?? "Not selected"}</strong>
            </div>
          </div>

          <button
            disabled={!canRequestRoutes}
            onClick={() => setShowCandidateRoutes(true)}
          >
            Generate Candidate Routes
          </button>
          <button className="ghost-button" onClick={resetSelectedPoints}>
            Reset Stations
          </button>
        </section>

        <section className="panel">
          <h2>Map Layers</h2>

          <div className="layer-list">
            {layerControls.map((layer) => (
              <label className="layer-toggle" key={layer.id}>
                <input
                  checked={layerVisibility[layer.id]}
                  onChange={() => toggleLayer(layer.id)}
                  type="checkbox"
                />
                <span className="layer-copy">
                  <span className="layer-name">
                    <span
                      aria-hidden="true"
                      className="layer-swatch"
                      style={{ background: layer.color }}
                    />
                    {layer.label}
                  </span>
                  <span className="layer-detail">{layer.detail}</span>
                </span>
              </label>
            ))}
          </div>

          <div className="ownership-legend">
            {ownershipLegend.map(([label, color]) => (
              <span key={label}>
                <i style={{ background: color }} />
                {label}
              </span>
            ))}
          </div>
        </section>

        <section className="panel">
          <h2>Output Options</h2>
          <div className="option">Raw corridor data</div>
          <div className="option">ALTRIOS standard input</div>
          <div className="option">Simple estimation</div>
        </section>

        <section className="panel">
          <h2>Candidate Routes</h2>
          {showCandidateRoutes && routeCandidates.length > 0 ? (
            <div className="route-list">
              {routeCandidates.map((route) => (
                <button
                  className={
                    route.rank === selectedPilotRouteRank
                      ? "route-card selected-route"
                      : "route-card"
                  }
                  key={route.rank}
                  onClick={() => setSelectedPilotRouteRank(route.rank)}
                >
                  <span className="route-rank">Route {route.rank}</span>
                  <strong>{route.distanceMi.toFixed(2)} mi</strong>
                  <span>{route.subdivisions}</span>
                </button>
              ))}
            </div>
          ) : (
            <p className="panel-note">Select two rail points to request routes.</p>
          )}
          <p className="panel-note">
            Current route cards use the precomputed Amarillo/Fort Worth pilot
            set; the next backend step will replace this with dynamic routing.
          </p>
        </section>
      </aside>

      <section className="map-panel">
        <MapView
          layerVisibility={layerVisibility}
          onSelectRailPoint={handleSelectRailPoint}
          selectedPilotRouteRank={selectedPilotRouteRank}
          selectedPoints={selectedPoints}
        />
      </section>
    </main>
  );
}

export default App;
