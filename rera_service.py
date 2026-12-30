#!/usr/bin/env python3
"""Rajasthan RERA project registry + Rajdharaa RERA GIS spatial service.

Combines official public Rajasthan government sources:
  1. Rajdharaa RERA GIS FeatureServer (Layer 1 polygons + Layer 0 points)
  2. Rajasthan RERA Web API (GetProjects, GetProjectById, Get_ProjectStatus)

Caches the merged Jaipur + Udaipur dataset to pipeline/rera_cache.json (24h TTL).
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import json
import math
import re
import threading
import time

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

ROOT = Path(__file__).resolve().parent
RERA_CACHE_PATH = ROOT / "pipeline" / "rera_cache.json"
RERA_CACHE_TTL = 24 * 3600  # 24 hours
DETAIL_CACHE_TTL = 3600     # 1 hour

RERA_API_BASE = "https://reraapi.rajasthan.gov.in/api/web/Home"
RERA_MVC_BASE = "https://reraapp.rajasthan.gov.in"
RERA_PORTAL_BASE = "https://rera.rajasthan.gov.in"
RERA_API_KEY = "MySuperSecretApiKey_123"

GIS_TOKEN_URL = "https://rajdharaa.rajasthan.gov.in/RajdharaaCommonWebAPI/api/GenerateGISToken"
GIS_RERA_BASE = "https://gisprod.rajasthan.gov.in/dynamicquery/rest/services/Rera/Rera/FeatureServer"

# Bounding boxes covering Jaipur and Udaipur (including pre-split Salumber)
REGION_BBOXES = {
    "Jaipur": "74.90,26.35,76.45,27.65",
    "Udaipur": "73.00,23.75,74.55,25.05",
}

HINDI_DISTRICT_MAP = {
    "जयपुर": "Jaipur",
    "जयपुर ग्रामीण": "Jaipur",
    "उदयपुर": "Udaipur",
    "सलूम्बर": "Salumber",
    "सलूंबर": "Salumber",
}

CATEGORY_NORMALIZE = {
    "PLOTTED": "Plotted",
    "GROUP HOUSING": "Group Housing",
    "COMMERCIAL": "Commercial",
    "MIXED": "Mixed",
    "INDUSTRIAL": "Industrial",
    "VILLA": "Villa",
    "PLOTTED DEVELOPMENT": "Plotted",
}


def _clean(v):
    if v is None:
        return ""
    s = str(v).strip()
    if s.lower() in ("null", "none", "n/a", "na", "-"):
        return ""
    return s


def _normalize_district(raw, fallback=""):
    s = _clean(raw)
    if not s:
        return fallback
    if s in HINDI_DISTRICT_MAP:
        return HINDI_DISTRICT_MAP[s]
    low = s.lower()
    if "jaipur" in low:
        return "Jaipur"
    if "udaipur" in low:
        return "Udaipur"
    if "salumb" in low:
        return "Salumber"
    return s.title()


def _normalize_category(raw):
    s = _clean(raw)
    if not s:
        return "Other"
    up = s.upper()
    return CATEGORY_NORMALIZE.get(up, s.title())


def _parse_date_str(raw):
    """Parse DD/MM/YYYY, DD-MM-YYYY, or ISO datetime into (display 'DD/MM/YYYY', datetime|None)."""
    s = _clean(raw)
    if not s:
        return "", None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:10], fmt)
            return dt.strftime("%d/%m/%Y"), dt
        except ValueError:
            pass
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})T", s)
    if m:
        try:
            dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return dt.strftime("%d/%m/%Y"), dt
        except ValueError:
            pass
    return s, None


def _compute_lifecycle(app_status, completion_dt, is_cc_uploaded):
    st = _clean(app_status).upper()
    if "REVOKE" in st:
        return "revoked", "Revoked"
    if "SUSPEND" in st:
        return "suspended", "Suspended"
    if is_cc_uploaded and str(is_cc_uploaded).strip().lower() not in ("0", "false", "no", "none", ""):
        return "completed", "Completed (CC)"
    now = datetime.now()
    if completion_dt is not None and completion_dt < now:
        return "completed", "Past Completion Date"
    return "upcoming", "Ongoing / Upcoming"


def _haversine_m(lat1, lng1, lat2, lng2):
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _point_in_ring(lng, lat, ring):
    """Ray-casting point-in-ring test for a linear ring [[lng, lat], ...]."""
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


def _point_in_polygon_coords(lng, lat, poly_rings):
    """Check if (lng, lat) is inside a Polygon (outer ring minus holes)."""
    if not poly_rings or not _point_in_ring(lng, lat, poly_rings[0]):
        return False
    for hole in poly_rings[1:]:
        if _point_in_ring(lng, lat, hole):
            return False
    return True


def _point_in_geometry(lng, lat, geom):
    if not geom:
        return False
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Polygon":
        return _point_in_polygon_coords(lng, lat, coords)
    if gtype == "MultiPolygon":
        return any(_point_in_polygon_coords(lng, lat, poly) for poly in coords)
    return False


def _point_to_segment_m(lat, lng, lat1, lng1, lat2, lng2):
    """Approximate planar distance in meters from (lat, lng) to segment [(lat1,lng1),(lat2,lng2)]."""
    cos_lat = math.cos(math.radians(lat))
    m_per_deg_lat = 111132.92
    m_per_deg_lng = 111319.49 * cos_lat
    px, py = 0.0, 0.0
    ax, ay = (lng1 - lng) * m_per_deg_lng, (lat1 - lat) * m_per_deg_lat
    bx, by = (lng2 - lng) * m_per_deg_lng, (lat2 - lat) * m_per_deg_lat
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-9:
        return math.hypot(ax - px, ay - py)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(cx - px, cy - py)


def _distance_to_geometry_m(lat, lng, geom, centroid_lat, centroid_lng):
    """Return 0 if inside polygon, else minimum edge distance (meters) or point distance."""
    if not geom or geom.get("type") == "Point":
        return _haversine_m(lat, lng, centroid_lat, centroid_lng)
    if _point_in_geometry(lng, lat, geom):
        return 0.0
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    rings = []
    if gtype == "Polygon" and coords:
        rings.append(coords[0])
    elif gtype == "MultiPolygon":
        for poly in coords:
            if poly:
                rings.append(poly[0])
    best = _haversine_m(lat, lng, centroid_lat, centroid_lng)
    for ring in rings:
        n = len(ring)
        for i in range(n - 1):
            p1, p2 = ring[i], ring[i + 1]
            d = _point_to_segment_m(lat, lng, p1[1], p1[0], p2[1], p2[0])
            if d < best:
                best = d
    return best


def _convex_hull(points):
    """Andrew's monotone chain convex hull for [(lng, lat), ...], returns closed ring."""
    pts = sorted(set((round(p[0], 6), round(p[1], 6)) for p in points))
    if len(pts) <= 2:
        return []

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    if len(hull) < 3:
        return []
    ring = [[p[0], p[1]] for p in hull]
    ring.append(ring[0])
    return ring


def _round_ring(ring):
    out = []
    for pt in ring:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        x, y = float(pt[0]), float(pt[1])
        # Reject corrupt out-of-Rajasthan coordinates
        if not (69.0 <= x <= 79.0 and 22.5 <= y <= 31.0):
            return None
        rx, ry = round(x, 6), round(y, 6)
        if not out or out[-1][0] != rx or out[-1][1] != ry:
            out.append([rx, ry])
    if len(out) < 3:
        return None
    if out[0] != out[-1]:
        out.append(out[0])
    return out if len(out) >= 4 else None


def _geometry_bbox_and_centroid(geom):
    pts = []
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Point":
        x, y = float(coords[0]), float(coords[1])
        return [x, y, x, y], (y, x)
    if gtype == "Polygon":
        for pt in coords[0]:
            pts.append(pt)
    elif gtype == "MultiPolygon":
        for poly in coords:
            if poly and poly[0]:
                for pt in poly[0]:
                    pts.append(pt)
    if not pts:
        return None, (None, None)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return [min_x, min_y, max_x, max_y], (round((min_y + max_y) / 2.0, 6), round((min_x + max_x) / 2.0, 6))


def _khasra_in_location_text(khasra, location_text):
    """Check if a Khasra number (e.g. '143' or '299/144') appears cleanly in RERA ProjectLocation."""
    k = _clean(khasra)
    loc = _clean(location_text)
    if not k or not loc:
        return False
    # Exact token boundary match (avoid matching '14' inside '143')
    pattern = r"(?<![0-9/])" + re.escape(k) + r"(?![0-9/])"
    return bool(re.search(pattern, loc))


class ReraService:
    """Thread-safe service managing Rajasthan RERA projects & spatial queries."""

    def __init__(self, cache_path=RERA_CACHE_PATH):
        self.cache_path = Path(cache_path)
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._projects = []          # List of unified project dicts
        self._by_id = {}             # int(project_id) -> project dict
        self._updated_at = 0.0
        self._loading = False
        self._last_error = ""
        self._detail_cache = {}      # project_id -> (ts, detail_dict)
        self._geojson_cache = None
        self._load_disk_cache()

    def _load_disk_cache(self):
        if not self.cache_path.exists():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            projects = raw.get("projects")
            updated_at = float(raw.get("updated_at") or 0)
            if isinstance(projects, list) and projects:
                with self._lock:
                    self._projects = projects
                    self._by_id = {int(p["project_id"]): p for p in projects if p.get("project_id")}
                    self._updated_at = updated_at
                    self._geojson_cache = None
        except (OSError, ValueError, TypeError):
            pass

    def _save_disk_cache(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": self._updated_at,
            "count": len(self._projects),
            "projects": self._projects,
        }
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.cache_path)

    def _make_rera_session(self):
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": "Mozilla/5.0",
                "Origin": RERA_PORTAL_BASE,
                "Referer": RERA_PORTAL_BASE + "/",
                "X-API-KEY": RERA_API_KEY,
            }
        )
        return s

    def _get_gis_token(self, sess):
        r = sess.post(GIS_TOKEN_URL, timeout=15, verify=False)
        r.raise_for_status()
        j = r.json()
        for item in j.get("Messages") or []:
            if item.get("ServiceName") == "dynamicquery" and item.get("Token"):
                return item["Token"]
        raise RuntimeError("Could not obtain Rajdharaa dynamicquery GIS token.")

    def _fetch_gis_layer_bbox(self, sess, token, layer_id, bbox_str):
        """Paginate through an ArcGIS FeatureServer layer within a WGS84 bounding box."""
        url = f"{GIS_RERA_BASE}/{layer_id}/query"
        all_features = []
        offset = 0
        page_size = 1500
        while True:
            params = {
                "where": "1=1",
                "geometry": bbox_str,
                "geometryType": "esriGeometryEnvelope",
                "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "*",
                "outSR": 4326,
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "f": "geojson",
                "token": token,
            }
            r = sess.get(url, params=params, timeout=30, verify=False)
            r.raise_for_status()
            gj = r.json()
            feats = gj.get("features") or []
            all_features.extend(feats)
            if len(feats) < page_size:
                break
            offset += page_size
            if offset > 25000:
                break
        return all_features

    def _fetch_rera_registry(self):
        """Fetch all registered Rajasthan RERA projects for Jaipur & Udaipur from official API."""
        s = self._make_rera_session()
        r = s.post(
            f"{RERA_API_BASE}/GetProjects",
            json={
                "DistrictId": 0,
                "TeshilId": 0,
                "ProjectName": None,
                "PromoterName": None,
                "RegistrationNo": None,
                "ProjectType": 0,
                "ApplicationStatus": 0,
                "Year": 0,
            },
            timeout=35,
        )
        r.raise_for_status()
        j = r.json()
        rows = j.get("Data") if isinstance(j, dict) else j
        by_id = {}
        by_reg = {}
        for row in rows or []:
            pid = row.get("Id")
            reg = _clean(row.get("REGISTRATIONNO")).upper()
            if pid:
                by_id[int(pid)] = row
            if reg:
                by_reg[reg] = row
        return by_id, by_reg

    def _build_dataset(self):
        """Fetch & merge Rajdharaa RERA GIS (Polygons + Points) with RERA GetProjects registry."""
        gis_sess = requests.Session()
        gis_sess.headers.update({"User-Agent": "Mozilla/5.0"})
        token = self._get_gis_token(gis_sess)

        # Fetch GIS polygons, GIS points, and RERA registry in parallel
        with ThreadPoolExecutor(max_workers=5) as ex:
            f_reg = ex.submit(self._fetch_rera_registry)
            f_poly_jp = ex.submit(self._fetch_gis_layer_bbox, gis_sess, token, 1, REGION_BBOXES["Jaipur"])
            f_poly_ud = ex.submit(self._fetch_gis_layer_bbox, gis_sess, token, 1, REGION_BBOXES["Udaipur"])
            f_pt_jp = ex.submit(self._fetch_gis_layer_bbox, gis_sess, token, 0, REGION_BBOXES["Jaipur"])
            f_pt_ud = ex.submit(self._fetch_gis_layer_bbox, gis_sess, token, 0, REGION_BBOXES["Udaipur"])

            reg_by_id, reg_by_reg = f_reg.result()
            poly_feats = [(f, "Jaipur") for f in f_poly_jp.result()] + [
                (f, "Udaipur") for f in f_poly_ud.result()
            ]
            pt_feats = [(f, "Jaipur") for f in f_pt_jp.result()] + [
                (f, "Udaipur") for f in f_pt_ud.result()
            ]

        # 1. Group Layer 1 polygons by PROJECT_ID
        grouped_polys = {}
        for feat, region_name in poly_feats:
            props = feat.get("properties") or {}
            geom = feat.get("geometry")
            pid = props.get("PROJECT_ID")
            if not pid or not geom:
                continue
            try:
                pid_int = int(pid)
            except (TypeError, ValueError):
                continue

            gtype = geom.get("type")
            coords = geom.get("coordinates") or []
            rings_list = []
            if gtype == "Polygon" and coords:
                outer = _round_ring(coords[0])
                if outer:
                    holes = [h for h in (_round_ring(r) for r in coords[1:]) if h]
                    rings_list.append([outer] + holes)
            elif gtype == "MultiPolygon":
                for poly in coords:
                    if poly:
                        outer = _round_ring(poly[0])
                        if outer:
                            holes = [h for h in (_round_ring(r) for r in poly[1:]) if h]
                            rings_list.append([outer] + holes)
            if not rings_list:
                continue

            entry = grouped_polys.get(pid_int)
            if entry is None:
                entry = {"props": props, "region": region_name, "polys": []}
                grouped_polys[pid_int] = entry
            else:
                # Prefer row with non-empty registration number or English name
                if not _clean(entry["props"].get("REGISTRATION_NUMBER")) and _clean(props.get("REGISTRATION_NUMBER")):
                    entry["props"] = props
            entry["polys"].extend(rings_list)

        projects_by_id = {}

        def build_record(pid_int, props, region_name, geom, geom_kind):
            reg_gis = _clean(props.get("REGISTRATION_NUMBER") or props.get("REGISTRATION_NO"))
            reg_row = reg_by_id.get(pid_int) or (reg_by_reg.get(reg_gis.upper()) if reg_gis else None) or {}

            reg_no = _clean(reg_row.get("REGISTRATIONNO")) or reg_gis
            name = _clean(reg_row.get("ProjectName")) or _clean(props.get("PROJECT_NAME")) or f"RERA Project #{pid_int}"
            promoter = _clean(reg_row.get("PromoterName")) or _clean(props.get("NAME_OF_THE_PROMOTER"))
            category = _normalize_category(reg_row.get("ProjectTypeName") or props.get("CATEGORY_NAME"))
            district = _normalize_district(reg_row.get("DistrictName") or props.get("DISTRICT"), fallback=region_name)
            tehsil = _clean(props.get("TEHSIL"))
            village = _clean(props.get("VILLAGE"))
            authority = _clean(props.get("AUTHORITY"))
            subtype = _clean(props.get("PROJECT_SUBTYPE"))
            application_no = _clean(reg_row.get("ApplicationNo")) or _clean(props.get("APPLICATION_NO"))

            approved_str, _ = _parse_date_str(reg_row.get("APPROVEDON"))
            comp_str, comp_dt = _parse_date_str(reg_row.get("RevisedDateOfComplation"))
            app_status = _clean(reg_row.get("AppStatus")) or "Registered"
            is_cc = reg_row.get("IsCCUploaded")
            lifecycle, lifecycle_label = _compute_lifecycle(app_status, comp_dt, is_cc)

            encrypted_id = _clean(reg_row.get("EncryptedProjectId"))
            portal_url = (
                f"{RERA_PORTAL_BASE}/ProjectDetail?id={encrypted_id}"
                if encrypted_id
                else f"{RERA_PORTAL_BASE}/ProjectList"
            )
            cert_raw = _clean(reg_row.get("UploadedCertificatePath"))
            cert_url = ""
            if cert_raw:
                cert_clean = cert_raw.lstrip("~/").lstrip("./")
                cert_url = f"{RERA_MVC_BASE}/{cert_clean}"

            area_sqm = None
            try:
                raw_area = props.get("PHASE_AREA")
                if raw_area is not None and float(raw_area) > 0:
                    area_sqm = round(float(raw_area), 2)
            except (TypeError, ValueError):
                pass

            units = None
            for k in ("TOTAL_UNITS", "TOTAL_BUILDING_COUNT"):
                val = props.get(k)
                if val is not None:
                    try:
                        if int(val) > 0:
                            units = int(val)
                            break
                    except (TypeError, ValueError):
                        pass

            floors = None
            if props.get("TOTAL_NO_OF_FLOORS") is not None:
                try:
                    if int(props["TOTAL_NO_OF_FLOORS"]) > 0:
                        floors = int(props["TOTAL_NO_OF_FLOORS"])
                except (TypeError, ValueError):
                    pass

            bbox, (clat, clng) = _geometry_bbox_and_centroid(geom)
            if clat is None or clng is None:
                return None

            return {
                "project_id": pid_int,
                "encrypted_id": encrypted_id,
                "name": name,
                "promoter": promoter,
                "registration_no": reg_no,
                "application_no": application_no,
                "category": category,
                "subtype": subtype,
                "district": district,
                "tehsil": tehsil,
                "village": village,
                "authority": authority,
                "approved_on": approved_str,
                "completion_date": comp_str,
                "app_status": app_status,
                "lifecycle": lifecycle,
                "lifecycle_label": lifecycle_label,
                "area_sqm": area_sqm,
                "units": units,
                "floors": floors,
                "portal_url": portal_url,
                "certificate_url": cert_url,
                "geom_kind": geom_kind,
                "lat": clat,
                "lng": clng,
                "bbox": bbox,
                "geometry": geom,
            }

        for pid_int, item in grouped_polys.items():
            polys = item["polys"]
            if len(polys) == 1:
                geom = {"type": "Polygon", "coordinates": polys[0]}
            elif len(polys) <= 25:
                geom = {"type": "MultiPolygon", "coordinates": polys}
            else:
                # Many individual KML sub-plots -> build clean outer boundary hull
                all_pts = [pt for poly in polys for pt in poly[0]]
                hull = _convex_hull(all_pts)
                if not hull:
                    continue
                geom = {"type": "Polygon", "coordinates": [hull]}
            rec = build_record(pid_int, item["props"], item["region"], geom, "polygon")
            if rec:
                projects_by_id[pid_int] = rec

        # 2. Add Layer 0 point projects not already present as polygons
        for feat, region_name in pt_feats:
            props = feat.get("properties") or {}
            geom = feat.get("geometry")
            pid = props.get("PROJECT_ID")
            if not pid or not geom or geom.get("type") != "Point":
                continue
            try:
                pid_int = int(pid)
            except (TypeError, ValueError):
                continue
            if pid_int in projects_by_id:
                continue
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue
            x, y = float(coords[0]), float(coords[1])
            if not (69.0 <= x <= 79.0 and 22.5 <= y <= 31.0):
                continue
            pt_geom = {"type": "Point", "coordinates": [round(x, 6), round(y, 6)]}
            rec = build_record(pid_int, props, region_name, pt_geom, "point")
            if rec:
                projects_by_id[pid_int] = rec

        return list(projects_by_id.values())

    def ensure_loaded(self, force_refresh=False):
        """Ensure dataset is loaded (uses disk cache if fresh; builds live otherwise)."""
        now = time.time()
        with self._lock:
            has_data = bool(self._projects)
            is_fresh = has_data and (now - self._updated_at) < RERA_CACHE_TTL
        if is_fresh and not force_refresh:
            return True

        with self._build_lock:
            now = time.time()
            with self._lock:
                if self._projects and (now - self._updated_at) < RERA_CACHE_TTL and not force_refresh:
                    return True
                self._loading = True
            try:
                projects = self._build_dataset()
                with self._lock:
                    self._projects = projects
                    self._by_id = {int(p["project_id"]): p for p in projects}
                    self._updated_at = time.time()
                    self._last_error = ""
                    self._geojson_cache = None
                    self._save_disk_cache()
                return True
            except Exception as e:
                with self._lock:
                    self._last_error = str(e)
                    # Keep stale cache if available
                    return bool(self._projects)
            finally:
                with self._lock:
                    self._loading = False

    def warm_up_async(self):
        """Pre-load or refresh RERA dataset on a background thread at server startup."""
        t = threading.Thread(target=self.ensure_loaded, daemon=True)
        t.start()

    def _summary_props(self, p):
        return {
            "project_id": p["project_id"],
            "encrypted_id": p["encrypted_id"],
            "name": p["name"],
            "promoter": p["promoter"],
            "registration_no": p["registration_no"],
            "application_no": p["application_no"],
            "category": p["category"],
            "subtype": p["subtype"],
            "district": p["district"],
            "tehsil": p["tehsil"],
            "village": p["village"],
            "authority": p["authority"],
            "approved_on": p["approved_on"],
            "completion_date": p["completion_date"],
            "app_status": p["app_status"],
            "lifecycle": p["lifecycle"],
            "lifecycle_label": p["lifecycle_label"],
            "area_sqm": p["area_sqm"],
            "units": p["units"],
            "floors": p["floors"],
            "portal_url": p["portal_url"],
            "certificate_url": p["certificate_url"],
            "geom_kind": p["geom_kind"],
            "lat": p["lat"],
            "lng": p["lng"],
            "bbox": p["bbox"],
        }

    def get_geojson(self, force_refresh=False):
        self.ensure_loaded(force_refresh=force_refresh)
        with self._lock:
            if self._geojson_cache is not None and not force_refresh:
                return self._geojson_cache
            projects = list(self._projects)
            updated_at = self._updated_at
            last_error = self._last_error

        poly_features = []
        point_features = []
        counts = {"upcoming": 0, "completed": 0, "revoked": 0, "suspended": 0}
        for p in projects:
            props = self._summary_props(p)
            lc = p["lifecycle"]
            if lc in counts:
                counts[lc] += 1
            if p["geom_kind"] == "polygon" and p.get("geometry"):
                poly_features.append(
                    {
                        "type": "Feature",
                        "id": p["project_id"],
                        "properties": props,
                        "geometry": p["geometry"],
                    }
                )
            point_features.append(
                {
                    "type": "Feature",
                    "id": p["project_id"],
                    "properties": props,
                    "geometry": {"type": "Point", "coordinates": [p["lng"], p["lat"]]},
                }
            )

        payload = {
            "ok": True,
            "count": len(projects),
            "polygon_count": len(poly_features),
            "point_only_count": len(projects) - len(poly_features),
            "counts": counts,
            "updated_at": updated_at,
            "warning": last_error if not projects else "",
            "polygons": {"type": "FeatureCollection", "features": poly_features},
            "points": {"type": "FeatureCollection", "features": point_features},
        }
        with self._lock:
            self._geojson_cache = payload
        return payload

    def get_project_detail(self, project_id):
        """Fetch live project details (location/Khasra, extensions, encumbrances, status) from RERA API."""
        self.ensure_loaded()
        try:
            pid_int = int(project_id)
        except (TypeError, ValueError):
            return None

        with self._lock:
            base = self._by_id.get(pid_int)
            cached = self._detail_cache.get(pid_int)

        if not base:
            return None

        summary = self._summary_props(base)
        now = time.time()
        if cached and (now - cached[0]) < DETAIL_CACHE_TTL:
            return dict(summary, **cached[1])

        eid = base.get("encrypted_id")
        if not eid:
            return summary

        extra = {}
        try:
            s = self._make_rera_session()
            r_det = s.post(f"{RERA_API_BASE}/GetProjectById", json={"ProjectId": eid}, timeout=10)
            if r_det.status_code == 200:
                j = r_det.json()
                data = j.get("Data") or {}
                proj_list = data.get("Project") or []
                if proj_list and isinstance(proj_list[0], dict):
                    pr = proj_list[0]
                    reg_dt, _ = _parse_date_str(pr.get("DateofRegistration"))
                    comp_dt_str, comp_dt = _parse_date_str(pr.get("RevisedDateOfComplation"))
                    cert_raw = _clean(pr.get("RcCertificatePath"))
                    cert_url = summary["certificate_url"]
                    if cert_raw:
                        cert_url = f"{RERA_MVC_BASE}/{cert_raw.lstrip('../').lstrip('~/').lstrip('/')}"
                    extra.update(
                        {
                            "project_location": _clean(pr.get("ProjectLocation")),
                            "promoter_type": _clean(pr.get("PromoterType")),
                            "promoter_address": _clean(pr.get("DetailsofPromoter")),
                            "open_space_sqm": _clean(pr.get("AggregateAreaOpenSpace")),
                            "total_buildings": _clean(pr.get("TotalBuildingCount")),
                            "sanctioned_buildings": _clean(pr.get("SanctionedbuildingCount")),
                            "not_sanctioned_buildings": _clean(pr.get("NotSanctionedbuildingCount")),
                            "approved_on": reg_dt or summary["approved_on"],
                            "completion_date": comp_dt_str or summary["completion_date"],
                            "certificate_url": cert_url,
                        }
                    )
                    if pr.get("PhaseArea"):
                        try:
                            extra["area_sqm"] = round(float(pr["PhaseArea"]), 2)
                        except (TypeError, ValueError):
                            pass
                exts = data.get("Extension") or []
                revs = data.get("Revocation") or []
                encs = data.get("Encumbrance") or []
                extra["extension_count"] = len(exts) if isinstance(exts, list) else 0
                extra["revocation_count"] = len(revs) if isinstance(revs, list) else 0
                extra["encumbrance_count"] = len(encs) if isinstance(encs, list) else 0

            r_st = s.get(f"{RERA_API_BASE}/Get_ProjectStatus", params={"ProjectID": eid}, timeout=8)
            if r_st.status_code == 200:
                st_data = (r_st.json().get("Data") or [])
                if st_data and isinstance(st_data[0], dict):
                    pstatus = _clean(st_data[0].get("PStatus")).upper()
                    extra["live_status"] = pstatus
                    if pstatus == "COMPLETED" and summary["lifecycle"] == "upcoming":
                        extra["lifecycle"] = "completed"
                        extra["lifecycle_label"] = "Completed"
                    elif pstatus == "INPROGRESS" and summary["lifecycle"] not in ("revoked", "suspended"):
                        extra["lifecycle"] = "upcoming"
                        extra["lifecycle_label"] = "In Progress"
                    elif pstatus == "LAPSED" and summary["lifecycle"] not in ("revoked", "suspended"):
                        extra["lifecycle"] = "completed"
                        extra["lifecycle_label"] = "Lapsed"
        except requests.RequestException:
            pass

        with self._lock:
            self._detail_cache[pid_int] = (now, extra)
        return dict(summary, **extra)

    def check_parcel(self, lat, lng, radius_m=1000, khasra="", village="", parcel_bbox=None):
        """Find RERA project(s) matching a clicked parcel AND nearby projects within radius_m."""
        self.ensure_loaded()
        radius_m = max(200, min(int(radius_m or 1000), 5000))

        with self._lock:
            projects = list(self._projects)

        # Quick bounding-box prefilter in degrees (~111 km per degree)
        pad_lat = (radius_m + 600) / 111000.0
        pad_lng = (radius_m + 600) / (111000.0 * max(0.3, math.cos(math.radians(lat))))

        matched = []
        nearby = []

        # Optional parcel probe points (center + bbox corners if provided)
        probe_points = [(lng, lat)]
        if isinstance(parcel_bbox, (list, tuple)) and len(parcel_bbox) == 4:
            try:
                bx1, by1, bx2, by2 = [float(v) for v in parcel_bbox]
                probe_points.extend(
                    [
                        ((bx1 + bx2) / 2.0, (by1 + by2) / 2.0),
                        (bx1, by1),
                        (bx2, by1),
                        (bx1, by2),
                        (bx2, by2),
                    ]
                )
            except (TypeError, ValueError):
                pass

        for p in projects:
            bbox = p.get("bbox")
            if bbox:
                if (
                    bbox[2] < lng - pad_lng
                    or bbox[0] > lng + pad_lng
                    or bbox[3] < lat - pad_lat
                    or bbox[1] > lat + pad_lat
                ):
                    continue

            geom = p.get("geometry")
            is_inside = False
            if p["geom_kind"] == "polygon" and geom:
                for px, py in probe_points:
                    if _point_in_geometry(px, py, geom):
                        is_inside = True
                        break

            if is_inside:
                dist_m = 0.0
                match_reason = "Inside RERA Project Boundary"
            else:
                dist_m = _distance_to_geometry_m(lat, lng, geom, p["lat"], p["lng"])
                match_reason = ""

            if is_inside or (p["geom_kind"] == "polygon" and dist_m <= 20.0) or (
                p["geom_kind"] == "point" and dist_m <= 55.0
            ):
                if not match_reason:
                    match_reason = (
                        f"Overlaps RERA Boundary ({int(round(dist_m))} m)"
                        if p["geom_kind"] == "polygon"
                        else f"RERA Project Pin ({int(round(dist_m))} m)"
                    )
                item = self._summary_props(p)
                item["distance_m"] = int(round(dist_m))
                item["match_reason"] = match_reason
                item["is_exact_polygon"] = is_inside
                matched.append(item)
            elif dist_m <= radius_m:
                item = self._summary_props(p)
                item["distance_m"] = int(round(dist_m))
                nearby.append(item)

        matched.sort(key=lambda x: (0 if x.get("is_exact_polygon") else 1, x["distance_m"]))
        nearby.sort(key=lambda x: x["distance_m"])

        # Enrich directly matched project(s) with live RERA details (ProjectLocation/Khasra, extensions, status)
        enriched_matched = []
        for m_item in matched[:3]:
            det = self.get_project_detail(m_item["project_id"])
            if det:
                merged = dict(det)
                merged["distance_m"] = m_item["distance_m"]
                merged["match_reason"] = m_item["match_reason"]
                merged["is_exact_polygon"] = m_item["is_exact_polygon"]
                merged["khasra_confirmed"] = _khasra_in_location_text(
                    khasra, merged.get("project_location", "")
                )
                enriched_matched.append(merged)
            else:
                enriched_matched.append(m_item)

        counts = {"upcoming": 0, "completed": 0, "revoked": 0, "suspended": 0}
        for n_item in nearby:
            lc = n_item.get("lifecycle", "upcoming")
            if lc in counts:
                counts[lc] += 1

        return {
            "ok": True,
            "lat": lat,
            "lng": lng,
            "radius_m": radius_m,
            "matched_count": len(enriched_matched),
            "matched_projects": enriched_matched,
            "nearby_count": len(nearby),
            "nearby_counts": counts,
            "nearby_projects": nearby[:40],
        }
