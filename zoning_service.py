#!/usr/bin/env python3
"""Master Plan / Zoning GIS service for Jaipur (JDA MDP-2025) and Udaipur (UDA/UIT).

Uses official Government of Rajasthan Rajdharaa ArcGIS REST services:
  - Token: POST https://rajdharaa.rajasthan.gov.in/RajdharaaCommonWebAPI/api/GenerateGISToken
  - Jaipur MDP-2025: https://gisprod.rajasthan.gov.in/geocode/rest/services/JDA/MasterDevelopmentPlan/MapServer/13
  - Udaipur Master Plan: Auto-discovers Udaipur/UDA/UIT/MasterPlan layers across
    geocode, departmental, and dynamicquery catalogs when Rajdharaa is online.

Caches spatial cells (0.04° × 0.04°) on disk under pipeline/zoning_cache/ so repeated
map pans and offline periods remain fast and responsive.
"""

from pathlib import Path
import json
import math
import threading
import time

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

ROOT = Path(__file__).resolve().parent
ZONING_CACHE_DIR = ROOT / "pipeline" / "zoning_cache"
ZONING_DISCOVERY_PATH = ZONING_CACHE_DIR / "udaipur_endpoint.json"
CELL_SIZE_DEG = 0.04
CELL_TTL = 7 * 24 * 3600  # 7 days (Master Plan layers change infrequently)
TOKEN_TTL = 20 * 60       # Refresh Rajdharaa GIS token every 20 minutes

GIS_TOKEN_URL = "https://rajdharaa.rajasthan.gov.in/RajdharaaCommonWebAPI/api/GenerateGISToken"
JAIPUR_MDP_URL = "https://gisprod.rajasthan.gov.in/geocode/rest/services/JDA/MasterDevelopmentPlan/MapServer/13"

# Category -> (bucket, hex_color, risk_note)
CATEGORY_META = {
    "Residential": ("Residential & Housing", "#eab308", "Permissible for residential development (verify JDA/UDA scheme & road width)."),
    "U1_2025": ("Residential & Housing", "#facc15", "Urbanisable Area U1 (MDP-2025)."),
    "U2 HIZ": ("Residential & Housing", "#f59e0b", "Urbanisable Area U2 High Intensity Zone."),
    "U2 LIZ": ("Residential & Housing", "#fbbf24", "Urbanisable Area U2 Low Intensity Zone."),
    "U3 HIZ": ("Residential & Housing", "#d97706", "Urbanisable Area U3 High Intensity Zone."),
    "U3 LIZ": ("Residential & Housing", "#fcd34d", "Urbanisable Area U3 Low Intensity Zone."),
    "Mixed": ("Mixed Use", "#a855f7", "Mixed Residential/Commercial use."),
    "Commercial": ("Commercial & Industrial", "#3b82f6", "Commercial land-use zone."),
    "Industrial": ("Commercial & Industrial", "#6366f1", "Industrial land-use zone."),
    "Green Areas": ("Green, Open & Eco", "#10b981", "Restricted: Designated Green Area — residential/commercial construction generally not permitted."),
    "Eco-Sensitive Zone": ("Green, Open & Eco", "#059669", "Restricted: Eco-Sensitive Zone — strict environmental/building restrictions apply."),
    "Recreational": ("Green, Open & Eco", "#22c55e", "Restricted: Recreational / Park / Open Space."),
    "Water Bodies": ("Green, Open & Eco", "#06b6d4", "Restricted: Water Body / Nallah / Drainage buffer — non-buildable."),
    "G1": ("Green, Open & Eco", "#16a34a", "Green Zone G1 — restricted open/green belt."),
    "G2": ("Green, Open & Eco", "#15803d", "Green Zone G2 — restricted open/green belt."),
    "G3": ("Green, Open & Eco", "#166534", "Green Zone G3 — restricted open/green belt."),
    "Agriculture Land": ("Agriculture & Rural", "#84cc16", "Agricultural Zone — requires Section 90-A land-use conversion for non-ag use."),
    "Rural": ("Agriculture & Rural", "#a3e635", "Rural Zone — verify peripheral/abadi rules and 90-A conversion."),
    "Public and Semi Public": ("Public & Institutional", "#ec4899", "Public & Semi-Public / Institutional use."),
    "Govt and Semi Government": ("Public & Institutional", "#db2777", "Government / Semi-Government use."),
    "Educational": ("Public & Institutional", "#f472b6", "Educational institutional zone."),
    "Health Services": ("Public & Institutional", "#e11d48", "Health Services institutional zone."),
    "Religious": ("Public & Institutional", "#be185d", "Religious institutional zone."),
    "Road": ("Infrastructure & Transport", "#ef4444", "Restricted: Master Plan Sector / Major Road alignment — check widening/acquisition."),
    "Transportation": ("Infrastructure & Transport", "#f97316", "Transportation / Corridor infrastructure zone."),
    "Public Utilities": ("Infrastructure & Transport", "#64748b", "Public Utilities zone."),
    "Communication": ("Infrastructure & Transport", "#64748b", "Communication infrastructure zone."),
    "Solid Waste Management": ("Infrastructure & Transport", "#475569", "Solid Waste Management facility zone."),
    "Heritage": ("Other & Heritage", "#92400e", "Heritage Zone — special conservation rules apply."),
    "Specific Land Use": ("Other & Heritage", "#78716c", "Specific Land Use — verify exact JDA/UDA notification."),
    "Vacant Land": ("Other & Heritage", "#a8a29e", "Vacant / Unassigned Master Plan pocket."),
    "Others": ("Other & Heritage", "#94a3b8", "Other Master Plan designation."),
}


def _classify_category(raw_cat):
    s = str(raw_cat or "").strip()
    if not s:
        return "Unclassified", "Other & Heritage", "#94a3b8", ""
    if s in CATEGORY_META:
        b, c, n = CATEGORY_META[s]
        return s, b, c, n
    low = s.lower()
    if any(k in low for k in ("resid", "u1", "u2", "u3", "housing", "abadi")):
        return s, "Residential & Housing", "#eab308", "Residential / Urbanisable zone."
    if "mix" in low:
        return s, "Mixed Use", "#a855f7", "Mixed-use zone."
    if "comm" in low:
        return s, "Commercial & Industrial", "#3b82f6", "Commercial zone."
    if "indus" in low:
        return s, "Commercial & Industrial", "#6366f1", "Industrial zone."
    if any(k in low for k in ("eco", "green", "park", "forest", "recreat", "open", "hill")):
        return s, "Green, Open & Eco", "#10b981", "Restricted: Green / Eco / Open zone."
    if any(k in low for k in ("water", "lake", "river", "nallah", "drain", "pond")):
        return s, "Green, Open & Eco", "#06b6d4", "Restricted: Water Body / Drainage zone."
    if any(k in low for k in ("agri", "rural", "crop", "farm")):
        return s, "Agriculture & Rural", "#84cc16", "Agricultural / Rural zone — verify 90-A conversion."
    if any(k in low for k in ("road", "transport", "highway", "rail", "airport", "utilit")):
        return s, "Infrastructure & Transport", "#ef4444", "Restricted: Road / Transport corridor."
    if any(k in low for k in ("public", "govt", "edu", "health", "inst", "relig")):
        return s, "Public & Institutional", "#ec4899", "Public / Institutional zone."
    return s, "Other & Heritage", "#94a3b8", ""


def _point_in_ring(lng, lat, ring):
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (
            lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-15) + xi
        ):
            inside = not inside
        j = i
    return inside


def _point_in_geometry(lng, lat, geom):
    if not geom:
        return False
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon" and coords:
        if not _point_in_ring(lng, lat, coords[0]):
            return False
        return not any(_point_in_ring(lng, lat, h) for h in coords[1:])
    if gtype == "MultiPolygon":
        for poly in coords:
            if poly and _point_in_ring(lng, lat, poly[0]) and not any(_point_in_ring(lng, lat, h) for h in poly[1:]):
                return True
    return False


def _feature_bbox(geom):
    pts = []
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon" and coords:
        pts = coords[0]
    elif gtype == "MultiPolygon":
        for poly in coords:
            if poly and poly[0]:
                pts.extend(poly[0])
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


class ZoningService:
    """Thread-safe Master Plan / Zoning layer service for Jaipur & Udaipur."""

    def __init__(self, cache_dir=ZONING_CACHE_DIR):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._tokens = {}
        self._token_ts = 0.0
        self._cell_cache = {}  # (city, ix, iy) -> (ts, features_list)
        self._udaipur_endpoint = self._load_udaipur_endpoint()

    def _load_udaipur_endpoint(self):
        if ZONING_DISCOVERY_PATH.exists():
            try:
                return json.loads(ZONING_DISCOVERY_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return None

    def _save_udaipur_endpoint(self, info):
        try:
            ZONING_DISCOVERY_PATH.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _get_tokens(self, force=False):
        now = time.time()
        with self._lock:
            if not force and self._tokens and (now - self._token_ts) < TOKEN_TTL:
                return dict(self._tokens)

        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"})
        r = s.post(GIS_TOKEN_URL, data=b"", headers={"Content-Length": "0"}, timeout=15, verify=False)
        r.raise_for_status()
        j = r.json()
        tokens = {
            m["ServiceName"]: m["Token"]
            for m in (j.get("Messages") or [])
            if m.get("ServiceName") and m.get("Token")
        }
        if not tokens:
            raise RuntimeError("No GIS tokens returned by Rajdharaa GenerateGISToken.")
        with self._lock:
            self._tokens = tokens
            self._token_ts = time.time()
        return dict(tokens)

    def _discover_udaipur_endpoint(self):
        """Probe Rajdharaa GIS catalogs for Udaipur Master Plan / Land Use layer."""
        with self._lock:
            if self._udaipur_endpoint is not None:
                return self._udaipur_endpoint

        try:
            tokens = self._get_tokens()
        except Exception:
            return None

        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        found = None

        for svc_name in ("geocode", "departmental", "dynamicquery"):
            tok = tokens.get(svc_name, "")
            base = f"https://gisprod.rajasthan.gov.in/{svc_name}/rest/services"
            try:
                root = s.get(base, params={"f": "json", "token": tok}, timeout=10, verify=False).json()
            except Exception:
                continue

            folders = root.get("folders") or []
            candidate_folders = [
                f for f in folders
                if any(k in f.lower() for k in ("uda", "uit", "udaipur", "udh", "town", "plan", "master", "lsg", "urban"))
            ]
            for folder in candidate_folders:
                try:
                    fj = s.get(f"{base}/{folder}", params={"f": "json", "token": tok}, timeout=10, verify=False).json()
                except Exception:
                    continue
                for svc in fj.get("services") or []:
                    sname = svc.get("name", "")
                    stype = svc.get("type", "MapServer")
                    if not any(k in sname.lower() for k in ("master", "landuse", "zone", "zoning", "mdp", "plan", "udaipur")):
                        continue
                    svc_url = f"{base}/{sname}/{stype}"
                    try:
                        meta = s.get(svc_url, params={"f": "json", "token": tok}, timeout=10, verify=False).json()
                    except Exception:
                        continue
                    for lyr in meta.get("layers") or []:
                        lname = str(lyr.get("name") or "")
                        if any(k in lname.lower() for k in ("landuse", "land use", "zoning", "zone", "master", "mdp")):
                            found = {
                                "url": f"{svc_url}/{lyr['id']}",
                                "token_service": svc_name,
                                "layer_name": lname,
                                "where": "1=1",
                            }
                            break
                    if found:
                        break
                if found:
                    break
            if found:
                break

        # Cache discovery result (only if found, so next attempt retries if server was down)
        if found:
            with self._lock:
                self._udaipur_endpoint = found
            self._save_udaipur_endpoint(found)
        return found

    def _normalize_feature(self, feat, city):
        props = feat.get("properties") or {}
        geom = feat.get("geometry")
        if not geom:
            return None
        raw_cat = (
            props.get("LANDUSE_CATEGORY")
            or props.get("LANDUSE")
            or props.get("ZONE_NAME")
            or props.get("CATEGORY")
            or props.get("LandUse")
            or props.get("LABEL")
        )
        cat, bucket, color, note = _classify_category(raw_cat)
        admin_zone = str(props.get("ADMIN_ZONE") or props.get("PLANNING_ZONE") or props.get("ZONE") or "").strip()
        ulb = str(props.get("URBAN_LOCAL_BODY") or ("Jaipur Development Authority" if city == "jaipur" else "Udaipur Development Authority")).strip()
        oid = props.get("OBJECTID") or feat.get("id")
        bbox = _feature_bbox(geom)
        if not bbox:
            return None
        return {
            "type": "Feature",
            "id": oid,
            "properties": {
                "oid": oid,
                "category": cat,
                "bucket": bucket,
                "color": color,
                "note": note,
                "admin_zone": admin_zone,
                "ulb": ulb,
                "city": city,
                "bbox": bbox,
            },
            "geometry": geom,
        }

    def _cell_path(self, city, ix, iy):
        return self.cache_dir / f"{city}_{ix}_{iy}.json"

    def _load_cell(self, city, ix, iy):
        key = (city, ix, iy)
        now = time.time()
        with self._lock:
            cached = self._cell_cache.get(key)
            if cached and (now - cached[0]) < CELL_TTL:
                return cached[1]
        p = self._cell_path(city, ix, iy)
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                ts = float(raw.get("ts") or 0)
                feats = raw.get("features") or []
                if (now - ts) < CELL_TTL:
                    with self._lock:
                        self._cell_cache[key] = (ts, feats)
                    return feats
            except (OSError, ValueError):
                pass
        return None

    def _save_cell(self, city, ix, iy, feats):
        key = (city, ix, iy)
        now = time.time()
        with self._lock:
            self._cell_cache[key] = (now, feats)
        p = self._cell_path(city, ix, iy)
        try:
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps({"ts": now, "features": feats}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
        except OSError:
            pass

    def _query_arcgis_bbox(self, layer_url, token_service, where, w, s, e, n, city):
        tokens = self._get_tokens()
        tok = tokens.get(token_service, "")
        sess = requests.Session()
        sess.headers.update({"User-Agent": "Mozilla/5.0"})

        all_feats = []
        offset = 0
        page_size = 1500
        while True:
            params = {
                "where": where,
                "geometry": f"{w},{s},{e},{n}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "*",
                "outSR": 4326,
                "geometryPrecision": 6,
                "returnGeometry": "true",
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "f": "geojson",
                "token": tok,
            }
            r = sess.get(f"{layer_url}/query", params=params, timeout=18, verify=False)
            if r.status_code in (498, 499) or '"code":498' in r.text or '"code":499' in r.text:
                tokens = self._get_tokens(force=True)
                tok = tokens.get(token_service, "")
                params["token"] = tok
                r = sess.get(f"{layer_url}/query", params=params, timeout=18, verify=False)
            r.raise_for_status()
            gj = r.json()
            if "error" in gj:
                raise RuntimeError(gj["error"].get("message") or "ArcGIS query error")
            raw_feats = gj.get("features") or []
            for rf in raw_feats:
                nf = self._normalize_feature(rf, city)
                if nf:
                    all_feats.append(nf)
            if len(raw_feats) < page_size:
                break
            offset += page_size
            if offset > 6000:
                break
        return all_feats

    def _get_cell_features(self, city, ix, iy):
        cached = self._load_cell(city, ix, iy)
        if cached is not None:
            return cached, None

        w = round(ix * CELL_SIZE_DEG, 6)
        s = round(iy * CELL_SIZE_DEG, 6)
        e = round((ix + 1) * CELL_SIZE_DEG, 6)
        n = round((iy + 1) * CELL_SIZE_DEG, 6)

        if city == "jaipur":
            layer_url = JAIPUR_MDP_URL
            tok_svc = "geocode"
            where = "DISTRICT='Jaipur'"
        else:
            ep = self._discover_udaipur_endpoint()
            if not ep:
                return [], "Udaipur Master Plan vector layer is currently unavailable from Rajdharaa GIS."
            layer_url = ep["url"]
            tok_svc = ep["token_service"]
            where = ep.get("where", "1=1")

        try:
            feats = self._query_arcgis_bbox(layer_url, tok_svc, where, w, s, e, n, city)
            self._save_cell(city, ix, iy, feats)
            return feats, None
        except Exception as exc:
            return [], f"Rajdharaa GIS temporarily unreachable ({exc})"

    def get_bbox_geojson(self, w, s, e, n, city="jaipur"):
        city = "udaipur" if str(city).lower() == "udaipur" else "jaipur"
        ix0 = int(math.floor(w / CELL_SIZE_DEG))
        ix1 = int(math.floor(e / CELL_SIZE_DEG))
        iy0 = int(math.floor(s / CELL_SIZE_DEG))
        iy1 = int(math.floor(n / CELL_SIZE_DEG))

        # Cap cells per request to prevent huge zoomed-out fetches
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 16:
            return {
                "ok": True,
                "city": city,
                "zoom_in": True,
                "count": 0,
                "geojson": {"type": "FeatureCollection", "features": []},
            }

        seen_oids = set()
        merged = []
        warning = ""
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                feats, err = self._get_cell_features(city, ix, iy)
                if err and not warning:
                    warning = err
                for f in feats:
                    oid = f["properties"].get("oid")
                    key = oid if oid is not None else id(f)
                    if key in seen_oids:
                        continue
                    seen_oids.add(key)
                    # Strip internal bbox from wire payload
                    props = dict(f["properties"])
                    props.pop("bbox", None)
                    merged.append(
                        {
                            "type": "Feature",
                            "id": f.get("id"),
                            "properties": props,
                            "geometry": f["geometry"],
                        }
                    )

        return {
            "ok": True,
            "city": city,
            "count": len(merged),
            "warning": warning,
            "geojson": {"type": "FeatureCollection", "features": merged},
        }

    def check_point(self, lat, lng, city=""):
        if not city:
            city = "udaipur" if float(lat) < 25.6 else "jaipur"
        else:
            city = "udaipur" if str(city).lower() == "udaipur" else "jaipur"

        ix = int(math.floor(float(lng) / CELL_SIZE_DEG))
        iy = int(math.floor(float(lat) / CELL_SIZE_DEG))
        feats, err = self._get_cell_features(city, ix, iy)
        matches = []
        for f in feats:
            props = f["properties"]
            bbox = props.get("bbox")
            if bbox and (lng < bbox[0] or lng > bbox[2] or lat < bbox[1] or lat > bbox[3]):
                continue
            if _point_in_geometry(lng, lat, f.get("geometry")):
                matches.append(
                    {
                        "category": props.get("category"),
                        "bucket": props.get("bucket"),
                        "color": props.get("color"),
                        "note": props.get("note"),
                        "admin_zone": props.get("admin_zone"),
                        "ulb": props.get("ulb"),
                        "city": city,
                    }
                )

        return {
            "ok": True,
            "city": city,
            "matched": len(matches) > 0,
            "zones": matches,
            "warning": err or "",
        }
