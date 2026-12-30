(() => {
  const TOKEN_STORAGE_KEY = "jaipur_plots_mapbox_token";
  const TILES_URL =
    "https://indianopenmaps.com/not-so-open/cadastrals/rajasthan/rajdharaa/{z}/{x}/{y}.pbf";
  const SOURCE_ID = "jaipur-cadastrals";
  const SOURCE_LAYER = "Rajdharaa_RJ_Cadastrals";
  const RERA_POLY_SOURCE = "rera-polygons";
  const RERA_POINT_SOURCE = "rera-points";
  const RERA_RADIUS_SOURCE = "rera-radius";
  const RERA_HIGHLIGHT_SOURCE = "rera-highlight";
  const ZONING_SOURCE_ID = "masterplan-zoning";
  const GOVT_LINE_SOURCE = "govt-lines";
  const GOVT_POINT_SOURCE = "govt-points";

  // Bounding box spanning both Jaipur and Udaipur districts (including pre-split Salumber)
  const REGION_BOUNDS = [
    [72.6, 23.65],
    [76.6, 27.7],
  ];
  const CITY_PRESETS = {
    jaipur: { center: [75.7873, 26.9124], zoom: 15.5, area: "75.7873,26.9124,15.5" },
    udaipur: { center: [73.7125, 24.5854], zoom: 15.5, area: "73.7125,24.5854,15.5" },
  };
  const INITIAL_CENTER = CITY_PRESETS.jaipur.center;
  const INITIAL_ZOOM = CITY_PRESETS.jaipur.zoom;

  const state = {
    styleUrl: "mapbox://styles/mapbox/satellite-streets-v12",
    plotMode: "bhunaksha",
    opacity: 0.58,
    showLabels: true,
    districtOnly: true,
    showRera: true,
    showZoning: false,
    showGovt: true,
    reraRadiusM: 1000,
    selectedId: null,
    hoveredId: null,
  };

  let map = null;
  let toastTimer = null;
  let ownerAbort = null;
  let reraAbort = null;
  let zoningAbort = null;
  let zoningOverlayAbort = null;
  let zoningFetchTimer = null;
  let courtAbort = null;
  let govtAbort = null;
  let dlcAbort = null;
  let activeLookupToken = 0;
  let reraGeoCache = null;
  let reraLoadingPromise = null;
  let govtGeoCache = null;
  let govtLoadingPromise = null;
  let reraMarkedParcelIds = new Set();
  let currentParcelContext = null; // { feature, props, lngLat, parcelBbox, lookupToken, ownerData, reraData }

  // DOM refs
  const inspectorBody = document.getElementById("inspector-body");
  const inspectorClearBtn = document.getElementById("inspector-clear");
  const tokenModal = document.getElementById("token-modal");
  const tokenForm = document.getElementById("token-form");
  const tokenInput = document.getElementById("token-input");
  const tokenClearBtn = document.getElementById("token-clear");
  const tokenBtn = document.getElementById("token-btn");
  const infoModal = document.getElementById("info-modal");
  const infoBtn = document.getElementById("info-btn");
  const infoClose = document.getElementById("info-close");
  const controlsPanel = document.getElementById("controls-panel");
  const toggleControlsBtn = document.getElementById("toggle-controls");
  const opacitySlider = document.getElementById("opacity-slider");
  const opacityValue = document.getElementById("opacity-value");
  const showLabelsCheckbox = document.getElementById("show-labels");
  const districtOnlyCheckbox = document.getElementById("district-only");
  const showReraCheckbox = document.getElementById("show-rera");
  const reraCountBadge = document.getElementById("rera-count-badge");
  const showGovtCheckbox = document.getElementById("show-govt");
  const govtCountBadge = document.getElementById("govt-count-badge");
  const showZoningCheckbox = document.getElementById("show-zoning");
  const toggleZoningBtn = document.getElementById("toggle-zoning-btn");
  const zoningStatusBadge = document.getElementById("zoning-status-badge");
  const zoningLegendSection = document.getElementById("zoning-legend-section");
  const zoningCityChip = document.getElementById("zoning-city-chip");
  const zoningLiveMsg = document.getElementById("zoning-live-msg");
  const reraRadiusReadout = document.getElementById("rera-radius-readout");
  const panelRadiusPills = document.getElementById("panel-radius-pills");
  const areaJump = document.getElementById("area-jump");
  const statusText = document.getElementById("status-text");
  const zoomReadout = document.getElementById("zoom-readout");
  const searchInput = document.getElementById("khasra-search");
  const searchBtn = document.getElementById("search-btn");
  const toastEl = document.getElementById("toast");

  function showToast(msg, ms = 2800) {
    toastEl.textContent = msg;
    toastEl.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.add("hidden"), ms);
  }

  function getDistrictFilter() {
    if (!state.districtOnly) return null;
    return [
      "any",
      ["==", ["upcase", ["to-string", ["get", "DISTRICT"]]], "JAIPUR"],
      ["==", ["to-string", ["get", "DISTRICT_CODE"]], "102"],
      ["==", ["upcase", ["to-string", ["get", "DISTRICT"]]], "UDAIPUR"],
      ["==", ["to-string", ["get", "DISTRICT_CODE"]], "117"],
    ];
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function cleanValue(value) {
    const str = String(value ?? "").trim();
    return str || "—";
  }

  // Convert EPSG:3857 planar SHAPE.AREA to approximate ground sq.m at the clicked latitude
  function formatArea(shapeArea, lat) {
    const n = Number(shapeArea);
    if (!Number.isFinite(n) || n <= 0) return "—";
    const cosLat = Math.cos((lat * Math.PI) / 180);
    const groundSqm = n * cosLat * cosLat;
    const sqYards = groundSqm * 1.19599;
    const hectares = groundSqm / 10000;
    const bigha = groundSqm / 2529.29; // Rajasthan pucca bigha
    if (groundSqm >= 10000) {
      return `${hectares.toFixed(2)} ha (${bigha.toFixed(2)} bigha)`;
    }
    return `${Math.round(groundSqm).toLocaleString()} m² (${Math.round(sqYards).toLocaleString()} sq.yd)`;
  }

  function addCadastralLayers() {
    if (!map) return;

    if (!map.getSource(SOURCE_ID)) {
      map.addSource(SOURCE_ID, {
        type: "vector",
        tiles: [TILES_URL],
        minzoom: 0,
        maxzoom: 15, // Vector tiles exist for z0-z15; Mapbox overzooms cleanly to z20
        bounds: [72.6, 23.65, 76.6, 27.7],
        promoteId: "OGC_FID",
        attribution:
          'Plots: <a href="https://github.com/ramSeraph/indian_cadastrals" target="_blank" rel="noopener">Rajdharaa / Settlement Dept.</a>',
      });
    }

    const filter = getDistrictFilter();
    const fillOpacity = state.plotMode === "bhunaksha" ? state.opacity : 0;

    // 1. Warm Bhu Naksha-style polygon fill
    const fillLayer = {
      id: "plots-fill",
      type: "fill",
      source: SOURCE_ID,
      "source-layer": SOURCE_LAYER,
      minzoom: 11,
      paint: {
        "fill-color": [
          "case",
          ["boolean", ["feature-state", "selected"], false],
          "#ffb347",
          ["boolean", ["feature-state", "hover"], false],
          "#ffe0a8",
          ["boolean", ["feature-state", "rera"], false],
          "#c4b5fd",
          "#f5d7a8",
        ],
        "fill-opacity": [
          "case",
          ["boolean", ["feature-state", "selected"], false],
          Math.max(fillOpacity, 0.45),
          ["boolean", ["feature-state", "hover"], false],
          Math.max(fillOpacity, 0.35),
          ["boolean", ["feature-state", "rera"], false],
          Math.max(fillOpacity, 0.48),
          fillOpacity,
        ],
      },
    };
    if (filter) fillLayer.filter = filter;
    map.addLayer(fillLayer);

    // 2. Crisp dark boundary lines
    const lineLayer = {
      id: "plots-line",
      type: "line",
      source: SOURCE_ID,
      "source-layer": SOURCE_LAYER,
      minzoom: 11,
      paint: {
        "line-color": [
          "case",
          ["boolean", ["feature-state", "selected"], false],
          "#c0392b",
          ["boolean", ["feature-state", "hover"], false],
          "#d35400",
          ["boolean", ["feature-state", "rera"], false],
          "#6d28d9",
          state.plotMode === "bhunaksha" ? "#1f1a14" : "#ffcc33",
        ],
        "line-width": [
          "case",
          ["boolean", ["feature-state", "selected"], false],
          3.2,
          ["boolean", ["feature-state", "hover"], false],
          2.2,
          [
            "interpolate",
            ["linear"],
            ["zoom"],
            11,
            0.35,
            13,
            0.7,
            15,
            1.15,
            17,
            1.6,
            19,
            2.1,
          ],
        ],
        "line-opacity": [
          "interpolate",
          ["linear"],
          ["zoom"],
          11,
          0.45,
          13,
          0.78,
          15,
          0.95,
        ],
      },
    };
    if (filter) lineLayer.filter = filter;
    map.addLayer(lineLayer);

    // 3. Khasra ID labels centered inside each plot
    const labelLayer = {
      id: "plots-khasra-label",
      type: "symbol",
      source: SOURCE_ID,
      "source-layer": SOURCE_LAYER,
      minzoom: 14,
      layout: {
        visibility: state.showLabels ? "visible" : "none",
        "text-field": ["to-string", ["get", "KID"]],
        "text-font": ["DIN Pro Bold", "Arial Unicode MS Bold"],
        "text-size": [
          "interpolate",
          ["linear"],
          ["zoom"],
          14,
          10,
          16,
          12.5,
          18,
          15,
        ],
        "symbol-placement": "point",
        "symbol-sort-key": ["-", 0, ["coalesce", ["to-number", ["get", "SHAPE.AREA"]], 0]],
        "text-allow-overlap": false,
        "text-ignore-placement": false,
        "text-padding": 3,
        "text-max-width": 8,
      },
      paint: {
        "text-color": state.plotMode === "bhunaksha" ? "#1f1a14" : "#fff5cc",
        "text-halo-color":
          state.plotMode === "bhunaksha"
            ? "rgba(255, 244, 224, 0.9)"
            : "rgba(18, 16, 14, 0.92)",
        "text-halo-width": 1.6,
        "text-halo-blur": 0.4,
      },
    };
    if (filter) labelLayer.filter = filter;
    map.addLayer(labelLayer);

    // Re-apply selected plot state after style reload
    if (state.selectedId != null) {
      map.setFeatureState(
        { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: state.selectedId },
        { selected: true }
      );
    }

    addReraLayers();
    addGovtLayers();
    addZoningLayers();
  }

  function makeCircleGeoJson(lng, lat, radiusM, steps = 64) {
    const coords = [];
    const latRad = (lat * Math.PI) / 180;
    const dLat = radiusM / 111320;
    const dLng = radiusM / (111320 * Math.max(0.2, Math.cos(latRad)));
    for (let i = 0; i <= steps; i++) {
      const theta = (i / steps) * 2 * Math.PI;
      coords.push([lng + dLng * Math.cos(theta), lat + dLat * Math.sin(theta)]);
    }
    return {
      type: "FeatureCollection",
      features: [
        {
          type: "Feature",
          properties: { radius_m: radiusM },
          geometry: { type: "Polygon", coordinates: [coords] },
        },
      ],
    };
  }

  function formatDistance(meters) {
    const m = Number(meters);
    if (!Number.isFinite(m)) return "—";
    if (m === 0) return "On Parcel";
    if (m < 1000) return `${Math.round(m)} m`;
    return `${(m / 1000).toFixed(2)} km`;
  }

  function formatRadiusLabel(meters) {
    const m = Number(meters);
    return m >= 1000 ? `${m / 1000} km` : `${(m / 1000).toFixed(1)} km`;
  }

  function formatSqm(sqm) {
    const n = Number(sqm);
    if (!Number.isFinite(n) || n <= 0) return "";
    if (n >= 10000) {
      return `${(n / 10000).toFixed(2)} ha (${Math.round(n).toLocaleString()} m²)`;
    }
    return `${Math.round(n).toLocaleString()} m²`;
  }

  function getFeatureBbox(geom) {
    let minLng = Infinity;
    let minLat = Infinity;
    let maxLng = -Infinity;
    let maxLat = -Infinity;
    function visit(coords) {
      if (!Array.isArray(coords) || !coords.length) return;
      if (typeof coords[0] === "number") {
        if (coords[0] < minLng) minLng = coords[0];
        if (coords[0] > maxLng) maxLng = coords[0];
        if (coords[1] < minLat) minLat = coords[1];
        if (coords[1] > maxLat) maxLat = coords[1];
      } else {
        coords.forEach(visit);
      }
    }
    visit(geom?.coordinates);
    if (!Number.isFinite(minLng)) return null;
    return [minLng, minLat, maxLng, maxLat];
  }

  function emptyFc() {
    return { type: "FeatureCollection", features: [] };
  }

  async function ensureReraDataLoaded() {
    if (reraGeoCache) return reraGeoCache;
    if (reraLoadingPromise) return reraLoadingPromise;
    if (reraCountBadge) reraCountBadge.textContent = "loading…";
    reraLoadingPromise = fetch("/api/rera/geojson")
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then((data) => {
        if (data?.ok) {
          reraGeoCache = data;
          if (reraCountBadge) {
            reraCountBadge.textContent = `${(data.count || 0).toLocaleString()}`;
          }
          syncReraSources();
        }
        return data;
      })
      .catch((err) => {
        if (reraCountBadge) reraCountBadge.textContent = "offline";
        console.warn("RERA GeoJSON load failed:", err);
        return null;
      })
      .finally(() => {
        reraLoadingPromise = null;
      });
    return reraLoadingPromise;
  }

  function syncReraSources() {
    if (!map || !reraGeoCache) return;
    const polySrc = map.getSource(RERA_POLY_SOURCE);
    const ptSrc = map.getSource(RERA_POINT_SOURCE);
    if (polySrc && reraGeoCache.polygons) polySrc.setData(reraGeoCache.polygons);
    if (ptSrc && reraGeoCache.points) ptSrc.setData(reraGeoCache.points);
    syncReraParcelHighlights();
  }

  function clearReraParcelHighlights() {
    if (!map) return;
    reraMarkedParcelIds.forEach((fid) => {
      try {
        map.setFeatureState(
          { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: fid },
          { rera: false }
        );
      } catch {
        // Ignore if source not mounted
      }
    });
    reraMarkedParcelIds.clear();
  }

  function syncReraParcelHighlights() {
    if (!map || !map.getLayer("plots-fill")) return;
    if (!state.showRera || !reraGeoCache?.points?.features?.length) {
      clearReraParcelHighlights();
      return;
    }
    if (map.getZoom() < 13) return;
    const bounds = map.getBounds();
    const west = bounds.getWest();
    const east = bounds.getEast();
    const south = bounds.getSouth();
    const north = bounds.getNorth();
    let checked = 0;
    for (const f of reraGeoCache.points.features) {
      const c = f.geometry?.coordinates;
      if (!c || c.length < 2) continue;
      const [lng, lat] = c;
      if (lng < west || lng > east || lat < south || lat > north) continue;
      const screenPt = map.project([lng, lat]);
      const hits = map.queryRenderedFeatures(screenPt, { layers: ["plots-fill"] });
      for (const h of hits) {
        const fid = h.id ?? h.properties?.OGC_FID;
        if (fid != null && !reraMarkedParcelIds.has(fid)) {
          reraMarkedParcelIds.add(fid);
          map.setFeatureState(
            { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: fid },
            { rera: true }
          );
        }
      }
      checked++;
      if (checked >= 150) break;
    }
  }

  function updateRadiusCircle(lngLat, radiusM) {
    if (!map) return;
    const src = map.getSource(RERA_RADIUS_SOURCE);
    if (!src) return;
    if (!lngLat) {
      src.setData(emptyFc());
      return;
    }
    src.setData(makeCircleGeoJson(lngLat.lng, lngLat.lat, radiusM));
  }

  function setReraHighlight(project) {
    if (!map) return;
    const src = map.getSource(RERA_HIGHLIGHT_SOURCE);
    if (!src) return;
    if (!project || !Number.isFinite(Number(project.lat)) || !Number.isFinite(Number(project.lng))) {
      src.setData(emptyFc());
      return;
    }
    src.setData({
      type: "FeatureCollection",
      features: [
        {
          type: "Feature",
          properties: { name: project.name || "" },
          geometry: { type: "Point", coordinates: [Number(project.lng), Number(project.lat)] },
        },
      ],
    });
  }

  function addReraLayers() {
    if (!map) return;
    const vis = state.showRera ? "visible" : "none";

    if (!map.getSource(RERA_RADIUS_SOURCE)) {
      map.addSource(RERA_RADIUS_SOURCE, { type: "geojson", data: emptyFc() });
    }
    if (!map.getSource(RERA_POLY_SOURCE)) {
      map.addSource(RERA_POLY_SOURCE, {
        type: "geojson",
        data: reraGeoCache?.polygons || emptyFc(),
      });
    }
    if (!map.getSource(RERA_POINT_SOURCE)) {
      map.addSource(RERA_POINT_SOURCE, {
        type: "geojson",
        data: reraGeoCache?.points || emptyFc(),
      });
    }
    if (!map.getSource(RERA_HIGHLIGHT_SOURCE)) {
      map.addSource(RERA_HIGHLIGHT_SOURCE, { type: "geojson", data: emptyFc() });
    }

    // 1. Parcel impact search-radius ring
    map.addLayer({
      id: "rera-radius-fill",
      type: "fill",
      source: RERA_RADIUS_SOURCE,
      paint: {
        "fill-color": "#7c3aed",
        "fill-opacity": 0.06,
      },
    });
    map.addLayer({
      id: "rera-radius-line",
      type: "line",
      source: RERA_RADIUS_SOURCE,
      paint: {
        "line-color": "#7c3aed",
        "line-width": 2,
        "line-dasharray": [4, 3],
        "line-opacity": 0.78,
      },
    });

    // 2. RERA Registered Project Boundary Polygons (distinct purple/teal/red over warm Bhu Naksha parcels)
    map.addLayer({
      id: "rera-polygons-fill",
      type: "fill",
      source: RERA_POLY_SOURCE,
      layout: { visibility: vis },
      paint: {
        "fill-color": [
          "match",
          ["get", "lifecycle"],
          "completed",
          "#0891b2",
          "revoked",
          "#dc2626",
          "suspended",
          "#dc2626",
          "#7c3aed",
        ],
        "fill-opacity": [
          "interpolate",
          ["linear"],
          ["zoom"],
          10,
          0.42,
          14,
          0.34,
          17,
          0.28,
        ],
      },
    });

    map.addLayer({
      id: "rera-polygons-line",
      type: "line",
      source: RERA_POLY_SOURCE,
      layout: { visibility: vis },
      paint: {
        "line-color": [
          "match",
          ["get", "lifecycle"],
          "completed",
          "#0e7490",
          "revoked",
          "#b91c1c",
          "suspended",
          "#b91c1c",
          "#5b21b6",
        ],
        "line-width": [
          "interpolate",
          ["linear"],
          ["zoom"],
          10,
          1.4,
          14,
          2.2,
          17,
          3.0,
        ],
        "line-opacity": 0.95,
      },
    });

    // 3. RERA Project Markers (covers both polygon centroids & point-only projects)
    map.addLayer({
      id: "rera-points-circle",
      type: "circle",
      source: RERA_POINT_SOURCE,
      layout: { visibility: vis },
      paint: {
        "circle-color": [
          "match",
          ["get", "lifecycle"],
          "completed",
          "#0891b2",
          "revoked",
          "#dc2626",
          "suspended",
          "#dc2626",
          "#7c3aed",
        ],
        "circle-radius": [
          "interpolate",
          ["linear"],
          ["zoom"],
          9,
          3.5,
          12,
          5.2,
          15,
          6.8,
          18,
          8.0,
        ],
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 1.8,
        "circle-opacity": 0.94,
      },
    });

    // 4. RERA Project Name Labels (z13+)
    map.addLayer({
      id: "rera-points-label",
      type: "symbol",
      source: RERA_POINT_SOURCE,
      minzoom: 13,
      layout: {
        visibility: vis,
        "text-field": ["get", "name"],
        "text-font": ["DIN Pro Bold", "Arial Unicode MS Bold"],
        "text-size": [
          "interpolate",
          ["linear"],
          ["zoom"],
          13,
          10,
          16,
          12,
        ],
        "text-offset": [0, 1.25],
        "text-anchor": "top",
        "text-max-width": 12,
        "text-allow-overlap": false,
      },
      paint: {
        "text-color": [
          "match",
          ["get", "lifecycle"],
          "completed",
          "#0e4f63",
          "revoked",
          "#8f1616",
          "suspended",
          "#8f1616",
          "#43188f",
        ],
        "text-halo-color": "rgba(255, 255, 255, 0.94)",
        "text-halo-width": 1.8,
      },
    });

    // 5. Highlight ring for an inspected nearby RERA project
    map.addLayer({
      id: "rera-highlight-ring",
      type: "circle",
      source: RERA_HIGHLIGHT_SOURCE,
      paint: {
        "circle-radius": 14,
        "circle-color": "rgba(124, 58, 237, 0.16)",
        "circle-stroke-color": "#6d28d9",
        "circle-stroke-width": 3,
      },
    });

    if (currentParcelContext?.lngLat) {
      updateRadiusCircle(currentParcelContext.lngLat, state.reraRadiusM);
    }
    ensureReraDataLoaded();
  }

  function updateReraVisibility() {
    if (!map) return;
    const vis = state.showRera ? "visible" : "none";
    ["rera-polygons-fill", "rera-polygons-line", "rera-points-circle", "rera-points-label"].forEach(
      (id) => {
        if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", vis);
      }
    );
    if (state.showRera) {
      syncReraParcelHighlights();
    } else {
      clearReraParcelHighlights();
    }
  }

  function addZoningLayers() {
    if (!map) return;
    if (!map.getSource(ZONING_SOURCE_ID)) {
      map.addSource(ZONING_SOURCE_ID, { type: "geojson", data: emptyFc() });
    }
    const vis = state.showZoning ? "visible" : "none";
    const beforeId = map.getLayer("plots-line") ? "plots-line" : undefined;

    map.addLayer(
      {
        id: "zoning-fill",
        type: "fill",
        source: ZONING_SOURCE_ID,
        layout: { visibility: vis },
        paint: {
          "fill-color": ["coalesce", ["get", "color"], "#94a3b8"],
          "fill-opacity": 0.52,
        },
      },
      beforeId
    );

    map.addLayer(
      {
        id: "zoning-line",
        type: "line",
        source: ZONING_SOURCE_ID,
        layout: { visibility: vis },
        paint: {
          "line-color": ["coalesce", ["get", "color"], "#64748b"],
          "line-width": ["interpolate", ["linear"], ["zoom"], 11, 0.5, 15, 1.3],
          "line-opacity": 0.8,
        },
      },
      beforeId
    );

    map.addLayer({
      id: "zoning-label",
      type: "symbol",
      source: ZONING_SOURCE_ID,
      minzoom: 13.5,
      layout: {
        visibility: vis,
        "text-field": ["get", "category"],
        "text-font": ["DIN Pro Medium", "Arial Unicode MS Regular"],
        "text-size": ["interpolate", ["linear"], ["zoom"], 13.5, 9.5, 16, 11.5],
        "text-max-width": 10,
        "text-allow-overlap": false,
      },
      paint: {
        "text-color": "#111827",
        "text-halo-color": "rgba(255, 255, 255, 0.9)",
        "text-halo-width": 1.6,
      },
    });

    if (state.showZoning) {
      refreshZoningOverlay();
    }
  }

  async function ensureGovtDataLoaded() {
    if (govtGeoCache) return govtGeoCache;
    if (govtLoadingPromise) return govtLoadingPromise;
    if (govtCountBadge) govtCountBadge.textContent = "loading…";
    govtLoadingPromise = fetch("/api/govt/geojson")
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then((data) => {
        if (data?.ok) {
          govtGeoCache = data;
          if (govtCountBadge) govtCountBadge.textContent = `${data.count || 0}`;
          syncGovtSources();
        }
        return data;
      })
      .catch((err) => {
        if (govtCountBadge) govtCountBadge.textContent = "offline";
        console.warn("Govt projects GeoJSON load failed:", err);
        return null;
      })
      .finally(() => {
        govtLoadingPromise = null;
      });
    return govtLoadingPromise;
  }

  function syncGovtSources() {
    if (!map || !govtGeoCache) return;
    const lineSrc = map.getSource(GOVT_LINE_SOURCE);
    const ptSrc = map.getSource(GOVT_POINT_SOURCE);
    if (lineSrc && govtGeoCache.lines) lineSrc.setData(govtGeoCache.lines);
    if (ptSrc && govtGeoCache.points) ptSrc.setData(govtGeoCache.points);
  }

  function addGovtLayers() {
    if (!map) return;
    const vis = state.showGovt ? "visible" : "none";
    if (!map.getSource(GOVT_LINE_SOURCE)) {
      map.addSource(GOVT_LINE_SOURCE, {
        type: "geojson",
        data: govtGeoCache?.lines || emptyFc(),
      });
    }
    if (!map.getSource(GOVT_POINT_SOURCE)) {
      map.addSource(GOVT_POINT_SOURCE, {
        type: "geojson",
        data: govtGeoCache?.points || emptyFc(),
      });
    }

    map.addLayer({
      id: "govt-lines",
      type: "line",
      source: GOVT_LINE_SOURCE,
      layout: { visibility: vis, "line-cap": "round", "line-join": "round" },
      paint: {
        "line-color": [
          "match",
          ["get", "lifecycle"],
          "operational",
          "#16a34a",
          "planned",
          "#0284c7",
          "#ea580c",
        ],
        "line-width": ["interpolate", ["linear"], ["zoom"], 10, 2.5, 14, 4.2, 17, 5.5],
        "line-dasharray": [2, 1.5],
        "line-opacity": 0.9,
      },
    });

    map.addLayer({
      id: "govt-points-circle",
      type: "circle",
      source: GOVT_POINT_SOURCE,
      layout: { visibility: vis },
      paint: {
        "circle-color": [
          "match",
          ["get", "lifecycle"],
          "operational",
          "#16a34a",
          "planned",
          "#0284c7",
          "#ea580c",
        ],
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, 4.5, 12, 6.5, 15, 8.2],
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 2,
        "circle-opacity": 0.95,
      },
    });

    map.addLayer({
      id: "govt-points-label",
      type: "symbol",
      source: GOVT_POINT_SOURCE,
      minzoom: 12,
      layout: {
        visibility: vis,
        "text-field": ["get", "name"],
        "text-font": ["DIN Pro Bold", "Arial Unicode MS Bold"],
        "text-size": ["interpolate", ["linear"], ["zoom"], 12, 10, 15, 12],
        "text-offset": [0, 1.3],
        "text-anchor": "top",
        "text-max-width": 14,
        "text-allow-overlap": false,
      },
      paint: {
        "text-color": [
          "match",
          ["get", "lifecycle"],
          "operational",
          "#14532d",
          "planned",
          "#0c4a6e",
          "#7c2d12",
        ],
        "text-halo-color": "rgba(255, 255, 255, 0.95)",
        "text-halo-width": 1.8,
      },
    });

    ensureGovtDataLoaded();
  }

  function updateGovtVisibility() {
    if (!map) return;
    const vis = state.showGovt ? "visible" : "none";
    ["govt-lines", "govt-points-circle", "govt-points-label"].forEach((id) => {
      if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", vis);
    });
  }

  function updateZoningVisibility() {
    if (showZoningCheckbox) showZoningCheckbox.checked = state.showZoning;
    if (toggleZoningBtn) {
      toggleZoningBtn.textContent = state.showZoning ? "Zoning: On" : "Zoning: Off";
      toggleZoningBtn.classList.toggle("active", state.showZoning);
      toggleZoningBtn.setAttribute("aria-pressed", String(state.showZoning));
    }
    if (zoningLegendSection) {
      zoningLegendSection.classList.toggle("hidden", !state.showZoning);
    }
    if (!map) return;
    const vis = state.showZoning ? "visible" : "none";
    ["zoning-fill", "zoning-line", "zoning-label"].forEach((id) => {
      if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", vis);
    });
    if (!state.showZoning) {
      if (zoningStatusBadge) zoningStatusBadge.textContent = "Off";
      if (zoningLiveMsg) zoningLiveMsg.classList.add("hidden");
      return;
    }
    refreshZoningOverlay();
  }

  function setZoningLiveStatus(text, isError = false) {
    if (!zoningLiveMsg) return;
    if (!text) {
      zoningLiveMsg.classList.add("hidden");
      zoningLiveMsg.textContent = "";
      return;
    }
    zoningLiveMsg.textContent = text;
    zoningLiveMsg.classList.toggle("error", isError);
    zoningLiveMsg.classList.remove("hidden");
  }

  function refreshZoningOverlay() {
    if (!map || !state.showZoning) return;
    const center = map.getCenter();
    const city = center.lat < 25.6 ? "udaipur" : "jaipur";
    if (zoningCityChip) {
      zoningCityChip.textContent = city === "udaipur" ? "UDA Udaipur" : "JDA MDP-2025";
    }
    if (map.getZoom() < 11.5) {
      if (zoningStatusBadge) zoningStatusBadge.textContent = "Zoom in";
      setZoningLiveStatus("Zoom in to z11.5+ to load Master Plan zoning polygons.", false);
      return;
    }
    clearTimeout(zoningFetchTimer);
    zoningFetchTimer = setTimeout(async () => {
      if (!map || !state.showZoning) return;
      if (zoningOverlayAbort) zoningOverlayAbort.abort();
      zoningOverlayAbort = new AbortController();
      if (zoningStatusBadge) zoningStatusBadge.textContent = "loading…";
      setZoningLiveStatus("Loading Master Plan polygons from Rajdharaa GIS…", false);
      const b = map.getBounds();
      const bbox = `${b.getWest().toFixed(5)},${b.getSouth().toFixed(5)},${b.getEast().toFixed(5)},${b.getNorth().toFixed(5)}`;
      try {
        const res = await fetch(
          `/api/zoning/geojson?bbox=${encodeURIComponent(bbox)}&city=${encodeURIComponent(city)}`,
          { signal: zoningOverlayAbort.signal }
        );
        const data = await res.json();
        if (!state.showZoning || !map) return;
        const src = map.getSource(ZONING_SOURCE_ID);
        if (src && data?.geojson) {
          src.setData(data.geojson);
        }
        if (data?.zoom_in) {
          if (zoningStatusBadge) zoningStatusBadge.textContent = "Zoom in";
          setZoningLiveStatus("Zoom in closer to load Master Plan zoning polygons.", false);
        } else if (data?.warning && !(data?.count > 0)) {
          if (zoningStatusBadge) zoningStatusBadge.textContent = "offline";
          setZoningLiveStatus(data.warning, true);
          showToast("Master Plan GIS server (gisprod.rajasthan.gov.in) is currently offline/timing out.", 4500);
        } else {
          if (zoningStatusBadge) zoningStatusBadge.textContent = `${data?.count || 0}`;
          setZoningLiveStatus(`${data?.count || 0} zoning polygons loaded in view.`, false);
        }
      } catch (err) {
        if (err.name !== "AbortError") {
          if (zoningStatusBadge) zoningStatusBadge.textContent = "offline";
          setZoningLiveStatus("Could not reach local backend / Rajdharaa GIS.", true);
          showToast("Could not load Master Plan zoning layer.", 3500);
        }
      }
    }, 220);
  }

  function updateLayerStyles() {
    if (!map || !map.getLayer("plots-fill")) return;

    const fillOpacity = state.plotMode === "bhunaksha" ? state.opacity : 0;

    map.setPaintProperty("plots-fill", "fill-opacity", [
      "case",
      ["boolean", ["feature-state", "selected"], false],
      Math.max(fillOpacity, 0.45),
      ["boolean", ["feature-state", "hover"], false],
      Math.max(fillOpacity, 0.35),
      ["boolean", ["feature-state", "rera"], false],
      Math.max(fillOpacity, 0.48),
      fillOpacity,
    ]);

    map.setPaintProperty("plots-line", "line-color", [
      "case",
      ["boolean", ["feature-state", "selected"], false],
      "#c0392b",
      ["boolean", ["feature-state", "hover"], false],
      "#d35400",
      ["boolean", ["feature-state", "rera"], false],
      "#6d28d9",
      state.plotMode === "bhunaksha" ? "#1f1a14" : "#ffcc33",
    ]);

    map.setLayoutProperty(
      "plots-khasra-label",
      "visibility",
      state.showLabels ? "visible" : "none"
    );

    map.setPaintProperty(
      "plots-khasra-label",
      "text-color",
      state.plotMode === "bhunaksha" ? "#1f1a14" : "#fff5cc"
    );
    map.setPaintProperty(
      "plots-khasra-label",
      "text-halo-color",
      state.plotMode === "bhunaksha"
        ? "rgba(255, 244, 224, 0.9)"
        : "rgba(18, 16, 14, 0.92)"
    );

    const filter = getDistrictFilter();
    ["plots-fill", "plots-line", "plots-khasra-label"].forEach((layerId) => {
      map.setFilter(layerId, filter);
    });
  }

  function findSiblingNicCode(props) {
    const direct = String(props?.VILL_CODE_NIC ?? "").trim();
    if (direct && direct.toLowerCase() !== "none") return direct;

    const bhu = String(props?.BHUCODE ?? "").trim();
    const vname = String(props?.VNAME_E ?? "").trim().toUpperCase();
    if (!map || !bhu || vname.includes("M CORP")) return "";

    const loaded = map.queryRenderedFeatures({ layers: ["plots-fill"] });
    for (const f of loaded) {
      const fp = f.properties || {};
      if (String(fp.BHUCODE ?? "").trim() === bhu) {
        const nic = String(fp.VILL_CODE_NIC ?? "").trim();
        if (nic && nic.toLowerCase() !== "none") return nic;
      }
    }
    return "";
  }

  function collectSiblingSamples(props, lat) {
    const bhu = String(props?.BHUCODE ?? "").trim();
    const cosLat = Math.cos((lat * Math.PI) / 180);
    const toHa = (raw) => {
      const n = Number(raw);
      return Number.isFinite(n) && n > 0 ? (n * cosLat * cosLat) / 10000 : 0;
    };

    const byKid = new Map();
    const clickedKid = String(props?.KID ?? "").trim();
    const clickedHa = toHa(props?.["SHAPE.AREA"]);
    if (clickedKid && clickedHa > 0.015) {
      byKid.set(clickedKid, { khasra: clickedKid, area_ha: Number(clickedHa.toFixed(4)) });
    }

    if (map && bhu) {
      const loaded = map.queryRenderedFeatures({ layers: ["plots-fill"] });
      for (const f of loaded) {
        const fp = f.properties || {};
        if (String(fp.BHUCODE ?? "").trim() !== bhu) continue;
        const kid = String(fp.KID ?? "").trim();
        const ha = toHa(fp["SHAPE.AREA"]);
        if (kid && ha > 0.015 && !byKid.has(kid)) {
          byKid.set(kid, { khasra: kid, area_ha: Number(ha.toFixed(4)) });
        }
      }
    }

    // Prefer subdivided Khasra IDs (with '/') and larger plots for reliable matching
    const list = Array.from(byKid.values());
    list.sort((a, b) => {
      const aSlash = a.khasra.includes("/") ? 0 : 1;
      const bSlash = b.khasra.includes("/") ? 0 : 1;
      if (aSlash !== bSlash) return aSlash - bSlash;
      return b.area_ha - a.area_ha;
    });
    return list.slice(0, 6);
  }

  function formatMatchBadge(matchedBy, nicUsed) {
    if (matchedBy === "DIRECT_BHUCODE") return "Auto · BhuCode";
    if (matchedBy === "DIRECT_BHUCODE_REMAPPED" || matchedBy === "BHUCODE_REMAP") {
      return "Auto · Remapped";
    }
    if (matchedBy === "VILL_CODE_NIC") {
      return nicUsed ? `Auto · NIC ${nicUsed}` : "Auto · NIC";
    }
    if (matchedBy === "VILL_CODE_NIC_ACTIVE") return "Auto · Live";
    if (
      matchedBy === "VILL_CODE_NIC_CROSS_TEHSIL" ||
      matchedBy === "VILL_CODE_NIC_DISTRICT_SCAN"
    ) {
      return "Auto · NIC";
    }
    if (matchedBy === "BHUCODE_CACHE") return "Auto · Cached";
    if (matchedBy === "AUTO_FINGERPRINT") return "Auto · Matched";
    return "Auto";
  }

  function renderInspectorEmpty() {
    if (ownerAbort) {
      ownerAbort.abort();
      ownerAbort = null;
    }
    if (reraAbort) {
      reraAbort.abort();
      reraAbort = null;
    }
    if (zoningAbort) {
      zoningAbort.abort();
      zoningAbort = null;
    }
    if (courtAbort) {
      courtAbort.abort();
      courtAbort = null;
    }
    if (govtAbort) {
      govtAbort.abort();
      govtAbort = null;
    }
    if (dlcAbort) {
      dlcAbort.abort();
      dlcAbort = null;
    }
    activeLookupToken++;
    currentParcelContext = null;
    updateRadiusCircle(null, state.reraRadiusM);
    setReraHighlight(null);
    if (map && state.selectedId != null) {
      map.setFeatureState(
        { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: state.selectedId },
        { selected: false }
      );
      state.selectedId = null;
    }
    inspectorClearBtn.classList.add("hidden");
    inspectorBody.innerHTML = `
      <div class="inspector-empty">
        <div class="empty-icon">▣</div>
        <p class="empty-title">No parcel selected</p>
        <p class="empty-sub">
          Click any plot boundary or RERA project on the map to inspect its Khasra ID,
          live Bhu Naksha ownership, RERA registration status, and nearby upcoming projects.
        </p>
      </div>
    `;
  }

  function buildPlotDossier(props, data, lngLat) {
    const risk = data.deal_risk || {};
    const lines = [
      `Plot Dossier — Khasra ${data.khasra || props.KID || "—"}`,
      `Location: ${data.village_hi || props.VNAME_E || "—"} | Tehsil: ${props.TEHSIL || "—"} | District: ${props.DISTRICT || "—"}`,
      `GIS Code: ${data.giscode || "—"} | Sheet: ${data.sheet || "—"}`,
    ];
    if (data.khata_no) {
      lines.push(
        `Khata: ${data.khata_no}${data.old_khata_no ? ` (Old: ${data.old_khata_no})` : ""}`
      );
    }
    if (data.area_text) lines.push(`Official Area: ${data.area_text}`);
    if (data.land_type) lines.push(`Land Class: ${data.land_type}`);
    if (risk.level_label) {
      lines.push(`Deal-Risk: ${risk.level_label} — ${risk.category || ""}`);
    }
    if (risk.mortgages?.length) {
      lines.push(`Bank Loan / Lien: ${risk.mortgages.join("; ")}`);
    }
    if (lngLat) {
      lines.push(
        `Map Pin: https://www.google.com/maps?q=${lngLat.lat.toFixed(6)},${lngLat.lng.toFixed(6)}`
      );
    }
    const details = data.owner_details || [];
    if (details.length) {
      lines.push("", "Recorded Owners:");
      details.forEach((o, i) => {
        const meta = [o.relation, o.share ? `Share: ${o.share}` : "", o.residence]
          .filter(Boolean)
          .join(" | ");
        const mort = o.mortgage ? ` [Loan: ${o.mortgage}]` : "";
        lines.push(`${i + 1}. ${o.name}${meta ? ` (${meta})` : ""}${mort}`);
      });
    } else if (data.owners?.length) {
      lines.push("", `Recorded Owners: ${data.owners.join(", ")}`);
    }
    if (data.owner_plots?.length > 1) {
      lines.push(
        `Same-Owner Khasras (${data.owner_plots.length}): ${data.owner_plots.slice(0, 20).join(", ")}${data.owner_plots.length > 20 ? "…" : ""}`
      );
    }
    if (data.nakal_url) lines.push(`Official Nakal: ${data.nakal_url}`);
    const reraData = currentParcelContext?.reraData;
    if (reraData?.ok) {
      if (reraData.matched_projects?.length) {
        const rp = reraData.matched_projects[0];
        lines.push(
          "",
          `RERA Registered Project: ${rp.name} (${rp.registration_no || "ID " + rp.project_id})`,
          `Promoter: ${rp.promoter || "—"} | Type: ${rp.category || "—"} | Status: ${rp.lifecycle_label || rp.app_status || "—"}`,
          `Registered: ${rp.approved_on || "—"} | Completion: ${rp.completion_date || "—"}`
        );
        if (rp.project_location) lines.push(`RERA Khasra / Location: ${rp.project_location}`);
        if (rp.portal_url) lines.push(`RERA Portal: ${rp.portal_url}`);
      }
      if (reraData.nearby_count > 0) {
        const rad = formatRadiusLabel(reraData.radius_m || state.reraRadiusM);
        lines.push(
          "",
          `Nearby RERA Projects within ${rad} (${reraData.nearby_count} total, ${reraData.nearby_counts?.upcoming || 0} ongoing/upcoming):`
        );
        reraData.nearby_projects.slice(0, 8).forEach((np, i) => {
          lines.push(
            `${i + 1}. ${np.name} (${formatDistance(np.distance_m)}) — ${np.category || "Project"} | ${np.lifecycle_label || ""} | ${np.promoter || ""}`
          );
        });
      }
    }
    const zoningData = currentParcelContext?.zoningData;
    if (zoningData?.matched && zoningData.zones?.length) {
      const z = zoningData.zones[0];
      lines.push(
        "",
        `Master Plan Zoning: ${z.category} (${z.bucket})${z.admin_zone ? ` | Zone: ${z.admin_zone}` : ""}`,
        `Authority: ${z.ulb || "—"}`
      );
      if (z.note) lines.push(`Zoning Note: ${z.note}`);
    }
    const conv = analyzeConversionStatus(currentParcelContext);
    if (conv) {
      lines.push("", `Conversion Status (90-A / CLU): ${conv.label} — ${conv.summary}`);
    }
    const rcms = currentParcelContext?.courtData;
    if (rcms?.checked) {
      lines.push(
        "",
        `Revenue Courts (RCMS): ${rcms.case_count} case(s) on Khasra ${data.khasra || props.KID || "—"}`
      );
      (rcms.cases || []).slice(0, 6).forEach((c, i) => {
        lines.push(
          `${i + 1}. Case ${c.case_no} (${c.filing_date}) — ${c.plaintiff} vs ${c.respondent} | ${c.court_name}`
        );
      });
    }
    const allNotes = currentParcelContext?.deedNotes || [];
    const deedNotes = allNotes.filter((n) => (n.category || "deed") === "deed");
    if (deedNotes.length) {
      lines.push("", `Logged Past Deeds / EC Records (${deedNotes.length}):`);
      deedNotes.forEach((n, i) => {
        const meta = [n.deed_type, n.doc_no ? `Doc #${n.doc_no}` : "", n.year, n.amount]
          .filter(Boolean)
          .join(" | ");
        lines.push(
          `${i + 1}. ${meta}${n.parties ? ` — ${n.parties}` : ""}${n.notes ? ` (${n.notes})` : ""} [${n.source}]`
        );
      });
    }
    const convNotes = allNotes.filter((n) => n.category === "conversion");
    if (convNotes.length) {
      lines.push("", `Logged 90-A / Conversion Orders (${convNotes.length}):`);
      convNotes.forEach((n, i) => {
        lines.push(
          `${i + 1}. ${n.deed_type}${n.doc_no ? ` #${n.doc_no}` : ""}${n.year ? ` (${n.year})` : ""}${n.notes ? ` — ${n.notes}` : ""}`
        );
      });
    }
    const courtNotes = allNotes.filter((n) => n.category === "court");
    if (courtNotes.length) {
      lines.push("", `Logged Civil / HC Court Checks (${courtNotes.length}):`);
      courtNotes.forEach((n, i) => {
        lines.push(
          `${i + 1}. ${n.deed_type}${n.doc_no ? ` #${n.doc_no}` : ""}${n.parties ? ` — ${n.parties}` : ""}${n.notes ? ` (${n.notes})` : ""}`
        );
      });
    }
    const dlc = currentParcelContext?.dlcData;
    if (dlc?.verified) {
      lines.push(
        "",
        `Min Rate (DLC): ₹${Number(dlc.rate_per_sqm).toLocaleString("en-IN")}/sq.m (₹${Number(dlc.rate_per_sqyd).toLocaleString("en-IN")}/sq.yd | ₹${Number(dlc.rate_per_bigha).toLocaleString("en-IN")}/bigha)`
      );
      if (dlc.estimated_min_value_inr) {
        lines.push(`Estimated Min Govt Valuation: ${formatInr(dlc.estimated_min_value_inr)}`);
      }
    }
    const govt = currentParcelContext?.govtData;
    if (govt?.ok && govt.nearby_count > 0) {
      const rad = formatRadiusLabel(govt.radius_m || state.reraRadiusM);
      lines.push("", `Nearby Upcoming Govt Projects within ${rad} (${govt.nearby_count}):`);
      govt.nearby_projects.slice(0, 6).forEach((gp, i) => {
        lines.push(
          `${i + 1}. ${gp.name} (${formatDistance(gp.distance_m)}) — ${gp.agency} | ${gp.status}${gp.cost_cr ? ` | ₹${gp.cost_cr} Cr` : ""}`
        );
      });
    }
    return lines.join("\n");
  }

  function renderOwnerSuccess(container, data, nicUsed, props, lngLat) {
    const risk = data.deal_risk || {};
    const riskLevel = risk.level || "medium";
    const riskLabel = risk.level_label || "Check";
    const details = data.owner_details || [];
    const ownerPlots = data.owner_plots || [];
    const sameOwnerUrl =
      data.same_owner_nakal_url ||
      (data.nakal_url ? `${data.nakal_url}&sameownerplotreport=Y` : "");
    const mapsUrl = lngLat
      ? `https://www.google.com/maps?q=${lngLat.lat.toFixed(6)},${lngLat.lng.toFixed(6)}`
      : "";
    const publicEntitySearchUrl =
      risk.is_public_entity && data.owners?.length
        ? `https://www.google.com/search?q=${encodeURIComponent(
            `${data.owners[0]} ${props?.DISTRICT || "Rajasthan"} official contact address`
          )}`
        : "";

    const metaChips = [];
    metaChips.push(
      `<span class="owner-chip">Khata: ${
        data.khata_no ? escapeHtml(data.khata_no) : "<em>Not listed</em>"
      }${
        data.old_khata_no
          ? ` <small>(old ${escapeHtml(data.old_khata_no)})</small>`
          : " <small>(old: not listed)</small>"
      }</span>`
    );
    metaChips.push(
      `<span class="owner-chip">ROR Area: ${
        data.area_text ? escapeHtml(data.area_text) : "<em>Not returned</em>"
      }</span>`
    );
    metaChips.push(
      `<span class="owner-chip">Class: ${
        data.land_type ? escapeHtml(data.land_type) : "<em>Not returned by portal</em>"
      }</span>`
    );
    metaChips.push(
      `<span class="owner-chip">Sheet: ${
        data.sheet ? escapeHtml(data.sheet) : "<em>Not listed</em>"
      }</span>`
    );
    if (data.village_hi) {
      metaChips.push(`<span class="owner-chip">${escapeHtml(data.village_hi)}</span>`);
    }

    const flagsHtml = (risk.flags || [])
      .map(
        (f) => `
          <div class="risk-flag sev-${escapeHtml(f.severity || "info")}">
            <div class="risk-flag-title">${escapeHtml(f.label)}</div>
            <div class="risk-flag-detail">${escapeHtml(f.detail)}</div>
          </div>
        `
      )
      .join("");

    const ownerCardsHtml = details.length
      ? `<div class="owner-cards">
          ${details
            .map((o, idx) => {
              const subParts = [];
              if (o.relation) subParts.push(escapeHtml(o.relation));
              if (o.residence) subParts.push(escapeHtml(o.residence));
              if (o.caste) subParts.push(`Caste: ${escapeHtml(o.caste)}`);
              const badges = [];
              if (o.share) badges.push(`<span class="mini-badge">Share: ${escapeHtml(o.share)}</span>`);
              if (o.is_minor) badges.push(`<span class="mini-badge warn">Minor</span>`);
              if (o.tenancy) badges.push(`<span class="mini-badge">${escapeHtml(o.tenancy)}</span>`);
              return `
                <div class="owner-card">
                  <div class="owner-card-top">
                    <span class="owner-num">${idx + 1}</span>
                    <span class="owner-name">${escapeHtml(o.name)}</span>
                  </div>
                  ${subParts.length ? `<div class="owner-card-sub">${subParts.join(" · ")}</div>` : ""}
                  ${badges.length ? `<div class="owner-card-badges">${badges.join("")}</div>` : ""}
                  ${
                    o.mortgage
                      ? `<div class="owner-mortgage">Loan / Lien: ${escapeHtml(o.mortgage)}</div>`
                      : ""
                  }
                </div>
              `;
            })
            .join("")}
        </div>`
      : (data.owners || []).length
        ? `<ol class="owner-list">${data.owners.map((n) => `<li>${escapeHtml(n)}</li>`).join("")}</ol>`
        : `<div class="owner-msg">${escapeHtml(
            data.no_owner_reason || "Plot found, but no owner line could be parsed. See full record below."
          )}</div>`;

    const shownPlots = ownerPlots.slice(0, 24);
    const portfolioHtml = `
      <div class="detail-block">
        <div class="owner-header">
          <span class="owner-heading">Same-Owner Khasras (${ownerPlots.length})</span>
          ${
            sameOwnerUrl
              ? `<a class="inline-link" href="${escapeHtml(sameOwnerUrl)}" target="_blank" rel="noopener">Full list &nearr;</a>`
              : ""
          }
        </div>
        ${
          ownerPlots.length > 0
            ? `<div class="plot-chips">
                ${shownPlots
                  .map(
                    (pk) =>
                      `<span class="plot-chip ${pk === String(data.khasra) ? "current" : ""}">${escapeHtml(pk)}</span>`
                  )
                  .join("")}
                ${
                  ownerPlots.length > shownPlots.length
                    ? `<span class="plot-chip more">+${ownerPlots.length - shownPlots.length} more</span>`
                    : ""
                }
              </div>`
            : `<div class="owner-msg">No additional Khasras listed for this owner on Bhu Naksha.</div>`
        }
      </div>
    `;

    container.innerHTML = `
      <div class="owner-header">
        <span class="owner-heading">Deal-Risk &amp; Due Diligence</span>
        <span class="risk-pill risk-${escapeHtml(riskLevel)}">${escapeHtml(riskLabel)}</span>
      </div>
      ${
        risk.category
          ? `<div class="risk-category">${escapeHtml(risk.category)}</div>`
          : ""
      }
      ${flagsHtml ? `<div class="risk-flags">${flagsHtml}</div>` : ""}

      <div class="detail-block">
        <div class="owner-header">
          <span class="owner-heading">Ownership (Bhu Naksha)</span>
          <span class="owner-tag">${escapeHtml(formatMatchBadge(data.matched_by, nicUsed))}</span>
        </div>
        ${ownerCardsHtml}
        ${metaChips.length ? `<div class="owner-meta">${metaChips.join("")}</div>` : ""}
      </div>

      ${portfolioHtml}

      <div class="action-row">
        <button type="button" class="action-btn primary" data-role="copy-dossier">Copy Dossier</button>
        ${
          data.nakal_url
            ? `<a class="action-btn" href="${escapeHtml(data.nakal_url)}" target="_blank" rel="noopener">Nakal &nearr;</a>`
            : ""
        }
        ${
          mapsUrl
            ? `<a class="action-btn" href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener">Google Maps &nearr;</a>`
            : ""
        }
        ${
          publicEntitySearchUrl
            ? `<a class="action-btn" href="${escapeHtml(publicEntitySearchUrl)}" target="_blank" rel="noopener">Official Contact &nearr;</a>`
            : ""
        }
      </div>

      ${
        data.raw_info
          ? `<details class="owner-details">
               <summary>Raw Bhu Naksha record (Hindi)</summary>
               <pre class="owner-raw">${escapeHtml(data.raw_info)}</pre>
             </details>`
          : data.gisinfo
            ? `<details class="owner-details">
                 <summary>Official GIS info</summary>
                 <pre class="owner-raw">${escapeHtml(data.gisinfo)}</pre>
               </details>`
            : ""
      }
    `;

    const copyBtn = container.querySelector('[data-role="copy-dossier"]');
    if (copyBtn) {
      copyBtn.addEventListener("click", async () => {
        const text = buildPlotDossier(props, data, lngLat);
        try {
          await navigator.clipboard.writeText(text);
          showToast("Plot dossier copied — ready to paste into WhatsApp or email.");
        } catch {
          showToast("Could not copy automatically. Select raw text below.");
        }
      });
    }
  }

  async function loadOwnerInfo(container, props, lngLat, lookupToken) {
    if (ownerAbort) ownerAbort.abort();
    ownerAbort = new AbortController();

    const khasra = String(props.KID ?? "").trim();
    const bhu = String(props.BHUCODE ?? "").trim();
    const hasFullBhu = /^\d{19}$/.test(bhu);
    const nicCode = findSiblingNicCode(props);
    const samples = hasFullBhu || nicCode ? [] : collectSiblingSamples(props, lngLat.lat);

    if (!hasFullBhu && !nicCode && samples.length) {
      const msgEl = container.querySelector(".owner-loading span:last-child");
      if (msgEl) {
        msgEl.textContent = "Auto-matching Bhu Naksha village from plot geometry…";
      }
    }

    try {
      const res = await fetch("/api/owner", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ownerAbort.signal,
        body: JSON.stringify({
          district: String(props.DISTRICT ?? ""),
          tehsil: String(props.TEHSIL ?? ""),
          village: String(props.VNAME_E ?? ""),
          bhucode: String(props.BHUCODE ?? ""),
          vill_code_nic: nicCode,
          khasra,
          samples,
        }),
      });
      if (!res.ok) {
        if (res.status === 404) {
          throw new Error("PROXY_NOT_RUNNING");
        }
        throw new Error(`HTTP ${res.status}`);
      }
      const data = await res.json();
      if (lookupToken !== activeLookupToken) return;

      if (data.ok) {
        if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
          currentParcelContext.ownerData = data;
          currentParcelContext.ownerError = "";
        }
        renderOwnerSuccess(container, data, nicCode, props, lngLat);
        renderSummaryStrip(lookupToken);
        renderConversionSection(lookupToken);
        renderEpanjiyanSection(lookupToken);
        renderCourtsSection(lookupToken);
        loadRcmsCourts(lookupToken);
        const dlcEl = document.getElementById(`dlc-container-${lookupToken}`);
        if (dlcEl) loadDlcInfo(dlcEl, props, lngLat, lookupToken);
      } else {
        if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
          currentParcelContext.ownerError = data.error || "Could not find ownership info.";
        }
        container.innerHTML = `
          <div class="owner-header">
            <span class="owner-heading">Ownership (Bhu Naksha)</span>
            <span class="risk-pill risk-medium">Not Found</span>
          </div>
          <div class="owner-msg error">${escapeHtml(data.error || "Could not load ownership info.")}</div>
        `;
        renderSummaryStrip(lookupToken);
        renderConversionSection(lookupToken);
        renderEpanjiyanSection(lookupToken);
        renderCourtsSection(lookupToken);
      }
    } catch (err) {
      if (err.name === "AbortError" || lookupToken !== activeLookupToken) return;
      const hint =
        err.message === "PROXY_NOT_RUNNING" || err.name === "TypeError"
          ? "Live owner lookup requires the local backend. Start it with: python server.py (then open http://localhost:8000)."
          : `Could not verify ownership: ${err.message}`;
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.ownerError = hint;
      }
      container.innerHTML = `
        <div class="owner-header">
          <span class="owner-heading">Ownership (Bhu Naksha)</span>
          <span class="risk-pill risk-high">Unverified</span>
        </div>
        <div class="owner-msg error">${escapeHtml(hint)}</div>
      `;
      renderSummaryStrip(lookupToken);
      renderConversionSection(lookupToken);
      renderEpanjiyanSection(lookupToken);
      renderCourtsSection(lookupToken);
    }
  }

  function renderReraProjectCardHtml(proj, { isDirectMatch = false } = {}) {
    const lc = proj.lifecycle || "upcoming";
    const statusText = proj.lifecycle_label || proj.app_status || "Registered";
    const areaText = formatSqm(proj.area_sqm);
    const alerts = [];
    if (lc === "revoked") {
      alerts.push(`<div class="rera-alert high">Registration Revoked by Rajasthan RERA</div>`);
    } else if (lc === "suspended") {
      alerts.push(`<div class="rera-alert high">Registration Suspended by Rajasthan RERA</div>`);
    }
    if (proj.revocation_count > 0) {
      alerts.push(`<div class="rera-alert high">Revocation Orders on Record (${proj.revocation_count})</div>`);
    }
    if (proj.encumbrance_count > 0) {
      alerts.push(`<div class="rera-alert warn">Project Encumbrances Listed (${proj.encumbrance_count})</div>`);
    }
    if (proj.extension_count > 0) {
      alerts.push(`<div class="rera-alert info">Completion Extended (${proj.extension_count}×)</div>`);
    }

    const chips = [];
    if (proj.category) chips.push(`<span class="rera-chip">${escapeHtml(proj.category)}</span>`);
    if (proj.registration_no) {
      chips.push(`<span class="rera-chip mono">${escapeHtml(proj.registration_no)}</span>`);
    }
    if (proj.khasra_confirmed) {
      chips.push(`<span class="rera-chip confirmed">Khasra Confirmed</span>`);
    }

    const rows = [
      ["Promoter", proj.promoter ? `${proj.promoter}${proj.promoter_type ? ` (${proj.promoter_type})` : ""}` : "Not listed"],
      ["Registered On", proj.approved_on || "Not listed"],
      ["Completion Date", proj.completion_date || "Not listed"],
      ["Project Area", areaText || "Not listed"],
      [
        "Units / Plots",
        proj.units || proj.total_buildings
          ? `${proj.units || proj.total_buildings}${proj.sanctioned_buildings ? ` (${proj.sanctioned_buildings} sanctioned)` : ""}`
          : "Not listed",
      ],
      [
        "Jurisdiction",
        [proj.tehsil, proj.district].filter(Boolean).join(", ") || "Not listed",
      ],
    ];
    if (proj.open_space_sqm && Number(proj.open_space_sqm) > 0) {
      rows.push(["Open Space", formatSqm(proj.open_space_sqm)]);
    }

    return `
      <div class="rera-match-card lc-${escapeHtml(lc)}">
        <div class="rera-match-top">
          <div>
            ${
              isDirectMatch && proj.match_reason
                ? `<div class="rera-match-reason">${escapeHtml(proj.match_reason)}</div>`
                : ""
            }
            <div class="rera-match-name">${escapeHtml(proj.name || "Registered RERA Project")}</div>
          </div>
          <span class="rera-status-pill lc-${escapeHtml(lc)}">${escapeHtml(statusText)}</span>
        </div>
        ${chips.length ? `<div class="rera-chips">${chips.join("")}</div>` : ""}
        ${alerts.length ? `<div class="rera-alerts">${alerts.join("")}</div>` : ""}
        <div class="rera-kv-grid">
          ${rows
            .map(
              ([k, v]) => `
                <span class="rera-k">${escapeHtml(k)}</span>
                <span class="rera-v">${escapeHtml(v)}</span>
              `
            )
            .join("")}
        </div>
        ${
          proj.project_location
            ? `<div class="rera-loc-box">
                 <span class="rera-loc-label">RERA Registered Khasra / Site Address</span>
                 <div class="rera-loc-val">${escapeHtml(proj.project_location)}</div>
               </div>`
            : `<div class="rera-loc-box">
                 <span class="rera-loc-label">RERA Registered Khasra / Site Address</span>
                 <div class="rera-loc-val"><em>Not listed — open RERA Portal to verify.</em></div>
               </div>`
        }
        <div class="action-row rera-actions">
          ${
            proj.portal_url
              ? `<a class="action-btn primary" href="${escapeHtml(proj.portal_url)}" target="_blank" rel="noopener">RERA Portal &nearr;</a>`
              : ""
          }
          ${
            proj.certificate_url
              ? `<a class="action-btn" href="${escapeHtml(proj.certificate_url)}" target="_blank" rel="noopener">Certificate PDF &nearr;</a>`
              : ""
          }
          <button type="button" class="action-btn" data-rera-fly="${escapeHtml(proj.project_id)}" data-lat="${escapeHtml(proj.lat)}" data-lng="${escapeHtml(proj.lng)}">Zoom</button>
        </div>
      </div>
    `;
  }

  function renderReraSection(container, data, lookupToken) {
    const matched = data.matched_projects || [];
    const nearby = data.nearby_projects || [];
    const counts = data.nearby_counts || {};
    const radiusM = data.radius_m || state.reraRadiusM;
    const radiusOptions = [500, 1000, 2000, 3000, 5000];

    // Update the RERA badge next to the parcel Khasra title
    const titleBadge = document.getElementById(`parcel-rera-badge-${lookupToken}`);
    if (titleBadge) {
      if (matched.length > 0) {
        titleBadge.textContent = "RERA REGISTERED";
        titleBadge.className = `parcel-rera-badge registered lc-${matched[0].lifecycle || "upcoming"}`;
      } else {
        titleBadge.textContent = "";
        titleBadge.className = "parcel-rera-badge hidden";
      }
    }

    const matchedHtml = matched.length
      ? `
        <div class="rera-block">
          <div class="owner-header">
            <span class="owner-heading">RERA Registered Parcel</span>
            <span class="rera-pill-booked">Project Match</span>
          </div>
          ${matched.map((p) => renderReraProjectCardHtml(p, { isDirectMatch: true })).join("")}
        </div>
      `
      : `
        <div class="rera-clear-banner">
          <span class="rera-clear-dot"></span>
          <span>No RERA project boundary directly covers this parcel.</span>
        </div>
      `;

    const summaryParts = [];
    if (counts.upcoming) summaryParts.push(`${counts.upcoming} Ongoing/Upcoming`);
    if (counts.completed) summaryParts.push(`${counts.completed} Completed`);
    if ((counts.revoked || 0) + (counts.suspended || 0) > 0) {
      summaryParts.push(`${(counts.revoked || 0) + (counts.suspended || 0)} Revoked/Susp.`);
    }

    const nearbyItemsHtml = nearby.length
      ? `<div class="rera-nearby-list">
          ${nearby
            .map(
              (np) => `
                <div class="rera-nearby-item" data-project-id="${escapeHtml(np.project_id)}" data-lat="${escapeHtml(np.lat)}" data-lng="${escapeHtml(np.lng)}">
                  <div class="rera-nearby-top">
                    <span class="rera-dot lc-${escapeHtml(np.lifecycle || "upcoming")}" title="${escapeHtml(np.lifecycle_label || "")}"></span>
                    <span class="rera-nearby-name">${escapeHtml(np.name)}</span>
                    <span class="rera-dist-badge">${escapeHtml(formatDistance(np.distance_m))}</span>
                  </div>
                  <div class="rera-nearby-meta">
                    <span>${escapeHtml(np.category || "Project")}</span>
                    <span>&middot;</span>
                    <span>${escapeHtml(np.lifecycle_label || "Registered")}</span>
                    ${np.completion_date ? `<span>&middot;</span><span>By ${escapeHtml(np.completion_date)}</span>` : ""}
                  </div>
                  ${np.promoter ? `<div class="rera-nearby-promoter">${escapeHtml(np.promoter)}</div>` : ""}
                  <div class="rera-nearby-expand hidden" data-expand-for="${escapeHtml(np.project_id)}"></div>
                </div>
              `
            )
            .join("")}
        </div>`
      : `<div class="owner-msg">No registered RERA projects found within ${escapeHtml(formatRadiusLabel(radiusM))} of this parcel. Try increasing the radius above.</div>`;

    container.innerHTML = `
      ${matchedHtml}
      <div class="rera-block">
        <div class="owner-header">
          <span class="owner-heading">Nearby RERA Projects (${data.nearby_count || 0})</span>
          <span class="owner-tag">${escapeHtml(formatRadiusLabel(radiusM))}</span>
        </div>
        <div class="radius-pills sidebar-radius-pills" role="group" aria-label="Adjust nearby RERA radius">
          ${radiusOptions
            .map(
              (r) =>
                `<button type="button" data-radius="${r}" class="${r === radiusM ? "active" : ""}">${escapeHtml(formatRadiusLabel(r))}</button>`
            )
            .join("")}
        </div>
        ${
          summaryParts.length
            ? `<div class="rera-nearby-summary">${escapeHtml(summaryParts.join(" · "))}</div>`
            : ""
        }
        ${nearbyItemsHtml}
      </div>
    `;

    // Bind inline radius selector pills
    container.querySelectorAll(".sidebar-radius-pills button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextRadius = Number(btn.dataset.radius) || 1000;
        setReraRadius(nextRadius);
      });
    });

    // Bind Zoom buttons on direct match cards
    container.querySelectorAll("[data-rera-fly]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const lat = Number(btn.dataset.lat);
        const lng = Number(btn.dataset.lng);
        if (map && Number.isFinite(lat) && Number.isFinite(lng)) {
          setReraHighlight({ lat, lng, name: "" });
          map.flyTo({ center: [lng, lat], zoom: Math.max(map.getZoom(), 16.2), speed: 1.4 });
        }
      });
    });

    // Bind click on each nearby project to fly/highlight & expand live RERA details
    container.querySelectorAll(".rera-nearby-item").forEach((row) => {
      row.addEventListener("click", async (e) => {
        if (e.target.closest("a, button")) return;
        const pid = row.dataset.projectId;
        const lat = Number(row.dataset.lat);
        const lng = Number(row.dataset.lng);
        const expandEl = row.querySelector(`[data-expand-for="${pid}"]`);

        if (map && Number.isFinite(lat) && Number.isFinite(lng)) {
          setReraHighlight({ lat, lng });
          map.flyTo({ center: [lng, lat], zoom: Math.max(map.getZoom(), 15.8), speed: 1.4 });
        }

        if (!expandEl) return;
        const willOpen = expandEl.classList.contains("hidden");
        container.querySelectorAll(".rera-nearby-expand").forEach((el) => el.classList.add("hidden"));
        container.querySelectorAll(".rera-nearby-item").forEach((el) => el.classList.remove("expanded"));
        if (!willOpen) return;

        row.classList.add("expanded");
        expandEl.classList.remove("hidden");
        if (expandEl.dataset.loaded === "1") return;

        expandEl.innerHTML = `<div class="owner-loading"><span class="spinner"></span><span>Loading live RERA details…</span></div>`;
        try {
          const res = await fetch(`/api/rera/project?id=${encodeURIComponent(pid)}`);
          const j = await res.json();
          if (j?.ok && j.project) {
            expandEl.dataset.loaded = "1";
            expandEl.innerHTML = renderReraProjectCardHtml(j.project, { isDirectMatch: false });
            expandEl.querySelectorAll("[data-rera-fly]").forEach((btn) => {
              btn.addEventListener("click", (ev) => {
                ev.stopPropagation();
                if (map) map.flyTo({ center: [lng, lat], zoom: 16.8, speed: 1.4 });
              });
            });
          } else {
            expandEl.innerHTML = `<div class="owner-msg">Could not load live project details.</div>`;
          }
        } catch {
          expandEl.innerHTML = `<div class="owner-msg">Failed to fetch live RERA details.</div>`;
        }
      });
    });
  }

  async function loadReraInfo(container, props, lngLat, parcelBbox, lookupToken) {
    if (reraAbort) reraAbort.abort();
    reraAbort = new AbortController();

    try {
      const res = await fetch("/api/rera/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: reraAbort.signal,
        body: JSON.stringify({
          lat: lngLat.lat,
          lng: lngLat.lng,
          radius_m: state.reraRadiusM,
          khasra: String(props?.KID ?? "").trim(),
          village: String(props?.VNAME_E ?? "").trim(),
          parcel_bbox: parcelBbox,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (lookupToken !== activeLookupToken) return;
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.reraData = data;
      }
      if (data.ok) {
        renderReraSection(container, data, lookupToken);
        renderSummaryStrip(lookupToken);
        renderConversionSection(lookupToken);
        renderEpanjiyanSection(lookupToken);
      } else {
        if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
          currentParcelContext.reraError = data.error || "Could not verify RERA records.";
        }
        container.innerHTML = `<div class="owner-msg error">${escapeHtml(data.error || "RERA check failed — could not verify.")}</div>`;
        renderSummaryStrip(lookupToken);
      }
    } catch (err) {
      if (err.name === "AbortError" || lookupToken !== activeLookupToken) return;
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.reraError = `Could not verify RERA records (${err.message}).`;
      }
      container.innerHTML = `
        <div class="owner-header">
          <span class="owner-heading">RERA Projects</span>
          <span class="risk-pill risk-medium">Unverified</span>
        </div>
        <div class="owner-msg error">Could not verify RERA records (${escapeHtml(err.message)}).</div>
      `;
      renderSummaryStrip(lookupToken);
    }
  }

  function setReraRadius(nextRadiusM) {
    state.reraRadiusM = nextRadiusM;
    if (reraRadiusReadout) reraRadiusReadout.textContent = formatRadiusLabel(nextRadiusM);
    if (panelRadiusPills) {
      panelRadiusPills.querySelectorAll("button").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.radius) === nextRadiusM);
      });
    }
    if (currentParcelContext?.lngLat) {
      updateRadiusCircle(currentParcelContext.lngLat, nextRadiusM);
      const reraContainer = document.getElementById(`rera-container-${currentParcelContext.lookupToken}`);
      if (reraContainer) {
        reraContainer.querySelectorAll(".sidebar-radius-pills button").forEach((b) => {
          b.classList.toggle("active", Number(b.dataset.radius) === nextRadiusM);
        });
        loadReraInfo(
          reraContainer,
          currentParcelContext.props,
          currentParcelContext.lngLat,
          currentParcelContext.parcelBbox,
          currentParcelContext.lookupToken
        );
      }
      const govtContainer = document.getElementById(`govt-container-${currentParcelContext.lookupToken}`);
      if (govtContainer) {
        loadGovtInfo(
          govtContainer,
          currentParcelContext.lngLat,
          currentParcelContext.lookupToken
        );
      }
    }
  }

  async function selectStandaloneReraFeature(feature, lngLat) {
    if (!feature) return;
    if (ownerAbort) {
      ownerAbort.abort();
      ownerAbort = null;
    }
    if (reraAbort) {
      reraAbort.abort();
      reraAbort = null;
    }
    if (zoningAbort) {
      zoningAbort.abort();
      zoningAbort = null;
    }
    if (courtAbort) {
      courtAbort.abort();
      courtAbort = null;
    }
    if (govtAbort) {
      govtAbort.abort();
      govtAbort = null;
    }
    if (dlcAbort) {
      dlcAbort.abort();
      dlcAbort = null;
    }
    if (map && state.selectedId != null) {
      map.setFeatureState(
        { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: state.selectedId },
        { selected: false }
      );
      state.selectedId = null;
    }

    const p = feature.properties || {};
    const pid = p.project_id || feature.id;
    const lookupToken = ++activeLookupToken;
    currentParcelContext = null;
    updateRadiusCircle(null, state.reraRadiusM);
    setReraHighlight({ lat: p.lat || lngLat.lat, lng: p.lng || lngLat.lng, name: p.name });

    inspectorClearBtn.classList.remove("hidden");
    inspectorBody.scrollTop = 0;
    inspectorBody.innerHTML = `
      <div class="popup-title">
        <span class="popup-khasra">${escapeHtml(p.name || "RERA Project")}</span>
        <span class="parcel-rera-badge registered lc-${escapeHtml(p.lifecycle || "upcoming")}">RERA</span>
      </div>
      <div id="rera-standalone-${lookupToken}" class="rera-section">
        ${renderReraProjectCardHtml(p, { isDirectMatch: false })}
        <div class="owner-loading" style="margin-top:8px;">
          <span class="spinner"></span>
          <span>Fetching live Khasra &amp; compliance details from Rajasthan RERA…</span>
        </div>
      </div>
      <div class="popup-note">
        Zoom in (z15+) and click any parcel inside this project boundary to inspect both Bhu Naksha ownership and RERA details together.
      </div>
    `;

    const holder = document.getElementById(`rera-standalone-${lookupToken}`);
    if (holder) {
      holder.querySelectorAll("[data-rera-fly]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const lat = Number(p.lat || lngLat.lat);
          const lng = Number(p.lng || lngLat.lng);
          if (map) map.flyTo({ center: [lng, lat], zoom: 17, speed: 1.4 });
        });
      });
    }

    try {
      const res = await fetch(`/api/rera/project?id=${encodeURIComponent(pid)}`);
      const j = await res.json();
      if (lookupToken !== activeLookupToken || !holder) return;
      if (j?.ok && j.project) {
        holder.innerHTML = renderReraProjectCardHtml(j.project, { isDirectMatch: false });
        holder.querySelectorAll("[data-rera-fly]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const lat = Number(j.project.lat || lngLat.lat);
            const lng = Number(j.project.lng || lngLat.lng);
            if (map) map.flyTo({ center: [lng, lat], zoom: 17, speed: 1.4 });
          });
        });
      }
    } catch {
      // Keep base GIS card already rendered
    }
  }

  function getParcelKey(props) {
    const bhu = String(props?.BHUCODE ?? "").trim();
    const fid = String(props?.OGC_FID ?? "").trim();
    const kid = String(props?.KID ?? "").trim();
    return `${bhu || fid || "parcel"}:${kid || "unknown"}`;
  }

  async function copyTextWithToast(text, label) {
    try {
      await navigator.clipboard.writeText(text);
      showToast(`Copied ${label} — paste into e-Panjiyan.`);
    } catch {
      showToast(`Could not copy ${label} automatically.`);
    }
  }

  async function loadDeedNotes(lookupToken) {
    if (!currentParcelContext || currentParcelContext.lookupToken !== lookupToken) return;
    const key = getParcelKey(currentParcelContext.props);
    try {
      const res = await fetch(`/api/deed-notes?key=${encodeURIComponent(key)}`);
      if (!res.ok) return;
      const data = await res.json();
      if (lookupToken !== activeLookupToken || !currentParcelContext) return;
      currentParcelContext.deedNotes = Array.isArray(data.notes) ? data.notes : [];
      renderConversionSection(lookupToken);
      renderEpanjiyanSection(lookupToken);
      renderCourtsSection(lookupToken);
    } catch {
      // Ignore if server unavailable
    }
  }

  function renderEpanjiyanSection(lookupToken) {
    if (!currentParcelContext || currentParcelContext.lookupToken !== lookupToken) return;
    const container = document.getElementById(`epanjiyan-container-${lookupToken}`);
    if (!container) return;

    const p = currentParcelContext.props || {};
    const ownerData = currentParcelContext.ownerData;
    const reraData = currentParcelContext.reraData;
    const notes = (currentParcelContext.deedNotes || []).filter(
      (n) => (n.category || "deed") === "deed"
    );
    const parcelKey = getParcelKey(p);

    const district = cleanValue(p.DISTRICT);
    const tehsil = cleanValue(p.TEHSIL);
    const village = ownerData?.village_hi || cleanValue(p.VNAME_E);
    const khasra = cleanValue(p.KID);
    const propertyQuery = `Khasra ${khasra}, ${p.VNAME_E || village}`;

    const owners = ownerData?.owners?.length ? ownerData.owners : [];
    const selectedOwnerIdx = currentParcelContext.epOwnerIdx || 0;
    const activeOwner = owners[selectedOwnerIdx] || owners[0] || "";

    // Build live charges snapshot from Bhu Naksha + RERA
    const mortgages = ownerData?.deal_risk?.mortgages || [];
    const reraMatched = reraData?.matched_projects || [];
    const reraEncCount = reraMatched.reduce((acc, m) => acc + (Number(m.encumbrance_count) || 0), 0);
    const reraRevCount = reraMatched.reduce((acc, m) => acc + (Number(m.revocation_count) || 0), 0);

    const chargeBadges = [];
    if (mortgages.length) {
      chargeBadges.push(
        `<span class="ep-charge-pill high">Jamabandi Loan/Lien (${mortgages.length})</span>`
      );
    } else if (ownerData?.ok) {
      chargeBadges.push(`<span class="ep-charge-pill ok">No Jamabandi Lien Listed</span>`);
    }
    if (reraEncCount > 0) {
      chargeBadges.push(`<span class="ep-charge-pill warn">RERA Encumbrances (${reraEncCount})</span>`);
    }
    if (reraRevCount > 0) {
      chargeBadges.push(`<span class="ep-charge-pill high">RERA Revocations (${reraRevCount})</span>`);
    }

    const ownerPillsHtml =
      owners.length > 1
        ? `<div class="ep-owner-pills">
             ${owners
               .slice(0, 8)
               .map(
                 (name, idx) =>
                   `<button type="button" class="ep-owner-pill ${idx === selectedOwnerIdx ? "active" : ""}" data-ep-owner-idx="${idx}">${escapeHtml(name)}</button>`
               )
               .join("")}
             ${owners.length > 8 ? `<span class="ep-owner-more">+${owners.length - 8}</span>` : ""}
           </div>`
        : "";

    const notesHtml = notes.length
      ? `<div class="ep-notes-list">
           ${notes
             .map(
               (n) => `
                 <div class="ep-note-card st-${escapeHtml(n.status || "deed_logged")}">
                   <div class="ep-note-top">
                     <span class="ep-note-type">${escapeHtml(n.deed_type)}</span>
                     ${n.doc_no ? `<span class="ep-note-doc">#${escapeHtml(n.doc_no)}${n.year ? ` (${escapeHtml(n.year)})` : ""}</span>` : n.year ? `<span class="ep-note-doc">${escapeHtml(n.year)}</span>` : ""}
                     <button type="button" class="ep-note-del" data-del-note="${escapeHtml(n.id)}" title="Remove entry">&times;</button>
                   </div>
                   ${n.parties ? `<div class="ep-note-line"><strong>Parties:</strong> ${escapeHtml(n.parties)}</div>` : ""}
                   ${n.amount ? `<div class="ep-note-line"><strong>Consideration / Charge:</strong> ${escapeHtml(n.amount)}</div>` : ""}
                   ${n.notes ? `<div class="ep-note-line">${escapeHtml(n.notes)}</div>` : ""}
                   <div class="ep-note-foot">${escapeHtml(n.source || "e-Panjiyan")} · Logged ${escapeHtml(n.created_at || "")}</div>
                 </div>
               `
             )
             .join("")}
         </div>`
      : `<div class="ep-empty-log">Not auto-checked (CAPTCHA-gated on e-Panjiyan). Use the packet above and log any deeds or EC results here.</div>`;

    container.innerHTML = `
      <div class="owner-header">
        <span class="owner-heading">Past Deeds &amp; Charges (e-Panjiyan)</span>
        <span class="owner-tag">IGRS · Captcha Portal</span>
      </div>

      ${chargeBadges.length ? `<div class="ep-charges-row">${chargeBadges.join("")}</div>` : ""}

      <div class="ep-packet">
        <div class="ep-packet-head">
          <span>Pre-filled e-Search Packet</span>
          <button type="button" class="ep-copy-all" data-ep-copy-all="1">Copy All</button>
        </div>
        <div class="ep-packet-rows">
          <div class="ep-row">
            <span class="ep-k">District / Tehsil</span>
            <span class="ep-v">${escapeHtml(district)} / ${escapeHtml(tehsil)}</span>
          </div>
          <div class="ep-row">
            <span class="ep-k">Property / Khasra</span>
            <span class="ep-v">${escapeHtml(propertyQuery)}</span>
            <button type="button" class="ep-copy-btn" data-ep-copy="${escapeHtml(propertyQuery)}" data-ep-label="Khasra query">Copy</button>
          </div>
          <div class="ep-row">
            <span class="ep-k">Owner / Party</span>
            <span class="ep-v">${
              activeOwner
                ? escapeHtml(activeOwner)
                : currentParcelContext.ownerError
                  ? "<em>Could not verify owner from Bhu Naksha</em>"
                  : ownerData?.ok
                    ? "<em>No owner name returned</em>"
                    : "<em>Loading from Bhu Naksha…</em>"
            }</span>
            ${
              activeOwner
                ? `<button type="button" class="ep-copy-btn" data-ep-copy="${escapeHtml(activeOwner)}" data-ep-label="owner name">Copy</button>`
                : ""
            }
          </div>
        </div>
        ${ownerPillsHtml}
        <div class="ep-hint">
          Free e-Search requires picking Area (Urban/Rural), Financial Year, Document Type &amp; solving Captcha. Certified deed PDFs / official EC require e-Challan fee.
        </div>
      </div>

      <div class="action-row ep-links">
        <a class="action-btn primary" href="https://epanjiyan.rajasthan.gov.in/#/public/Esearch" target="_blank" rel="noopener">e-Panjiyan e-Search &nearr;</a>
        <a class="action-btn" href="https://epanjiyan.rajasthan.gov.in/#/public/ViewCourtstay" target="_blank" rel="noopener">Court Stay &nearr;</a>
        <a class="action-btn" href="https://epanjiyan.rajasthan.gov.in/#/public/DecisionCase" target="_blank" rel="noopener">DIG Cases &nearr;</a>
        <a class="action-btn" href="https://apnakhata.rajasthan.gov.in/" target="_blank" rel="noopener">Apna Khata &nearr;</a>
        <a class="action-btn" href="https://www.cersai.org.in/CERSAI/JSP/index.jsp" target="_blank" rel="noopener">CERSAI &nearr;</a>
      </div>

      <div class="ep-log-block">
        <div class="owner-header">
          <span class="owner-heading">Verified Deed / EC Log (${notes.length})</span>
        </div>
        ${notesHtml}
        <details class="ep-log-details">
          <summary>+ Log Deed, Mortgage, or EC Status</summary>
          <form class="ep-log-form" data-ep-form="1">
            <div class="ep-form-row">
              <select name="deed_type" aria-label="Deed or record type">
                <option value="Sale Deed">Sale Deed</option>
                <option value="Mortgage / Charge">Mortgage / Charge</option>
                <option value="EC Clear">EC Clear (No Charge)</option>
                <option value="EC Applied (Pending)">EC Applied (Pending)</option>
                <option value="Gift / Release Deed">Gift / Release Deed</option>
                <option value="Lease / Agreement">Lease / Agreement</option>
                <option value="Court Stay / Dispute">Court Stay / Dispute</option>
              </select>
              <select name="source" aria-label="Source portal">
                <option value="e-Panjiyan">e-Panjiyan</option>
                <option value="CERSAI">CERSAI</option>
                <option value="Apna Khata">Apna Khata</option>
                <option value="SRO Offline">SRO Offline</option>
              </select>
            </div>
            <div class="ep-form-row">
              <input name="doc_no" type="text" placeholder="Doc / Reg No. (optional)" />
              <input name="year" type="text" placeholder="Year (e.g. 2023)" />
            </div>
            <input name="parties" type="text" placeholder="Seller / Buyer / Bank name" />
            <input name="amount" type="text" placeholder="Consideration or loan amount (optional)" />
            <input name="notes" type="text" placeholder="Remarks (e.g. Certified copy applied, clean chain)" />
            <button type="submit" class="action-btn primary" style="width:100%;">Save to Parcel Dossier</button>
          </form>
        </details>
      </div>
    `;

    // Copy single field buttons
    container.querySelectorAll("[data-ep-copy]").forEach((btn) => {
      btn.addEventListener("click", () => {
        copyTextWithToast(btn.dataset.epCopy, btn.dataset.epLabel || "field");
      });
    });

    // Copy full packet button
    const copyAllBtn = container.querySelector("[data-ep-copy-all]");
    if (copyAllBtn) {
      copyAllBtn.addEventListener("click", () => {
        const packet = [
          `e-Panjiyan e-Search Packet`,
          `District: ${district}`,
          `Tehsil: ${tehsil}`,
          `Property / Khasra: ${propertyQuery}`,
          activeOwner ? `Party / Owner: ${activeOwner}` : "",
          owners.length > 1 ? `All Co-Owners: ${owners.join(", ")}` : "",
          `URL: https://epanjiyan.rajasthan.gov.in/#/public/Esearch`,
        ]
          .filter(Boolean)
          .join("\n");
        copyTextWithToast(packet, "e-Panjiyan search packet");
      });
    }

    // Switch active co-owner pill
    container.querySelectorAll("[data-ep-owner-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!currentParcelContext) return;
        currentParcelContext.epOwnerIdx = Number(btn.dataset.epOwnerIdx) || 0;
        renderEpanjiyanSection(lookupToken);
      });
    });

    // Delete logged deed note
    container.querySelectorAll("[data-del-note]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const noteId = btn.dataset.delNote;
        try {
          const res = await fetch(
            `/api/deed-notes?key=${encodeURIComponent(parcelKey)}&id=${encodeURIComponent(noteId)}`,
            { method: "DELETE" }
          );
          const data = await res.json();
          if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
            currentParcelContext.deedNotes = Array.isArray(data.notes) ? data.notes : [];
            renderEpanjiyanSection(lookupToken);
          }
          showToast("Deed entry removed.");
        } catch {
          showToast("Could not remove entry.");
        }
      });
    });

    // Submit new deed / EC log entry
    const form = container.querySelector("[data-ep-form]");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(form);
        const deedType = String(fd.get("deed_type") || "Sale Deed");
        let status = "deed_logged";
        if (deedType.includes("Clear")) status = "clear";
        else if (deedType.includes("Pending")) status = "pending_ec";
        else if (deedType.includes("Mortgage") || deedType.includes("Stay")) status = "encumbered";

        const body = {
          parcel_key: parcelKey,
          deed_type: deedType,
          source: String(fd.get("source") || "e-Panjiyan"),
          doc_no: String(fd.get("doc_no") || "").trim(),
          year: String(fd.get("year") || "").trim(),
          parties: String(fd.get("parties") || "").trim(),
          amount: String(fd.get("amount") || "").trim(),
          notes: String(fd.get("notes") || "").trim(),
          status,
        };
        try {
          const res = await fetch("/api/deed-notes", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          const data = await res.json();
          if (!data.ok) {
            showToast(data.error || "Please fill at least one detail field.");
            return;
          }
          if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
            currentParcelContext.deedNotes = Array.isArray(data.notes) ? data.notes : [];
            renderEpanjiyanSection(lookupToken);
          }
          showToast("Saved deed / EC record to parcel dossier.");
        } catch {
          showToast("Could not save deed record (check server.py).");
        }
      });
    }
  }

  function renderZoningSection(container, data) {
    const city = data?.city === "udaipur" ? "udaipur" : "jaipur";
    const officialPortalUrl =
      city === "udaipur"
        ? "https://www.uitudaipur.org/"
        : "https://jda.urban.rajasthan.gov.in/content/raj/udh/jda---jaipur/en/town-planning/master-development--plan-2025.html";
    const zones = data?.zones || [];

    if (data?.matched && zones.length) {
      const z = zones[0];
      container.innerHTML = `
        <div class="owner-header">
          <span class="owner-heading">Master Plan / Zoning</span>
          <span class="owner-tag">${city === "udaipur" ? "UDA Udaipur" : "JDA MDP-2025"}</span>
        </div>
        <div class="zoning-card">
          <div class="zoning-card-top">
            <span class="zoning-swatch-lg" style="background:${escapeHtml(z.color || "#94a3b8")}"></span>
            <div class="zoning-card-title">
              <div class="zoning-cat">${escapeHtml(z.category)}</div>
              <div class="zoning-bucket">${escapeHtml(z.bucket || "")} · ${z.admin_zone ? escapeHtml(z.admin_zone) : "Zone: Not specified"}</div>
            </div>
          </div>
          <div class="zoning-ulb">${escapeHtml(z.ulb || "Authority: Not listed")}</div>
          <div class="zoning-note">${escapeHtml(z.note || "No additional Master Plan remarks listed for this category.")}</div>
        </div>
      `;
      return;
    }

    const msg =
      data?.warning ||
      (city === "udaipur"
        ? "Udaipur Master Plan vector layer not available from Rajdharaa right now."
        : "No Master Plan polygon found at this coordinate.");

    container.innerHTML = `
      <div class="owner-header">
        <span class="owner-heading">Master Plan / Zoning</span>
        <span class="owner-tag">${city === "udaipur" ? "UDA Udaipur" : "JDA MDP-2025"}</span>
      </div>
      <div class="owner-msg">
        ${escapeHtml(msg)}
        <div class="action-row" style="margin-top:6px;">
          <a class="action-btn" href="https://gis.rajasthan.gov.in/citizenudh/" target="_blank" rel="noopener">UDH GIS &nearr;</a>
          <a class="action-btn" href="${escapeHtml(officialPortalUrl)}" target="_blank" rel="noopener">${city === "udaipur" ? "UDA Udaipur" : "JDA MDP-2025"} &nearr;</a>
        </div>
      </div>
    `;
  }

  async function loadZoningInfo(container, props, lngLat, lookupToken) {
    if (zoningAbort) zoningAbort.abort();
    zoningAbort = new AbortController();
    const city = lngLat.lat < 25.6 ? "udaipur" : "jaipur";
    try {
      const res = await fetch(
        `/api/zoning/check?lat=${encodeURIComponent(lngLat.lat)}&lng=${encodeURIComponent(lngLat.lng)}&city=${encodeURIComponent(city)}`,
        { signal: zoningAbort.signal }
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (lookupToken !== activeLookupToken) return;
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.zoningData = data;
      }
      renderZoningSection(container, data);
      renderSummaryStrip(lookupToken);
      renderConversionSection(lookupToken);
    } catch (err) {
      if (err.name === "AbortError" || lookupToken !== activeLookupToken) return;
      const errData = { city, warning: `Could not verify Master Plan zoning (${err.message}).` };
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.zoningData = errData;
      }
      renderZoningSection(container, errData);
      renderSummaryStrip(lookupToken);
      renderConversionSection(lookupToken);
    }
  }

  function renderSummaryStrip(lookupToken) {
    if (!currentParcelContext || currentParcelContext.lookupToken !== lookupToken) return;
    const el = document.getElementById(`summary-strip-${lookupToken}`);
    if (!el) return;

    const ctx = currentParcelContext;
    const items = [];

    // 1. Ownership
    if (ctx.ownerData?.ok) {
      const cnt = ctx.ownerData.owners?.length || 0;
      items.push({
        label: "Owner",
        value: cnt > 0 ? `${cnt} Verified` : "No Owner Text",
        cls: cnt > 0 ? "ok" : "warn",
        target: `owner-container-${lookupToken}`,
      });
    } else if (ctx.ownerError) {
      items.push({
        label: "Owner",
        value: "Could Not Verify",
        cls: "high",
        target: `owner-container-${lookupToken}`,
      });
    } else {
      items.push({ label: "Owner", value: "Checking…", cls: "pending", target: `owner-container-${lookupToken}` });
    }

    // 2. RERA
    if (ctx.reraData?.ok) {
      const m = ctx.reraData.matched_count || 0;
      const n = ctx.reraData.nearby_count || 0;
      items.push({
        label: "RERA",
        value: m > 0 ? "Registered" : `${n} Nearby`,
        cls: m > 0 ? "info" : "ok",
        target: `rera-container-${lookupToken}`,
      });
    } else if (ctx.reraError) {
      items.push({ label: "RERA", value: "Could Not Verify", cls: "warn", target: `rera-container-${lookupToken}` });
    } else {
      items.push({ label: "RERA", value: "Checking…", cls: "pending", target: `rera-container-${lookupToken}` });
    }

    // 3. Zoning
    if (ctx.zoningData) {
      if (ctx.zoningData.matched && ctx.zoningData.zones?.length) {
        items.push({
          label: "Zoning",
          value: ctx.zoningData.zones[0].category,
          cls: "info",
          target: `zoning-container-${lookupToken}`,
        });
      } else {
        items.push({
          label: "Zoning",
          value: ctx.zoningData.warning ? "Could Not Verify" : "Not Found",
          cls: "warn",
          target: `zoning-container-${lookupToken}`,
        });
      }
    } else {
      items.push({ label: "Zoning", value: "Checking…", cls: "pending", target: `zoning-container-${lookupToken}` });
    }

    // 4. Conversion (90-A)
    const conv = analyzeConversionStatus(ctx);
    items.push({
      label: "90-A Conv.",
      value: conv?.label || "Could Not Verify",
      cls:
        conv?.status === "converted"
          ? "ok"
          : conv?.status === "restricted"
            ? "high"
            : conv?.status === "pending"
              ? "pending"
              : "warn",
      target: `conversion-container-${lookupToken}`,
    });

    // 5. Court Disputes (RCMS)
    if (ctx.courtData) {
      if (ctx.courtData.checked) {
        const cc = ctx.courtData.case_count || 0;
        items.push({
          label: "RCMS Courts",
          value: cc > 0 ? `${cc} Dispute${cc > 1 ? "s" : ""}` : "0 Cases",
          cls: cc > 0 ? "high" : "ok",
          target: `courts-container-${lookupToken}`,
        });
      } else {
        items.push({
          label: "RCMS Courts",
          value: "Could Not Verify",
          cls: "warn",
          target: `courts-container-${lookupToken}`,
        });
      }
    } else if (ctx.ownerError || (ctx.ownerData && !ctx.ownerData.village_hi)) {
      items.push({
        label: "RCMS Courts",
        value: "Could Not Verify",
        cls: "warn",
        target: `courts-container-${lookupToken}`,
      });
    } else {
      items.push({ label: "RCMS Courts", value: "Checking…", cls: "pending", target: `courts-container-${lookupToken}` });
    }

    // 6. Past Deeds (e-Panjiyan)
    const deedCnt = (ctx.deedNotes || []).filter((n) => (n.category || "deed") === "deed").length;
    items.push({
      label: "Deeds",
      value: deedCnt > 0 ? `${deedCnt} Logged` : "Manual / Captcha",
      cls: deedCnt > 0 ? "ok" : "warn",
      target: `epanjiyan-container-${lookupToken}`,
    });

    // 7. Min Rate (DLC)
    if (ctx.dlcData) {
      items.push({
        label: "Min Rate",
        value: ctx.dlcData.verified
          ? `₹${Math.round(ctx.dlcData.rate_per_sqm).toLocaleString("en-IN")}/m²`
          : "Could Not Verify",
        cls: ctx.dlcData.verified ? "ok" : "warn",
        target: `dlc-container-${lookupToken}`,
      });
    } else {
      items.push({ label: "Min Rate", value: "Checking…", cls: "pending", target: `dlc-container-${lookupToken}` });
    }

    // 8. Upcoming Govt Projects
    if (ctx.govtData?.ok) {
      const gc = ctx.govtData.nearby_count || 0;
      items.push({
        label: "Govt Infra",
        value: gc > 0 ? `${gc} Nearby` : "0 Nearby",
        cls: gc > 0 ? "info" : "ok",
        target: `govt-container-${lookupToken}`,
      });
    } else if (ctx.govtError) {
      items.push({ label: "Govt Infra", value: "Could Not Verify", cls: "warn", target: `govt-container-${lookupToken}` });
    } else {
      items.push({ label: "Govt Infra", value: "Checking…", cls: "pending", target: `govt-container-${lookupToken}` });
    }

    el.innerHTML = items
      .map(
        (it) => `
          <button type="button" class="summary-chip st-${it.cls}" data-jump-target="${escapeHtml(it.target)}" title="Jump to ${escapeHtml(it.label)}">
            <span class="sum-k">${escapeHtml(it.label)}</span>
            <span class="sum-v">${escapeHtml(it.value)}</span>
          </button>
        `
      )
      .join("");

    el.querySelectorAll("[data-jump-target]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = document.getElementById(btn.dataset.jumpTarget);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  }

  function analyzeConversionStatus(ctx) {
    if (!ctx) return null;
    const ownerData = ctx.ownerData;
    const reraData = ctx.reraData;
    const zoningData = ctx.zoningData;
    const rawCombined = `${ownerData?.land_type || ""} ${ownerData?.raw_info || ""} ${(ownerData?.owners || []).join(" ")}`.trim();
    const reraMatched = reraData?.matched_projects || [];
    const zoneCat = zoningData?.matched && zoningData.zones?.length ? zoningData.zones[0].category : "";
    const zoneBucket = zoningData?.matched && zoningData.zones?.length ? zoningData.zones[0].bucket : "";

    if (reraMatched.length > 0) {
      const rp = reraMatched[0];
      return {
        status: "converted",
        label: "Converted / Approved (RERA)",
        summary: `Registered under RERA (${rp.registration_no || rp.name}) as ${rp.category || "Project"}, which requires prior 90-A conversion and layout approval.`,
        signals: ["RERA registration verified", zoneCat ? `Master Plan: ${zoneCat}` : ""].filter(Boolean),
      };
    }

    if (ownerData?.deal_risk?.category?.includes("Government") || ownerData?.deal_risk?.category?.includes("Pasture") || ownerData?.deal_risk?.category?.includes("Road")) {
      return {
        status: "restricted",
        label: "Govt / Common Land",
        summary: "Recorded as Government, Pasture (Charagah), or Common land — Section 90-A private conversion is not applicable.",
        signals: [ownerData.deal_risk.category, ownerData.land_type ? `Class: ${ownerData.land_type}` : ""].filter(Boolean),
      };
    }

    if (ownerData?.deal_risk?.is_public_entity) {
      return {
        status: "scheme",
        label: "Authority / Urban Body",
        summary: `Held by ${ownerData.owners?.[0] || "urban authority"} — check JDA/UDA scheme allotment, patta, or auction records.`,
        signals: [ownerData.deal_risk.category, zoneCat ? `Master Plan: ${zoneCat}` : ""].filter(Boolean),
      };
    }

    if (/(आबादी|अकृषि|गै\.?मु\.?\s*आवासीय|गैर\s*मुमकिन\s*आवासीय|वाणिज्यिक|औद्योगिक|90[\s\-]*[aअ]|पट्टा|कॉलोनी)/i.test(rawCombined)) {
      return {
        status: "converted",
        label: "Non-Agri / Converted",
        summary: "Jamabandi / Bhu Naksha indicates Abadi, Non-Agricultural, Residential/Commercial, or Scheme classification.",
        signals: [ownerData?.land_type ? `Class: ${ownerData.land_type}` : "Abadi / Non-Agri text detected", zoneCat ? `Master Plan: ${zoneCat}` : ""].filter(Boolean),
      };
    }

    if (ownerData?.ok) {
      const restrictedZone = /green|eco|water|road|infra/i.test(zoneBucket);
      return {
        status: restrictedZone ? "restricted" : "agricultural",
        label: restrictedZone ? "Agricultural · Zone Restricted" : "Agricultural (Verify 90-A)",
        summary: restrictedZone
          ? `Private revenue parcel falling in ${zoneCat} under the Master Plan — 90-A residential/commercial conversion is generally restricted.`
          : `Private revenue parcel${ownerData.land_type ? ` (${ownerData.land_type})` : ""}. If buying for urban/plotted development, verify a valid Section 90-A order & approved layout.`,
        signals: [
          ownerData.land_type ? `Class: ${ownerData.land_type}` : "Private Khatedari",
          zoneCat ? `Master Plan: ${zoneCat}` : "",
        ].filter(Boolean),
      };
    }

    if (ctx.ownerError) {
      return {
        status: "unverified",
        label: "Could Not Verify",
        summary: "Could not verify 90-A / CLU conversion status automatically because Bhu Naksha ownership/land-class lookup did not return a record. Verify directly on JDA/UDA.",
        signals: [zoneCat ? `Master Plan: ${zoneCat}` : ""].filter(Boolean),
      };
    }

    return {
      status: "pending",
      label: "Checking…",
      summary: "Waiting for Bhu Naksha, RERA, and Master Plan signals.",
      signals: [],
    };
  }

  function renderConversionSection(lookupToken) {
    if (!currentParcelContext || currentParcelContext.lookupToken !== lookupToken) return;
    const container = document.getElementById(`conversion-container-${lookupToken}`);
    if (!container) return;

    const p = currentParcelContext.props || {};
    const city = (currentParcelContext.lngLat?.lat ?? 26) < 25.6 ? "udaipur" : "jaipur";
    const parcelKey = getParcelKey(p);
    const conv = analyzeConversionStatus(currentParcelContext);
    const convNotes = (currentParcelContext.deedNotes || []).filter((n) => n.category === "conversion");

    const linksHtml =
      city === "udaipur"
        ? `
          <a class="action-btn primary" href="https://www.uitudaipur.org/" target="_blank" rel="noopener">UDA Udaipur &nearr;</a>
          <a class="action-btn" href="https://sso.rajasthan.gov.in/" target="_blank" rel="noopener">SSO 90-A / e-Nagar &nearr;</a>
          <a class="action-btn" href="https://apnakhata.rajasthan.gov.in/" target="_blank" rel="noopener">Apna Khata &nearr;</a>
        `
        : `
          <a class="action-btn primary" href="https://jdaservice.rajasthan.gov.in/" target="_blank" rel="noopener">JDA 90-A / Citizen &nearr;</a>
          <a class="action-btn" href="https://jda.urban.rajasthan.gov.in/content/raj/udh/jda---jaipur/en/about-jda/meeting-minutes/MinutesofLandConversion.html" target="_blank" rel="noopener">90-A Minutes &nearr;</a>
          <a class="action-btn" href="https://jda.urban.rajasthan.gov.in/content/raj/udh/jda---jaipur/en/citizen-service/scheme-and-allottees.html" target="_blank" rel="noopener">JDA Schemes &nearr;</a>
        `;

    const notesHtml = convNotes.length
      ? `<div class="ep-notes-list">
           ${convNotes
             .map(
               (n) => `
                 <div class="ep-note-card st-${escapeHtml(n.status || "deed_logged")}">
                   <div class="ep-note-top">
                     <span class="ep-note-type">${escapeHtml(n.deed_type)}</span>
                     ${n.doc_no ? `<span class="ep-note-doc">#${escapeHtml(n.doc_no)}${n.year ? ` (${escapeHtml(n.year)})` : ""}</span>` : ""}
                     <button type="button" class="ep-note-del" data-del-conv="${escapeHtml(n.id)}" title="Remove entry">&times;</button>
                   </div>
                   ${n.notes ? `<div class="ep-note-line">${escapeHtml(n.notes)}</div>` : ""}
                   <div class="ep-note-foot">${escapeHtml(n.source || (city === "udaipur" ? "UDA" : "JDA"))} · Logged ${escapeHtml(n.created_at || "")}</div>
                 </div>
               `
             )
             .join("")}
         </div>`
      : "";

    container.innerHTML = `
      <div class="owner-header">
        <span class="owner-heading">Conversion Status (90-A / CLU)</span>
        <span class="conv-pill st-${escapeHtml(conv?.status || "pending")}">${escapeHtml(conv?.label || "Check")}</span>
      </div>
      <div class="conv-card st-${escapeHtml(conv?.status || "pending")}">
        <div class="conv-summary">${escapeHtml(conv?.summary || "")}</div>
        ${
          conv?.signals?.length
            ? `<div class="conv-signals">${conv.signals.map((s) => `<span class="mini-badge">${escapeHtml(s)}</span>`).join("")}</div>`
            : ""
        }
      </div>
      <div class="action-row">${linksHtml}</div>
      ${notesHtml}
      <details class="ep-log-details">
        <summary>+ Log 90-A Order / Patta / Application ID</summary>
        <form class="ep-log-form" data-conv-form="1">
          <div class="ep-form-row">
            <select name="deed_type" aria-label="Conversion status type">
              <option value="90-A Approved">90-A Approved</option>
              <option value="Patta / Lease Issued">Patta / Lease Issued</option>
              <option value="90-A Pending">90-A Pending</option>
              <option value="90-A Rejected / Objection">90-A Rejected / Objection</option>
              <option value="Unconverted Agricultural">Unconverted Agricultural</option>
            </select>
            <input name="doc_no" type="text" placeholder="Order / App ID" />
          </div>
          <div class="ep-form-row">
            <input name="year" type="text" placeholder="Year (e.g. 2025)" />
            <input name="notes" type="text" placeholder="Zone / Remarks" />
          </div>
          <button type="submit" class="action-btn primary" style="width:100%;">Save Conversion Status</button>
        </form>
      </details>
    `;

    container.querySelectorAll("[data-del-conv]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await fetch(
            `/api/deed-notes?key=${encodeURIComponent(parcelKey)}&id=${encodeURIComponent(btn.dataset.delConv)}`,
            { method: "DELETE" }
          );
          const data = await res.json();
          if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
            currentParcelContext.deedNotes = Array.isArray(data.notes) ? data.notes : [];
            renderConversionSection(lookupToken);
          }
          showToast("Conversion record removed.");
        } catch {
          showToast("Could not remove record.");
        }
      });
    });

    const form = container.querySelector("[data-conv-form]");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(form);
        const dt = String(fd.get("deed_type") || "90-A Approved");
        const status = dt.includes("Approved") || dt.includes("Patta")
          ? "clear"
          : dt.includes("Rejected")
            ? "encumbered"
            : "pending_ec";
        try {
          const res = await fetch("/api/deed-notes", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              parcel_key: parcelKey,
              category: "conversion",
              deed_type: dt,
              source: city === "udaipur" ? "UDA Udaipur" : "JDA Jaipur",
              doc_no: String(fd.get("doc_no") || "").trim(),
              year: String(fd.get("year") || "").trim(),
              notes: String(fd.get("notes") || "").trim(),
              status,
            }),
          });
          const data = await res.json();
          if (!data.ok) {
            showToast(data.error || "Enter Order/App ID or remarks.");
            return;
          }
          if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
            currentParcelContext.deedNotes = Array.isArray(data.notes) ? data.notes : [];
            renderConversionSection(lookupToken);
          }
          showToast("Saved conversion status.");
        } catch {
          showToast("Could not save conversion status.");
        }
      });
    }
  }

  async function loadRcmsCourts(lookupToken) {
    if (!currentParcelContext || currentParcelContext.lookupToken !== lookupToken) return;
    const p = currentParcelContext.props || {};
    const ownerData = currentParcelContext.ownerData;
    const villageHi = ownerData?.village_hi || "";
    const khasra = ownerData?.khasra || String(p.KID ?? "").trim();

    if (!villageHi || !khasra) {
      renderCourtsSection(lookupToken);
      return;
    }

    if (courtAbort) courtAbort.abort();
    courtAbort = new AbortController();

    try {
      const res = await fetch("/api/courts/rcms", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: courtAbort.signal,
        body: JSON.stringify({
          district: String(p.DISTRICT ?? ""),
          tehsil: String(p.TEHSIL ?? ""),
          village_hi: villageHi,
          khasra,
          gisinfo: ownerData?.gisinfo || "",
        }),
      });
      const data = await res.json();
      if (lookupToken !== activeLookupToken || !currentParcelContext) return;
      currentParcelContext.courtData = data;
      renderSummaryStrip(lookupToken);
      renderCourtsSection(lookupToken);
    } catch (err) {
      if (err.name === "AbortError" || lookupToken !== activeLookupToken) return;
      if (currentParcelContext) {
        currentParcelContext.courtData = { ok: false, checked: false, error: err.message };
        renderSummaryStrip(lookupToken);
        renderCourtsSection(lookupToken);
      }
    }
  }

  function renderCourtsSection(lookupToken) {
    if (!currentParcelContext || currentParcelContext.lookupToken !== lookupToken) return;
    const container = document.getElementById(`courts-container-${lookupToken}`);
    if (!container) return;

    const p = currentParcelContext.props || {};
    const ownerData = currentParcelContext.ownerData;
    const rcms = currentParcelContext.courtData;
    const city = (currentParcelContext.lngLat?.lat ?? 26) < 25.6 ? "udaipur" : "jaipur";
    const parcelKey = getParcelKey(p);

    const owners = ownerData?.owners?.length ? ownerData.owners : [];
    const selectedIdx = currentParcelContext.courtOwnerIdx || 0;
    const activeOwner = owners[selectedIdx] || owners[0] || "";

    let rcmsHtml = `<div class="owner-loading"><span class="spinner"></span><span>Checking live Revenue Courts (RCMS) by Khasra…</span></div>`;
    let rcmsBadge = `<span class="owner-tag">RCMS + eCourts</span>`;

    if (rcms) {
      if (rcms.checked && rcms.case_count > 0) {
        rcmsBadge = `<span class="conv-pill st-restricted">${rcms.case_count} RCMS Case${rcms.case_count > 1 ? "s" : ""}</span>`;
        rcmsHtml = `
          <div class="court-cases-list">
            ${rcms.cases
              .map(
                (c) => `
                  <div class="court-case-card">
                    <div class="court-case-top">
                      <span class="court-case-no">Case ${escapeHtml(c.case_no)}</span>
                      <span class="court-case-date">${escapeHtml(c.filing_date)}</span>
                    </div>
                    <div class="court-case-parties">${escapeHtml(c.plaintiff)} <span>vs</span> ${escapeHtml(c.respondent)}</div>
                    <div class="court-case-meta">${escapeHtml(c.court_name)}${c.khasra ? ` · Khasra ${escapeHtml(c.khasra)}` : ""}</div>
                  </div>
                `
              )
              .join("")}
          </div>
        `;
      } else if (rcms.checked) {
        rcmsBadge = `<span class="conv-pill st-converted">0 RCMS Cases</span>`;
        rcmsHtml = `
          <div class="rera-clear-banner">
            <span class="rera-clear-dot"></span>
            <span>No live Revenue Court (RCMS) dispute found on Khasra ${escapeHtml(rcms.khasra)} in ${escapeHtml(rcms.village_hi || "this village")}${rcms.village_case_khasras ? ` (${rcms.village_case_khasras} other Khasras in village have cases)` : ""}.</span>
          </div>
        `;
      } else {
        rcmsBadge = `<span class="conv-pill st-unverified">Could Not Verify</span>`;
        rcmsHtml = `<div class="owner-msg error">${escapeHtml(rcms.error || rcms.note || "Could not find or match this village on RCMS automatically — verify directly via RCMS Portal below.")}</div>`;
      }
    } else if (currentParcelContext.ownerError) {
      rcmsBadge = `<span class="conv-pill st-unverified">Could Not Verify</span>`;
      rcmsHtml = `<div class="owner-msg error">Could not verify Revenue Court (RCMS) disputes because Bhu Naksha village lookup failed. Use RCMS Portal below to check manually.</div>`;
    } else if (ownerData && !ownerData.village_hi) {
      rcmsBadge = `<span class="conv-pill st-unverified">Could Not Verify</span>`;
      rcmsHtml = `<div class="owner-msg error">Could not verify Revenue Court (RCMS) disputes — Hindi village name was not returned by Bhu Naksha.</div>`;
    }

    const ownerPills =
      owners.length > 1
        ? `<div class="ep-owner-pills">
             ${owners
               .slice(0, 8)
               .map(
                 (n, idx) =>
                   `<button type="button" class="ep-owner-pill ${idx === selectedIdx ? "active" : ""}" data-court-owner-idx="${idx}">${escapeHtml(n)}</button>`
               )
               .join("")}
           </div>`
        : "";

    const hcUrl = city === "udaipur" ? "https://hcraj.nic.in/cishcraj-jdp/" : "https://hcraj.nic.in/cishcraj-jp/";
    const hcLabel = city === "udaipur" ? "High Court Jodhpur" : "High Court Jaipur";

    const courtNotes = (currentParcelContext.deedNotes || []).filter((n) => n.category === "court");
    const notesHtml = courtNotes.length
      ? `<div class="ep-notes-list">
           ${courtNotes
             .map(
               (n) => `
                 <div class="ep-note-card st-${escapeHtml(n.status || "deed_logged")}">
                   <div class="ep-note-top">
                     <span class="ep-note-type">${escapeHtml(n.deed_type)}</span>
                     ${n.doc_no ? `<span class="ep-note-doc">#${escapeHtml(n.doc_no)}</span>` : ""}
                     <button type="button" class="ep-note-del" data-del-court="${escapeHtml(n.id)}" title="Remove entry">&times;</button>
                   </div>
                   ${n.parties ? `<div class="ep-note-line"><strong>Parties:</strong> ${escapeHtml(n.parties)}</div>` : ""}
                   ${n.notes ? `<div class="ep-note-line">${escapeHtml(n.notes)}</div>` : ""}
                   <div class="ep-note-foot">${escapeHtml(n.source || "eCourts")} · Logged ${escapeHtml(n.created_at || "")}</div>
                 </div>
               `
             )
             .join("")}
         </div>`
      : "";

    container.innerHTML = `
      <div class="owner-header">
        <span class="owner-heading">Court Disputes (RCMS &amp; eCourts)</span>
        ${rcmsBadge}
      </div>
      ${rcmsHtml}

      <div class="ep-packet" style="margin-top:8px;">
        <div class="ep-packet-head">
          <span>Civil &amp; High Court Party Search</span>
          ${
            activeOwner
              ? `<button type="button" class="ep-copy-all" data-court-copy="${escapeHtml(activeOwner)}">Copy Party</button>`
              : ""
          }
        </div>
        <div class="ep-row">
          <span class="ep-k">Party / Owner</span>
          <span class="ep-v">${activeOwner ? escapeHtml(activeOwner) : "<em>Loading owner…</em>"}</span>
        </div>
        ${ownerPills}
        <div class="ep-hint">
          eCourts &amp; High Court require solving an image Captcha by Party Name (${escapeHtml(cleanValue(p.DISTRICT))} District).
        </div>
      </div>

      <div class="action-row ep-links">
        <a class="action-btn primary" href="https://services.ecourts.gov.in/ecourtindia_v6/?p=casestatus/index" target="_blank" rel="noopener">eCourts Party Search &nearr;</a>
        <a class="action-btn" href="${hcUrl}" target="_blank" rel="noopener">${hcLabel} &nearr;</a>
        <a class="action-btn" href="https://gcms.rajasthan.gov.in/gcmsportal/RcmsCaseSearch.aspx" target="_blank" rel="noopener">RCMS Portal &nearr;</a>
      </div>

      ${notesHtml}
      <details class="ep-log-details">
        <summary>+ Log Civil / High Court Case Check</summary>
        <form class="ep-log-form" data-court-form="1">
          <div class="ep-form-row">
            <select name="deed_type" aria-label="Court dispute status">
              <option value="eCourts Clear (No Case)">eCourts Clear (No Case)</option>
              <option value="Civil Suit Pending">Civil Suit Pending</option>
              <option value="High Court Stay / Writ">High Court Stay / Writ</option>
              <option value="Revenue Court Dispute">Revenue Court Dispute</option>
            </select>
            <input name="doc_no" type="text" placeholder="CNR / Case No." />
          </div>
          <input name="parties" type="text" placeholder="Petitioner vs Respondent" />
          <input name="notes" type="text" placeholder="Court name / Next date / Remarks" />
          <button type="submit" class="action-btn primary" style="width:100%;">Save Court Check</button>
        </form>
      </details>
    `;

    const copyBtn = container.querySelector("[data-court-copy]");
    if (copyBtn) {
      copyBtn.addEventListener("click", () => {
        copyTextWithToast(copyBtn.dataset.courtCopy, "party name");
      });
    }

    container.querySelectorAll("[data-court-owner-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!currentParcelContext) return;
        currentParcelContext.courtOwnerIdx = Number(btn.dataset.courtOwnerIdx) || 0;
        renderCourtsSection(lookupToken);
      });
    });

    container.querySelectorAll("[data-del-court]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await fetch(
            `/api/deed-notes?key=${encodeURIComponent(parcelKey)}&id=${encodeURIComponent(btn.dataset.delCourt)}`,
            { method: "DELETE" }
          );
          const data = await res.json();
          if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
            currentParcelContext.deedNotes = Array.isArray(data.notes) ? data.notes : [];
            renderCourtsSection(lookupToken);
          }
          showToast("Court record removed.");
        } catch {
          showToast("Could not remove record.");
        }
      });
    });

    const form = container.querySelector("[data-court-form]");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(form);
        const dt = String(fd.get("deed_type") || "Civil Suit Pending");
        const status = dt.includes("Clear") ? "clear" : "encumbered";
        try {
          const res = await fetch("/api/deed-notes", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              parcel_key: parcelKey,
              category: "court",
              deed_type: dt,
              source: dt.includes("High Court") ? hcLabel : "eCourts",
              doc_no: String(fd.get("doc_no") || "").trim(),
              parties: String(fd.get("parties") || "").trim(),
              notes: String(fd.get("notes") || "").trim(),
              status,
            }),
          });
          const data = await res.json();
          if (!data.ok) {
            showToast(data.error || "Enter Case No., parties, or remarks.");
            return;
          }
          if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
            currentParcelContext.deedNotes = Array.isArray(data.notes) ? data.notes : [];
            renderCourtsSection(lookupToken);
          }
          showToast("Saved court check to parcel dossier.");
        } catch {
          showToast("Could not save court check.");
        }
      });
    }
  }

  function formatInr(amount) {
    const n = Number(amount);
    if (!Number.isFinite(n) || n <= 0) return "—";
    if (n >= 10000000) return `₹${(n / 10000000).toFixed(2)} Cr`;
    if (n >= 100000) return `₹${(n / 100000).toFixed(2)} Lakh`;
    return `₹${Math.round(n).toLocaleString("en-IN")}`;
  }

  function getParcelAreaSqm(props, lngLat, ownerData) {
    const rorSqm = Number(ownerData?.deal_risk?.ror_area_sqm);
    if (Number.isFinite(rorSqm) && rorSqm > 0) return { sqm: rorSqm, source: "Official ROR" };
    const raw = Number(props?.["SHAPE.AREA"]);
    if (Number.isFinite(raw) && raw > 0 && lngLat) {
      const cosLat = Math.cos((lngLat.lat * Math.PI) / 180);
      return { sqm: raw * cosLat * cosLat, source: "Map Geometry" };
    }
    return { sqm: null, source: "" };
  }

  function renderDlcSection(container, data, props, lngLat, lookupToken) {
    const parcelKey = getParcelKey(props);
    const areaInfo = getParcelAreaSqm(props, lngLat, currentParcelContext?.ownerData);
    const areaSqm = areaInfo.sqm;
    const areaText = areaSqm
      ? `${Math.round(areaSqm).toLocaleString()} m² (${Math.round(areaSqm * 1.19599).toLocaleString()} sq.yd · ${(areaSqm / 2529.29).toFixed(3)} bigha)`
      : "Not available";

    const verifiedHtml = data?.verified
      ? `
        <div class="dlc-card">
          <div class="dlc-top">
            <div>
              <div class="dlc-rate-main">₹${Number(data.rate_per_sqm).toLocaleString("en-IN")} <small>/ m²</small></div>
              <div class="dlc-rate-sub">
                ₹${Number(data.rate_per_sqyd).toLocaleString("en-IN")} / sq.yd &middot;
                ₹${Number(data.rate_per_bigha).toLocaleString("en-IN")} / bigha
              </div>
            </div>
            <button type="button" class="ep-note-del" data-del-dlc="1" title="Clear saved DLC rate">&times;</button>
          </div>
          ${
            data.estimated_min_value_inr
              ? `<div class="dlc-val-box">
                   <span>Est. Min Govt Valuation (${escapeHtml(areaInfo.source || "Parcel")}):</span>
                   <strong>${escapeHtml(formatInr(data.estimated_min_value_inr))}</strong>
                 </div>`
              : ""
          }
          <div class="dlc-meta">
            <span>${escapeHtml(data.category || "DLC Rate")}</span>
            ${data.zone_name ? `<span>&middot; ${escapeHtml(data.zone_name)}</span>` : ""}
            <span>&middot; ${escapeHtml(data.source || "e-Panjiyan")}</span>
          </div>
        </div>
      `
      : `
        <div class="owner-msg">
          ${escapeHtml(data?.gis_message || "Could not verify live DLC rate automatically.")}
        </div>
      `;

    container.innerHTML = `
      <div class="owner-header">
        <span class="owner-heading">Min Rate (DLC / Circle Rate)</span>
        <span class="conv-pill ${data?.verified ? "st-converted" : "st-unverified"}">${data?.verified ? "Verified" : "Could Not Verify"}</span>
      </div>
      ${verifiedHtml}
      <div class="dlc-area-line"><strong>Parcel Area:</strong> ${escapeHtml(areaText)}</div>
      <div class="action-row">
        <a class="action-btn primary" href="https://epanjiyan.rajasthan.gov.in/#/public/dlcrate" target="_blank" rel="noopener">e-Panjiyan DLC &nearr;</a>
        <a class="action-btn" href="https://gis.rajasthan.gov.in/DLCInfo/" target="_blank" rel="noopener">Rajasthan GIS DLC &nearr;</a>
      </div>
      <details class="ep-log-details">
        <summary>${data?.verified ? "Update Saved DLC Rate" : "+ Enter & Save Verified DLC Rate"}</summary>
        <form class="ep-log-form" data-dlc-form="1">
          <div class="ep-form-row">
            <input name="rate" type="number" step="any" min="1" placeholder="Rate (₹)" required />
            <select name="unit" aria-label="Rate unit">
              <option value="sqm">per sq.m (m²)</option>
              <option value="sqyd">per sq.yd (Gaj)</option>
              <option value="bigha">per Pucca Bigha</option>
              <option value="ha">per Hectare</option>
            </select>
          </div>
          <div class="ep-form-row">
            <select name="category" aria-label="DLC land category">
              <option value="Residential">Residential</option>
              <option value="Commercial">Commercial</option>
              <option value="Agricultural (Unirrigated)">Agricultural (Unirrigated)</option>
              <option value="Agricultural (Irrigated)">Agricultural (Irrigated)</option>
              <option value="Industrial / Institutional">Industrial / Institutional</option>
            </select>
            <input name="zone_name" type="text" placeholder="DLC Zone / Colony (opt.)" />
          </div>
          <button type="submit" class="action-btn primary" style="width:100%;">Save &amp; Calculate Min Value</button>
        </form>
      </details>
    `;

    const delBtn = container.querySelector("[data-del-dlc]");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        try {
          await fetch(`/api/dlc?key=${encodeURIComponent(parcelKey)}`, { method: "DELETE" });
          loadDlcInfo(container, props, lngLat, lookupToken);
          showToast("Saved DLC rate cleared.");
        } catch {
          showToast("Could not clear DLC rate.");
        }
      });
    }

    const form = container.querySelector("[data-dlc-form]");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(form);
        try {
          const res = await fetch("/api/dlc", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              parcel_key: parcelKey,
              rate: Number(fd.get("rate")),
              unit: String(fd.get("unit") || "sqm"),
              category: String(fd.get("category") || "Residential"),
              zone_name: String(fd.get("zone_name") || "").trim(),
              source: "e-Panjiyan / GIS DLC",
              area_sqm: areaSqm,
            }),
          });
          const saved = await res.json();
          if (!saved.ok) {
            showToast(saved.error || "Invalid DLC rate.");
            return;
          }
          if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
            currentParcelContext.dlcData = saved;
          }
          renderDlcSection(container, saved, props, lngLat, lookupToken);
          renderSummaryStrip(lookupToken);
          showToast("DLC rate & minimum valuation saved.");
        } catch {
          showToast("Could not save DLC rate.");
        }
      });
    }
  }

  async function loadDlcInfo(container, props, lngLat, lookupToken) {
    if (dlcAbort) dlcAbort.abort();
    dlcAbort = new AbortController();
    const parcelKey = getParcelKey(props);
    const areaInfo = getParcelAreaSqm(props, lngLat, currentParcelContext?.ownerData);
    try {
      const res = await fetch(
        `/api/dlc?key=${encodeURIComponent(parcelKey)}&area_sqm=${encodeURIComponent(areaInfo.sqm || "")}`,
        { signal: dlcAbort.signal }
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (lookupToken !== activeLookupToken) return;
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.dlcData = data;
      }
      renderDlcSection(container, data, props, lngLat, lookupToken);
      renderSummaryStrip(lookupToken);
    } catch (err) {
      if (err.name === "AbortError" || lookupToken !== activeLookupToken) return;
      const fallback = { ok: false, verified: false, gis_message: `Could not verify DLC rate (${err.message}).` };
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.dlcData = fallback;
      }
      renderDlcSection(container, fallback, props, lngLat, lookupToken);
      renderSummaryStrip(lookupToken);
    }
  }

  function renderGovtProjectCardHtml(proj) {
    const lc = proj.lifecycle || "construction";
    const citations = Array.isArray(proj.citations) ? proj.citations : [];
    return `
      <div class="govt-card lc-${escapeHtml(lc)}">
        <div class="rera-match-top">
          <div>
            <div class="govt-agency">${escapeHtml(proj.agency || "Govt Agency")} &middot; ${escapeHtml(proj.sector || "Infra")}</div>
            <div class="rera-match-name">${escapeHtml(proj.name || "Govt Project")}</div>
          </div>
          <span class="govt-status-pill lc-${escapeHtml(lc)}">${escapeHtml(proj.status || "Upcoming")}</span>
        </div>
        <div class="rera-kv-grid" style="margin-top:6px;">
          <span class="rera-k">City</span>
          <span class="rera-v">${escapeHtml(proj.city || "Rajasthan")}</span>
          <span class="rera-k">Est. Cost</span>
          <span class="rera-v">${proj.cost_cr ? `₹${Number(proj.cost_cr).toLocaleString("en-IN")} Cr` : "Not listed"}</span>
          <span class="rera-k">Timeline</span>
          <span class="rera-v">${escapeHtml(proj.timeline || "Not listed")}</span>
        </div>
        ${proj.summary ? `<div class="zoning-note">${escapeHtml(proj.summary)}</div>` : ""}
        <div class="action-row rera-actions">
          ${citations
            .map(
              (c) =>
                `<a class="action-btn" href="${escapeHtml(c.url)}" target="_blank" rel="noopener">${escapeHtml(c.label)} &nearr;</a>`
            )
            .join("")}
          <button type="button" class="action-btn primary" data-govt-fly="${escapeHtml(proj.id)}" data-lat="${escapeHtml(proj.lat)}" data-lng="${escapeHtml(proj.lng)}">Zoom</button>
        </div>
      </div>
    `;
  }

  function renderGovtSection(container, data, lookupToken) {
    const nearby = data?.nearby_projects || [];
    const radiusM = data?.radius_m || state.reraRadiusM;
    const counts = data?.nearby_counts || {};
    const radiusOptions = [500, 1000, 2000, 3000, 5000];

    const summaryParts = [];
    if (counts.construction) summaryParts.push(`${counts.construction} Under Const./Appr.`);
    if (counts.planned) summaryParts.push(`${counts.planned} DPR/Planning`);
    if (counts.operational) summaryParts.push(`${counts.operational} Operational`);

    const listHtml = nearby.length
      ? `<div class="rera-nearby-list">
          ${nearby
            .map(
              (gp) => `
                <div class="rera-nearby-item govt-nearby-item" data-govt-id="${escapeHtml(gp.id)}" data-lat="${escapeHtml(gp.lat)}" data-lng="${escapeHtml(gp.lng)}">
                  <div class="rera-nearby-top">
                    <span class="govt-dot lc-${escapeHtml(gp.lifecycle || "construction")}"></span>
                    <span class="rera-nearby-name">${escapeHtml(gp.name)}</span>
                    <span class="govt-dist-badge">${escapeHtml(formatDistance(gp.distance_m))}</span>
                  </div>
                  <div class="rera-nearby-meta">
                    <span>${escapeHtml(gp.agency)}</span>
                    <span>&middot;</span>
                    <span>${escapeHtml(gp.status)}</span>
                    ${gp.cost_cr ? `<span>&middot;</span><span>₹${Number(gp.cost_cr).toLocaleString("en-IN")} Cr</span>` : ""}
                  </div>
                  <div class="rera-nearby-expand hidden" data-govt-expand="${escapeHtml(gp.id)}">
                    ${renderGovtProjectCardHtml(gp)}
                  </div>
                </div>
              `
            )
            .join("")}
        </div>`
      : `<div class="owner-msg">No upcoming or active Govt infrastructure projects mapped within ${escapeHtml(formatRadiusLabel(radiusM))} of this parcel. Try increasing the radius (2–5 km) to check major corridors.</div>`;

    container.innerHTML = `
      <div class="owner-header">
        <span class="owner-heading">Upcoming Govt Projects (${data?.nearby_count || 0})</span>
        <span class="owner-tag">${escapeHtml(formatRadiusLabel(radiusM))}</span>
      </div>
      <div class="radius-pills sidebar-radius-pills" role="group" aria-label="Adjust nearby Govt projects radius">
        ${radiusOptions
          .map(
            (r) =>
              `<button type="button" data-radius="${r}" class="${r === radiusM ? "active" : ""}">${escapeHtml(formatRadiusLabel(r))}</button>`
          )
          .join("")}
      </div>
      ${summaryParts.length ? `<div class="govt-nearby-summary">${escapeHtml(summaryParts.join(" · "))}</div>` : ""}
      ${listHtml}
    `;

    container.querySelectorAll(".sidebar-radius-pills button").forEach((btn) => {
      btn.addEventListener("click", () => setReraRadius(Number(btn.dataset.radius) || 1000));
    });

    container.querySelectorAll("[data-govt-fly]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const lat = Number(btn.dataset.lat);
        const lng = Number(btn.dataset.lng);
        if (map && Number.isFinite(lat) && Number.isFinite(lng)) {
          setReraHighlight({ lat, lng });
          map.flyTo({ center: [lng, lat], zoom: Math.max(map.getZoom(), 14.5), speed: 1.4 });
        }
      });
    });

    container.querySelectorAll(".govt-nearby-item").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("a, button")) return;
        const gid = row.dataset.govtId;
        const lat = Number(row.dataset.lat);
        const lng = Number(row.dataset.lng);
        const expandEl = row.querySelector(`[data-govt-expand="${gid}"]`);
        if (map && Number.isFinite(lat) && Number.isFinite(lng)) {
          setReraHighlight({ lat, lng });
          map.flyTo({ center: [lng, lat], zoom: Math.max(map.getZoom(), 14.2), speed: 1.4 });
        }
        if (!expandEl) return;
        const willOpen = expandEl.classList.contains("hidden");
        container.querySelectorAll("[data-govt-expand]").forEach((el) => el.classList.add("hidden"));
        container.querySelectorAll(".govt-nearby-item").forEach((el) => el.classList.remove("expanded"));
        if (willOpen) {
          row.classList.add("expanded");
          expandEl.classList.remove("hidden");
        }
      });
    });
  }

  async function loadGovtInfo(container, lngLat, lookupToken) {
    if (govtAbort) govtAbort.abort();
    govtAbort = new AbortController();
    try {
      const res = await fetch("/api/govt/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: govtAbort.signal,
        body: JSON.stringify({
          lat: lngLat.lat,
          lng: lngLat.lng,
          radius_m: state.reraRadiusM,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (lookupToken !== activeLookupToken) return;
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.govtData = data;
        currentParcelContext.govtError = "";
      }
      renderGovtSection(container, data, lookupToken);
      renderSummaryStrip(lookupToken);
    } catch (err) {
      if (err.name === "AbortError" || lookupToken !== activeLookupToken) return;
      if (currentParcelContext && currentParcelContext.lookupToken === lookupToken) {
        currentParcelContext.govtError = err.message;
      }
      container.innerHTML = `
        <div class="owner-header">
          <span class="owner-heading">Upcoming Govt Projects</span>
          <span class="conv-pill st-unverified">Could Not Verify</span>
        </div>
        <div class="owner-msg error">Could not load Govt projects (${escapeHtml(err.message)}).</div>
      `;
      renderSummaryStrip(lookupToken);
    }
  }

  function selectStandaloneGovtFeature(feature, lngLat) {
    if (!feature) return;
    if (ownerAbort) { ownerAbort.abort(); ownerAbort = null; }
    if (reraAbort) { reraAbort.abort(); reraAbort = null; }
    if (zoningAbort) { zoningAbort.abort(); zoningAbort = null; }
    if (courtAbort) { courtAbort.abort(); courtAbort = null; }
    if (govtAbort) { govtAbort.abort(); govtAbort = null; }
    if (dlcAbort) { dlcAbort.abort(); dlcAbort = null; }
    if (map && state.selectedId != null) {
      map.setFeatureState(
        { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: state.selectedId },
        { selected: false }
      );
      state.selectedId = null;
    }

    const p = feature.properties || {};
    let citations = p.citations;
    if (typeof citations === "string") {
      try { citations = JSON.parse(citations); } catch { citations = []; }
    }
    const proj = { ...p, citations: Array.isArray(citations) ? citations : [] };
    activeLookupToken++;
    currentParcelContext = null;
    updateRadiusCircle(null, state.reraRadiusM);
    setReraHighlight({ lat: proj.lat || lngLat.lat, lng: proj.lng || lngLat.lng });

    inspectorClearBtn.classList.remove("hidden");
    inspectorBody.scrollTop = 0;
    inspectorBody.innerHTML = `
      <div class="popup-title">
        <span class="popup-khasra">${escapeHtml(proj.name || "Govt Project")}</span>
        <span class="govt-status-pill lc-${escapeHtml(proj.lifecycle || "construction")}">GOVT INFRA</span>
      </div>
      <div class="rera-section">
        ${renderGovtProjectCardHtml(proj)}
      </div>
      <div class="popup-note">
        Zoom in (z15+) and click any cadastral parcel near this corridor to inspect Bhu Naksha ownership, DLC rate, and distance to this project.
      </div>
    `;
    inspectorBody.querySelectorAll("[data-govt-fly]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const lat = Number(proj.lat || lngLat.lat);
        const lng = Number(proj.lng || lngLat.lng);
        if (map) map.flyTo({ center: [lng, lat], zoom: 14.8, speed: 1.4 });
      });
    });
  }

  function selectPlotFeature(feature, lngLat) {
    if (!map || !feature) return;
    if (state.selectedId != null) {
      map.setFeatureState(
        { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: state.selectedId },
        { selected: false }
      );
    }

    const fid = feature.id ?? feature.properties?.OGC_FID;
    if (fid != null) {
      state.selectedId = fid;
      map.setFeatureState(
        { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: fid },
        { selected: true }
      );
    }

    const p = feature.properties || {};
    const parcelBbox = getFeatureBbox(feature.geometry);
    const lookupToken = ++activeLookupToken;
    currentParcelContext = {
      feature,
      props: p,
      lngLat,
      parcelBbox,
      lookupToken,
      ownerData: null,
      ownerError: "",
      reraData: null,
      reraError: "",
      zoningData: null,
      courtData: null,
      govtData: null,
      govtError: "",
      dlcData: null,
      deedNotes: [],
      epOwnerIdx: 0,
      courtOwnerIdx: 0,
    };
    setReraHighlight(null);
    updateRadiusCircle(lngLat, state.reraRadiusM);

    inspectorClearBtn.classList.remove("hidden");
    inspectorBody.scrollTop = 0;
    inspectorBody.innerHTML = `
      <div class="popup-title">
        <span class="popup-khasra">Khasra ${escapeHtml(cleanValue(p.KID))}</span>
        <span class="popup-title-badges">
          <span id="parcel-rera-badge-${lookupToken}" class="parcel-rera-badge hidden"></span>
          <span class="popup-badge">${escapeHtml(cleanValue(p.DISTRICT))}</span>
        </span>
      </div>
      <div class="popup-grid">
        <span class="popup-key">Village / Area</span>
        <span class="popup-val">${escapeHtml(cleanValue(p.VNAME_E))}</span>
        <span class="popup-key">Tehsil</span>
        <span class="popup-val">${escapeHtml(cleanValue(p.TEHSIL))}</span>
        <span class="popup-key">Bhu Code</span>
        <span class="popup-val">${escapeHtml(cleanValue(p.BHUCODE))}</span>
        <span class="popup-key">NIC Village</span>
        <span class="popup-val">${escapeHtml(cleanValue(p.VILL_CODE_NIC))}</span>
        <span class="popup-key">Approx. Area</span>
        <span class="popup-val">${escapeHtml(formatArea(p["SHAPE.AREA"], lngLat.lat))}</span>
        <span class="popup-key">OGC FID</span>
        <span class="popup-val">${escapeHtml(cleanValue(p.OGC_FID))}</span>
      </div>
      <div id="summary-strip-${lookupToken}" class="summary-strip"></div>
      <div id="rera-container-${lookupToken}" class="rera-section">
        <div class="owner-header">
          <span class="owner-heading">RERA Projects (${escapeHtml(formatRadiusLabel(state.reraRadiusM))})</span>
        </div>
        <div class="owner-loading">
          <span class="spinner"></span>
          <span>Checking RERA registration &amp; nearby projects…</span>
        </div>
      </div>
      <div id="zoning-container-${lookupToken}" class="zoning-section">
        <div class="owner-header">
          <span class="owner-heading">Master Plan / Zoning</span>
        </div>
        <div class="owner-loading">
          <span class="spinner"></span>
          <span>Checking Master Plan land-use zone…</span>
        </div>
      </div>
      <div id="owner-container-${lookupToken}" class="owner-section">
        <div class="owner-header">
          <span class="owner-heading">Ownership (Bhu Naksha)</span>
        </div>
        <div class="owner-loading">
          <span class="spinner"></span>
          <span>Fetching owner from Bhu Naksha…</span>
        </div>
      </div>
      <div id="dlc-container-${lookupToken}" class="dlc-section">
        <div class="owner-header">
          <span class="owner-heading">Min Rate (DLC / Circle Rate)</span>
        </div>
        <div class="owner-loading">
          <span class="spinner"></span>
          <span>Checking Rajasthan DLC rate…</span>
        </div>
      </div>
      <div id="govt-container-${lookupToken}" class="govt-section">
        <div class="owner-header">
          <span class="owner-heading">Upcoming Govt Projects (${escapeHtml(formatRadiusLabel(state.reraRadiusM))})</span>
        </div>
        <div class="owner-loading">
          <span class="spinner"></span>
          <span>Checking nearby JDA / NHAI / Metro / PPP projects…</span>
        </div>
      </div>
      <div id="conversion-container-${lookupToken}" class="conversion-section"></div>
      <div id="courts-container-${lookupToken}" class="courts-section"></div>
      <div id="epanjiyan-container-${lookupToken}" class="epanjiyan-section"></div>
      <div class="popup-note">
        Approx. map area adjusted from EPSG:3857 geometry. Owner details are fetched live from Bhu Naksha Rajasthan; RERA records from Rajdharaa RERA GIS &amp; Rajasthan RERA; Revenue Courts live via RCMS; past deeds &amp; civil suits via e-Panjiyan / eCourts.
      </div>
    `;

    renderSummaryStrip(lookupToken);
    renderConversionSection(lookupToken);
    renderCourtsSection(lookupToken);
    renderEpanjiyanSection(lookupToken);
    loadDeedNotes(lookupToken);
    const ownerContainer = document.getElementById(`owner-container-${lookupToken}`);
    if (ownerContainer) {
      loadOwnerInfo(ownerContainer, p, lngLat, lookupToken);
    }
    const reraContainer = document.getElementById(`rera-container-${lookupToken}`);
    if (reraContainer) {
      loadReraInfo(reraContainer, p, lngLat, parcelBbox, lookupToken);
    }
    const zoningContainer = document.getElementById(`zoning-container-${lookupToken}`);
    if (zoningContainer) {
      loadZoningInfo(zoningContainer, p, lngLat, lookupToken);
    }
    const dlcContainer = document.getElementById(`dlc-container-${lookupToken}`);
    if (dlcContainer) {
      loadDlcInfo(dlcContainer, p, lngLat, lookupToken);
    }
    const govtContainer = document.getElementById(`govt-container-${lookupToken}`);
    if (govtContainer) {
      loadGovtInfo(govtContainer, lngLat, lookupToken);
    }
  }

  function getFeatureCenter(geom) {
    let minLng = Infinity;
    let minLat = Infinity;
    let maxLng = -Infinity;
    let maxLat = -Infinity;

    function visit(coords) {
      if (!Array.isArray(coords) || coords.length === 0) return;
      if (typeof coords[0] === "number") {
        if (coords[0] < minLng) minLng = coords[0];
        if (coords[0] > maxLng) maxLng = coords[0];
        if (coords[1] < minLat) minLat = coords[1];
        if (coords[1] > maxLat) maxLat = coords[1];
      } else {
        coords.forEach(visit);
      }
    }

    visit(geom?.coordinates);
    if (!Number.isFinite(minLng)) return null;
    return { lng: (minLng + maxLng) / 2, lat: (minLat + maxLat) / 2 };
  }

  function searchKhasraInView() {
    if (!map || !map.getLayer("plots-fill")) return;
    const query = searchInput.value.trim().toLowerCase();
    if (!query) {
      showToast("Enter a Khasra ID (for example: 270 or 292/445)");
      return;
    }

    const features = map.queryRenderedFeatures({ layers: ["plots-fill"] });
    const exactMatch = features.find(
      (f) => String(f.properties?.KID ?? "").trim().toLowerCase() === query
    );
    const partialMatch =
      exactMatch ||
      features.find((f) =>
        String(f.properties?.KID ?? "").trim().toLowerCase().includes(query)
      );

    if (!partialMatch) {
      showToast(`No Khasra "${query}" found in current view. Zoom in or pan to the village.`);
      return;
    }

    const center = getFeatureCenter(partialMatch.geometry) || map.getCenter();
    map.flyTo({ center: [center.lng, center.lat], zoom: Math.max(map.getZoom(), 17) });
    selectPlotFeature(partialMatch, center);
    showToast(`Found Khasra ${partialMatch.properties.KID} (${partialMatch.properties.VNAME_E || "Jaipur"})`);
  }

  function initMap(token) {
    mapboxgl.accessToken = token;

    if (map) {
      map.remove();
      map = null;
    }

    map = new mapboxgl.Map({
      container: "map",
      style: state.styleUrl,
      center: INITIAL_CENTER,
      zoom: INITIAL_ZOOM,
      minZoom: 6,
      maxZoom: 20,
      maxBounds: REGION_BOUNDS,
      hash: true,
    });

    map.addControl(new mapboxgl.NavigationControl(), "bottom-right");
    map.addControl(
      new mapboxgl.ScaleControl({ maxWidth: 120, unit: "metric" }),
      "bottom-left"
    );

    map.on("style.load", () => {
      addCadastralLayers();
    });

    map.on("moveend", () => {
      syncActiveCityButton();
      if (state.showZoning) refreshZoningOverlay();
    });

    map.on("zoom", () => {
      zoomReadout.textContent = `z${map.getZoom().toFixed(1)}`;
    });

    map.on("dataloading", (e) => {
      if (e.sourceId === SOURCE_ID) statusText.textContent = "Loading plots…";
    });

    map.on("idle", () => {
      const zoom = map.getZoom();
      if (zoom < 14) {
        statusText.textContent = "Zoom in (z14+) for Khasra IDs";
      } else {
        const count = map.queryRenderedFeatures({ layers: ["plots-fill"] }).length;
        statusText.textContent = `${count.toLocaleString()} plots in view`;
      }
      syncReraParcelHighlights();
    });

    map.on("mousemove", "plots-fill", (e) => {
      map.getCanvas().style.cursor = "pointer";
      const feat = e.features?.[0];
      if (!feat) return;
      const fid = feat.id ?? feat.properties?.OGC_FID;
      if (state.hoveredId != null && state.hoveredId !== fid) {
        map.setFeatureState(
          { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: state.hoveredId },
          { hover: false }
        );
      }
      if (fid != null) {
        state.hoveredId = fid;
        map.setFeatureState(
          { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: fid },
          { hover: true }
        );
      }
    });

    map.on("mouseleave", "plots-fill", () => {
      map.getCanvas().style.cursor = "";
      if (state.hoveredId != null) {
        map.setFeatureState(
          { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id: state.hoveredId },
          { hover: false }
        );
        state.hoveredId = null;
      }
    });

    ["rera-points-circle", "rera-polygons-fill", "govt-points-circle", "govt-lines"].forEach((lid) => {
      map.on("mouseenter", lid, () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", lid, () => {
        map.getCanvas().style.cursor = "";
      });
    });

    map.on("click", (e) => {
      // 1. Prefer cadastral parcel click (loads ALL parcel intelligence layers)
      if (map.getLayer("plots-fill")) {
        const plotHits = map.queryRenderedFeatures(e.point, { layers: ["plots-fill"] });
        if (plotHits.length) {
          selectPlotFeature(plotHits[0], e.lngLat);
          return;
        }
      }
      // 2. Otherwise, check RERA project marker/polygon click
      if (state.showRera) {
        const reraLayers = ["rera-points-circle", "rera-polygons-fill"].filter((id) =>
          map.getLayer(id)
        );
        if (reraLayers.length) {
          const reraHits = map.queryRenderedFeatures(e.point, { layers: reraLayers });
          if (reraHits.length) {
            selectStandaloneReraFeature(reraHits[0], e.lngLat);
            return;
          }
        }
      }
      // 3. Otherwise, check Govt project marker/corridor click
      if (state.showGovt) {
        const govtLayers = ["govt-points-circle", "govt-lines"].filter((id) =>
          map.getLayer(id)
        );
        if (govtLayers.length) {
          const govtHits = map.queryRenderedFeatures(e.point, { layers: govtLayers });
          if (govtHits.length) {
            selectStandaloneGovtFeature(govtHits[0], e.lngLat);
          }
        }
      }
    });

    map.on("error", (e) => {
      if (e?.error?.status === 401) {
        showToast("Invalid Mapbox token. Please check your pk. key.", 4500);
        tokenModal.classList.remove("hidden");
      }
    });

    zoomReadout.textContent = `z${INITIAL_ZOOM.toFixed(1)}`;
  }

  // Event bindings
  document.querySelectorAll("#basemap-group button").forEach((btn) => {
    btn.addEventListener("click", () => {
      document
        .querySelectorAll("#basemap-group button")
        .forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.styleUrl = btn.dataset.style;
      if (map) map.setStyle(state.styleUrl);
    });
  });

  document.querySelectorAll("#plotstyle-group button").forEach((btn) => {
    btn.addEventListener("click", () => {
      document
        .querySelectorAll("#plotstyle-group button")
        .forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.plotMode = btn.dataset.mode;
      opacitySlider.disabled = state.plotMode !== "bhunaksha";
      updateLayerStyles();
    });
  });

  opacitySlider.addEventListener("input", () => {
    const val = Number(opacitySlider.value);
    state.opacity = val / 100;
    opacityValue.textContent = `${val}%`;
    updateLayerStyles();
  });

  showLabelsCheckbox.addEventListener("change", () => {
    state.showLabels = showLabelsCheckbox.checked;
    updateLayerStyles();
  });

  function syncActiveCityButton() {
    if (!map) return;
    const lat = map.getCenter().lat;
    const activeCity = lat < 25.6 ? "udaipur" : "jaipur";
    document.querySelectorAll("#city-switch button").forEach((b) => {
      b.classList.toggle("active", b.dataset.city === activeCity);
    });
  }

  document.querySelectorAll("#city-switch button").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!map) return;
      const preset = CITY_PRESETS[btn.dataset.city];
      if (!preset) return;
      document
        .querySelectorAll("#city-switch button")
        .forEach((b) => b.classList.toggle("active", b === btn));
      areaJump.value = preset.area;
      map.flyTo({ center: preset.center, zoom: preset.zoom, speed: 1.4 });
    });
  });

  districtOnlyCheckbox.addEventListener("change", () => {
    state.districtOnly = districtOnlyCheckbox.checked;
    updateLayerStyles();
  });

  if (showReraCheckbox) {
    showReraCheckbox.addEventListener("change", () => {
      state.showRera = showReraCheckbox.checked;
      updateReraVisibility();
    });
  }

  if (showZoningCheckbox) {
    showZoningCheckbox.addEventListener("change", () => {
      state.showZoning = showZoningCheckbox.checked;
      updateZoningVisibility();
    });
  }

  if (showGovtCheckbox) {
    showGovtCheckbox.addEventListener("change", () => {
      state.showGovt = showGovtCheckbox.checked;
      updateGovtVisibility();
    });
  }

  if (toggleZoningBtn) {
    toggleZoningBtn.addEventListener("click", () => {
      state.showZoning = !state.showZoning;
      updateZoningVisibility();
    });
  }

  if (panelRadiusPills) {
    panelRadiusPills.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextRadius = Number(btn.dataset.radius) || 1000;
        setReraRadius(nextRadius);
      });
    });
  }

  areaJump.addEventListener("change", () => {
    if (!map) return;
    const [lng, lat, zoom] = areaJump.value.split(",").map(Number);
    map.flyTo({ center: [lng, lat], zoom, speed: 1.4 });
    document.querySelectorAll("#city-switch button").forEach((b) => {
      b.classList.toggle("active", b.dataset.city === (lat < 25.6 ? "udaipur" : "jaipur"));
    });
  });

  toggleControlsBtn.addEventListener("click", () => {
    const collapsed = controlsPanel.classList.toggle("collapsed");
    toggleControlsBtn.setAttribute("aria-expanded", String(!collapsed));
  });

  infoBtn.addEventListener("click", () => infoModal.classList.remove("hidden"));
  infoClose.addEventListener("click", () => infoModal.classList.add("hidden"));
  infoModal.addEventListener("click", (e) => {
    if (e.target === infoModal) infoModal.classList.add("hidden");
  });

  tokenBtn.addEventListener("click", () => {
    tokenInput.value = localStorage.getItem(TOKEN_STORAGE_KEY) || "";
    tokenModal.classList.remove("hidden");
  });

  tokenClearBtn.addEventListener("click", () => {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    tokenInput.value = "";
    showToast("Saved Mapbox token cleared.");
  });

  tokenForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const token = tokenInput.value.trim();
    if (!token.startsWith("pk.")) {
      showToast("Please enter a valid Mapbox public token starting with pk.");
      return;
    }
    localStorage.setItem(TOKEN_STORAGE_KEY, token);
    tokenModal.classList.add("hidden");
    initMap(token);
  });

  inspectorClearBtn.addEventListener("click", renderInspectorEmpty);
  window.addEventListener("resize", () => {
    if (map) map.resize();
  });

  searchBtn.addEventListener("click", searchKhasraInView);
  searchInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") searchKhasraInView();
  });

  // Boot
  const savedToken = localStorage.getItem(TOKEN_STORAGE_KEY);
  if (savedToken && savedToken.startsWith("pk.")) {
    initMap(savedToken);
  } else {
    tokenModal.classList.remove("hidden");
  }
})();
