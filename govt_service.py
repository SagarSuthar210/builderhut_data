#!/usr/bin/env python3
"""Upcoming & Active Government Infrastructure Projects service for Jaipur & Udaipur.

Covers JDA, UDA/Smart City, NHAI/MoRTH, RMRCL/PIB (Metro), RLDA (Railways),
and Rajasthan PPP / SPPP pipeline projects with coordinate/corridor mapping and
multiple official citations.
"""

from pathlib import Path
import json
import math
import threading

ROOT = Path(__file__).resolve().parent
GOVT_DATA_PATH = ROOT / "pipeline" / "govt_projects.json"

DEFAULT_GOVT_PROJECTS = [
    # ==================== JAIPUR ====================
    {
        "id": "jpr_metro_phase2",
        "name": "Jaipur Metro Phase-2 (Orange Line Corridor)",
        "agency": "RMRCL / Govt. of India (PIB)",
        "sector": "Metro / Transit",
        "city": "Jaipur",
        "status": "Under Construction",
        "lifecycle": "construction",
        "cost_cr": 13037.66,
        "timeline": "Approved Apr 2026 · Piling Jul 2026 · Target Sep 2031",
        "summary": "41 km North-South corridor from Prahladpura to Todi Mod with 36 stations (elevated + underground near Jaipur Airport), aligned with Rajasthan TOD Policy (higher FAR within 800m).",
        "citations": [
            {"label": "PIB Cabinet Approval", "url": "https://pib.gov.in/"},
            {"label": "JMRC / RMRCL", "url": "https://transport.rajasthan.gov.in/jmrc"},
            {"label": "SPPP Rajasthan Tenders", "url": "https://sppp.rajasthan.gov.in/"},
        ],
        "lat": 26.8695,
        "lng": 75.7995,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [75.8435, 26.7485],  # Prahladpura
                [75.8410, 26.7740],  # Sitapura Metro Depot
                [75.8185, 26.8090],  # Pinjrapol / Sanganer Sector
                [75.8115, 26.8245],  # Jaipur Airport Underground
                [75.7955, 26.8515],  # Durgapura
                [75.7970, 26.8765],  # Tonk Phatak
                [75.7865, 26.9065],  # Civil Lines / Central Spine
                [75.7930, 26.9235],  # Collectorate
                [75.7825, 26.9495],  # Ambabari
                [75.7755, 26.9890],  # VKI Industrial Area
                [75.7715, 27.0220],  # Todi Mod
            ],
        },
    },
    {
        "id": "jpr_metro_sitapura_depot",
        "name": "Jaipur Metro Phase-2 Sitapura Depot & Priority Stretch",
        "agency": "RMRCL / JMRC",
        "sector": "Metro / Transit",
        "city": "Jaipur",
        "status": "Under Construction",
        "lifecycle": "construction",
        "cost_cr": 921.0,
        "timeline": "Piling commenced Jul 2026 · Priority 10.8 km Prahladpura-Pinjrapol",
        "summary": "Sitapura Metro Depot and southern priority elevated package boosting Sitapura Industrial Area, Pratap Nagar, and Tonk Road TOD zone.",
        "citations": [
            {"label": "PIB Press Release", "url": "https://pib.gov.in/"},
            {"label": "JMRC Official", "url": "https://transport.rajasthan.gov.in/jmrc"},
        ],
        "lat": 26.7740,
        "lng": 75.8410,
        "geometry": {"type": "Point", "coordinates": [75.8410, 26.7740]},
    },
    {
        "id": "jpr_sanganer_elevated",
        "name": "Sanganer Elevated Road (Flyover to Malpura Gate)",
        "agency": "JDA Jaipur",
        "sector": "Elevated Road / Flyover",
        "city": "Jaipur",
        "status": "Under Construction",
        "lifecycle": "construction",
        "cost_cr": 287.0,
        "timeline": "Work commenced Mar 2026 · 30-month target",
        "summary": "Major elevated corridor from Sanganer Flyover to Malpura Gate to decongest Tonk Road / Sanganer town bottleneck.",
        "citations": [
            {"label": "JDA Jaipur Official", "url": "https://jda.urban.rajasthan.gov.in/"},
            {"label": "SPPP Tender Portal", "url": "https://sppp.rajasthan.gov.in/"},
        ],
        "lat": 26.8185,
        "lng": 75.7925,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [75.7955, 26.8260],
                [75.7925, 26.8185],
                [75.7880, 26.8095],
            ],
        },
    },
    {
        "id": "jpr_jhalana_elevated",
        "name": "Jhalana Bypass Elevated Road (Aranya Bhavan – Jagatpura ROB)",
        "agency": "JDA Jaipur",
        "sector": "Elevated Road / Flyover",
        "city": "Jaipur",
        "status": "Approved",
        "lifecycle": "construction",
        "cost_cr": 560.0,
        "timeline": "JDA Approved · ~4.4 km elevated corridor",
        "summary": "4.4 km elevated corridor connecting Aranya Bhavan (JLN Marg / Jhalana) to Jagatpura ROB, improving Airport–Jagatpura–Malviya Nagar connectivity.",
        "citations": [
            {"label": "JDA Town Planning", "url": "https://jda.urban.rajasthan.gov.in/"},
            {"label": "SPPP Rajasthan", "url": "https://sppp.rajasthan.gov.in/"},
        ],
        "lat": 26.8495,
        "lng": 75.8330,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [75.8165, 26.8635],  # Aranya Bhavan / Jhalana
                [75.8330, 26.8495],  # Apex / Malviya Ind.
                [75.8515, 26.8355],  # Jagatpura ROB
            ],
        },
    },
    {
        "id": "jpr_triveni_elevated",
        "name": "Triveni Nagar – Gujjar Ki Thadi Elevated Road",
        "agency": "JDA Jaipur",
        "sector": "Elevated Road / Flyover",
        "city": "Jaipur",
        "status": "Approved",
        "lifecycle": "construction",
        "cost_cr": 251.0,
        "timeline": "JDA Approved · Gopalpura Bypass corridor",
        "summary": "Elevated link from Triveni Nagar ROB on Gopalpura Bypass toward Gujjar Ki Thadi to eliminate Gopalpura Bypass signal congestion.",
        "citations": [
            {"label": "JDA Jaipur", "url": "https://jda.urban.rajasthan.gov.in/"},
            {"label": "SPPP Rajasthan", "url": "https://sppp.rajasthan.gov.in/"},
        ],
        "lat": 26.8715,
        "lng": 75.7745,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [75.7865, 26.8705],  # Triveni Nagar ROB
                [75.7745, 26.8715],
                [75.7625, 26.8745],  # Gujjar Ki Thadi
            ],
        },
    },
    {
        "id": "jpr_northern_ring_road",
        "name": "Jaipur Northern Ring Road (6-Lane Peripheral Expressway)",
        "agency": "NHAI / JDA",
        "sector": "Highway / Ring Road",
        "city": "Jaipur",
        "status": "DPR / Land Acquisition",
        "lifecycle": "planned",
        "cost_cr": 4500.0,
        "timeline": "DPR & Land Acquisition in progress (~105 km alignment)",
        "summary": "Proposed 6-lane Northern Ring Road connecting Agra Road to Ajmer Road via Delhi Road and Sikar Road, unlocking northern peri-urban land parcels.",
        "citations": [
            {"label": "NHAI Projects", "url": "https://nhai.gov.in/"},
            {"label": "JDA Master Plan", "url": "https://jda.urban.rajasthan.gov.in/"},
        ],
        "lat": 27.0150,
        "lng": 75.7650,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [75.9550, 26.8750],  # Agra Rd East
                [75.9200, 26.9550],  # Delhi Rd / Amer East
                [75.8350, 27.0350],  # Achrol / Delhi NH-48
                [75.7450, 27.0450],  # Sikar Rd / Harmada-Chomu
                [75.6350, 26.9650],  # Kalwar / Jhotwara West
                [75.5950, 26.8650],  # Ajmer Rd West
            ],
        },
    },
    {
        "id": "jpr_southern_ring_road",
        "name": "Jaipur Southern Ring Road (Operational Expressway)",
        "agency": "NHAI / JDA",
        "sector": "Highway / Ring Road",
        "city": "Jaipur",
        "status": "Operational",
        "lifecycle": "operational",
        "cost_cr": 2800.0,
        "timeline": "Operational 6-lane logistics & urban bypass",
        "summary": "Operational southern ring road connecting Ajmer Road (NH-48), Tonk Road (NH-52), and Agra Road (NH-21), driving rapid residential & warehousing growth.",
        "citations": [
            {"label": "NHAI Highway Portal", "url": "https://nhai.gov.in/"},
            {"label": "JDA Jaipur", "url": "https://jda.urban.rajasthan.gov.in/"},
        ],
        "lat": 26.7620,
        "lng": 75.8150,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [75.6250, 26.8250],  # Ajmer Rd Bagru/Bhankrota
                [75.7150, 26.7680],  # Muhana / Diggi Rd
                [75.8250, 26.7520],  # Tonk Rd / Vatika
                [75.9150, 26.7980],  # Bassi / Agra Rd
            ],
        },
    },
    {
        "id": "jpr_sitapura_convention_ppp",
        "name": "Jaipur Exhibition & Convention Centre (PPP)",
        "agency": "Rajasthan PPP / RIICO",
        "sector": "PPP / Commercial",
        "city": "Jaipur",
        "status": "Operational / Expansion",
        "lifecycle": "operational",
        "cost_cr": 600.0,
        "timeline": "PPP Anchor Hub · Sitapura Industrial & Institutional Zone",
        "summary": "Large-scale PPP exhibition & convention facility in Sitapura anchoring commercial hospitality and institutional demand along Tonk Road.",
        "citations": [
            {"label": "Rajasthan PPP / SPPP", "url": "https://sppp.rajasthan.gov.in/"},
            {"label": "RIICO Rajasthan", "url": "https://riico.co.in/"},
        ],
        "lat": 26.7845,
        "lng": 75.8255,
        "geometry": {"type": "Point", "coordinates": [75.8255, 26.7845]},
    },
    {
        "id": "jpr_jhotwara_khatipura_rob",
        "name": "Jhotwara – Khatipura ROB Connector & Flyover",
        "agency": "JDA Jaipur",
        "sector": "Elevated Road / Flyover",
        "city": "Jaipur",
        "status": "DPR / Planning",
        "lifecycle": "planned",
        "cost_cr": 180.0,
        "timeline": "DPR & Budget Allocation Stage",
        "summary": "Proposed ROB connector linking Jhotwara and Khatipura to relieve railway crossing bottlenecks in West Jaipur.",
        "citations": [
            {"label": "JDA Jaipur", "url": "https://jda.urban.rajasthan.gov.in/"},
        ],
        "lat": 26.9340,
        "lng": 75.7475,
        "geometry": {"type": "Point", "coordinates": [75.7475, 26.9340]},
    },
    {
        "id": "jpr_amrut_bambala_stp",
        "name": "Bambala STP & Bisalpur Water Augmentation (AMRUT 2.0)",
        "agency": "JMC / PHED / JDA",
        "sector": "Civic / Water / Smart City",
        "city": "Jaipur",
        "status": "Under Construction",
        "lifecycle": "construction",
        "cost_cr": 420.0,
        "timeline": "AMRUT 2.0 Municipal Utility Expansion",
        "summary": "Major sewage treatment and Bisalpur drinking water network expansion serving South-East Jaipur (Pratap Nagar, Jagatpura, Sanganer).",
        "citations": [
            {"label": "AMRUT / MoHUA", "url": "https://mohua.gov.in/"},
            {"label": "JDA Jaipur", "url": "https://jda.urban.rajasthan.gov.in/"},
        ],
        "lat": 26.8035,
        "lng": 75.8380,
        "geometry": {"type": "Point", "coordinates": [75.8380, 26.8035]},
    },
    # ==================== UDAIPUR ====================
    {
        "id": "udr_railway_station_redev",
        "name": "Udaipur City Railway Station (UDZ) Mega Redevelopment",
        "agency": "RLDA / Indian Railways (PIB)",
        "sector": "Railways / Transit",
        "city": "Udaipur",
        "status": "Under Construction",
        "lifecycle": "construction",
        "cost_cr": 354.0,
        "timeline": "Amrit Bharat Station Scheme · Finishing & Concourse Phase",
        "summary": "Airport-style redevelopment featuring a 72m air concourse, secondary Tekri entry terminal, multi-level parking, and commercial plaza.",
        "citations": [
            {"label": "PIB Station Redevelopment", "url": "https://pib.gov.in/"},
            {"label": "RLDA Official", "url": "https://rlda.indianrailways.gov.in/"},
        ],
        "lat": 24.5692,
        "lng": 73.6996,
        "geometry": {"type": "Point", "coordinates": [73.6996, 24.5692]},
    },
    {
        "id": "udr_nh48_kherwara_elevated",
        "name": "NH-48 Udaipur–Kherwara Elevated Corridor",
        "agency": "NHAI / MoRTH",
        "sector": "Highway / Ring Road",
        "city": "Udaipur",
        "status": "Approved / Under Execution",
        "lifecycle": "construction",
        "cost_cr": 363.89,
        "timeline": "Approved by MoRTH · Udaipur–Ratanpur–Shamlaji Stretch",
        "summary": "Elevated highway corridor at Kherwara on NH-48 (Udaipur–Ahmedabad corridor) to clear town congestion and speed up Gujarat freight/passenger transit.",
        "citations": [
            {"label": "NHAI Projects", "url": "https://nhai.gov.in/"},
            {"label": "MoRTH / PIB", "url": "https://morth.nic.in/"},
        ],
        "lat": 23.9866,
        "lng": 73.5931,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [73.6060, 24.0120],
                [73.5931, 23.9866],
                [73.5820, 23.9620],
            ],
        },
    },
    {
        "id": "udr_nh162e_bhatewar_corridor",
        "name": "NH-162E Nathdwara – Bhatewar Highway Upgradation (EPC)",
        "agency": "NHAI / MoRTH",
        "sector": "Highway / Ring Road",
        "city": "Udaipur",
        "status": "Under Construction",
        "lifecycle": "construction",
        "cost_cr": 480.0,
        "timeline": "Active EPC Highway Upgradation",
        "summary": "EPC highway upgradation connecting Mavli/Nathdwara belt to Bhatewar (NH-48/NH-27), boosting eastern Udaipur industrial and Dabok Airport access.",
        "citations": [
            {"label": "NHAI Official", "url": "https://nhai.gov.in/"},
            {"label": "SPPP Rajasthan", "url": "https://sppp.rajasthan.gov.in/"},
        ],
        "lat": 24.6450,
        "lng": 73.9650,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [73.8160, 24.9250],  # Nathdwara
                [73.9350, 24.7850],  # Mavli
                [74.0150, 24.6180],  # Bhatewar Junction
            ],
        },
    },
    {
        "id": "udr_smart_city_iccc",
        "name": "Udaipur Smart City & Municipal Mobility / ICCC Hub",
        "agency": "Udaipur Smart City / UMC / UDA",
        "sector": "Civic / Water / Smart City",
        "city": "Udaipur",
        "status": "Operational / Ongoing",
        "lifecycle": "operational",
        "cost_cr": 850.0,
        "timeline": "Smart Cities Mission + UMC Civic Infra",
        "summary": "Integrated Command & Control Centre (ICCC), smart streetscaping, heritage underground cabling, and automated traffic corridors in central Udaipur.",
        "citations": [
            {"label": "UDA Udaipur", "url": "https://www.uitudaipur.org/"},
            {"label": "Smart Cities Mission", "url": "https://smartcities.gov.in/"},
        ],
        "lat": 24.5854,
        "lng": 73.7125,
        "geometry": {"type": "Point", "coordinates": [73.7125, 24.5854]},
    },
    {
        "id": "udr_dabok_airport_corridor",
        "name": "Udaipur – Dabok Airport & Kaya–Debari Bypass Link",
        "agency": "NHAI / UDA Udaipur",
        "sector": "Highway / Ring Road",
        "city": "Udaipur",
        "status": "Operational / Expansion",
        "lifecycle": "operational",
        "cost_cr": 620.0,
        "timeline": "NH-27 / Airport Arterial Corridor",
        "summary": "High-capacity airport & eastern bypass corridor via Debari and Bichdi connecting Udaipur City to Maharana Pratap Airport (Dabok).",
        "citations": [
            {"label": "NHAI", "url": "https://nhai.gov.in/"},
            {"label": "UDA Udaipur", "url": "https://www.uitudaipur.org/"},
        ],
        "lat": 24.6140,
        "lng": 73.8450,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [73.7650, 24.5950],  # Pratap Nagar / Debari West
                [73.8220, 24.6020],  # Debari / Bichdi
                [73.8960, 24.6175],  # Dabok Airport
            ],
        },
    },
    {
        "id": "udr_sukher_ambamata_bypass",
        "name": "Udaipur Northern Peripheral & Sukher–Badgaon Urban Drive",
        "agency": "UDA Udaipur / PWD",
        "sector": "Elevated Road / Flyover",
        "city": "Udaipur",
        "status": "DPR / Ongoing Works",
        "lifecycle": "planned",
        "cost_cr": 310.0,
        "timeline": "Udaipur Division Road & Decongestion Package",
        "summary": "Peripheral road widening and grade-separated junction upgrades along the Sukher–Badgaon–Amberi growth corridor (NH-58).",
        "citations": [
            {"label": "UDA Udaipur", "url": "https://www.uitudaipur.org/"},
            {"label": "SPPP Rajasthan", "url": "https://sppp.rajasthan.gov.in/"},
        ],
        "lat": 24.6350,
        "lng": 73.7190,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [73.7040, 24.6160],  # Bhuwana / Sukher South
                [73.7190, 24.6350],  # Sukher
                [73.7360, 24.6620],  # Amberi
            ],
        },
    },
]


def _haversine_m(lat1, lng1, lat2, lng2):
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _point_to_segment_m(lat, lng, lat1, lng1, lat2, lng2):
    cos_lat = math.cos(math.radians(lat))
    m_per_deg_lat = 111132.92
    m_per_deg_lng = 111319.49 * cos_lat
    ax, ay = (lng1 - lng) * m_per_deg_lng, (lat1 - lat) * m_per_deg_lat
    bx, by = (lng2 - lng) * m_per_deg_lng, (lat2 - lat) * m_per_deg_lat
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-9:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, (-(ax * dx + ay * dy)) / denom))
    return math.hypot(ax + t * dx, ay + t * dy)


def _distance_to_project_m(lat, lng, proj):
    geom = proj.get("geometry") or {}
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "LineString" and len(coords) >= 2:
        best = float("inf")
        for i in range(len(coords) - 1):
            p1, p2 = coords[i], coords[i + 1]
            d = _point_to_segment_m(lat, lng, p1[1], p1[0], p2[1], p2[0])
            if d < best:
                best = d
        return best
    return _haversine_m(lat, lng, proj["lat"], proj["lng"])


class GovtProjectsService:
    """Thread-safe service for upcoming & active government infrastructure projects."""

    def __init__(self, data_path=GOVT_DATA_PATH):
        self.data_path = Path(data_path)
        self._lock = threading.Lock()
        self._projects = []
        self._by_id = {}
        self._load_or_seed()

    def _load_or_seed(self):
        if self.data_path.exists():
            try:
                raw = json.loads(self.data_path.read_text(encoding="utf-8"))
                items = raw.get("projects") if isinstance(raw, dict) else raw
                if isinstance(items, list) and items:
                    self._projects = items
                    self._by_id = {p["id"]: p for p in items if p.get("id")}
                    return
            except (OSError, ValueError):
                pass
        self._projects = list(DEFAULT_GOVT_PROJECTS)
        self._by_id = {p["id"]: p for p in self._projects}
        try:
            self.data_path.parent.mkdir(parents=True, exist_ok=True)
            self.data_path.write_text(
                json.dumps({"projects": self._projects}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _summary(self, p):
        return {
            "id": p["id"],
            "name": p["name"],
            "agency": p["agency"],
            "sector": p["sector"],
            "city": p["city"],
            "status": p["status"],
            "lifecycle": p.get("lifecycle", "construction"),
            "cost_cr": p.get("cost_cr"),
            "timeline": p.get("timeline", ""),
            "summary": p.get("summary", ""),
            "citations": p.get("citations", []),
            "lat": p["lat"],
            "lng": p["lng"],
            "geom_kind": "corridor" if (p.get("geometry") or {}).get("type") == "LineString" else "point",
        }

    def get_geojson(self):
        with self._lock:
            projects = list(self._projects)
        line_features = []
        point_features = []
        counts = {"construction": 0, "planned": 0, "operational": 0}
        for p in projects:
            props = self._summary(p)
            lc = props["lifecycle"]
            if lc in counts:
                counts[lc] += 1
            geom = p.get("geometry") or {}
            if geom.get("type") == "LineString":
                line_features.append(
                    {
                        "type": "Feature",
                        "id": p["id"],
                        "properties": props,
                        "geometry": geom,
                    }
                )
            point_features.append(
                {
                    "type": "Feature",
                    "id": p["id"],
                    "properties": props,
                    "geometry": {"type": "Point", "coordinates": [p["lng"], p["lat"]]},
                }
            )
        return {
            "ok": True,
            "count": len(projects),
            "corridor_count": len(line_features),
            "counts": counts,
            "lines": {"type": "FeatureCollection", "features": line_features},
            "points": {"type": "FeatureCollection", "features": point_features},
        }

    def get_project(self, project_id):
        with self._lock:
            p = self._by_id.get(str(project_id or "").strip())
            return self._summary(p) if p else None

    def check_parcel(self, lat, lng, radius_m=1000):
        radius_m = max(200, min(int(radius_m or 1000), 10000))
        with self._lock:
            projects = list(self._projects)

        nearby = []
        for p in projects:
            dist_m = _distance_to_project_m(lat, lng, p)
            if dist_m <= radius_m:
                item = self._summary(p)
                item["distance_m"] = int(round(dist_m))
                nearby.append(item)

        nearby.sort(key=lambda x: x["distance_m"])
        counts = {"construction": 0, "planned": 0, "operational": 0}
        for n in nearby:
            lc = n.get("lifecycle", "construction")
            if lc in counts:
                counts[lc] += 1

        return {
            "ok": True,
            "lat": lat,
            "lng": lng,
            "radius_m": radius_m,
            "nearby_count": len(nearby),
            "nearby_counts": counts,
            "nearby_projects": nearby,
        }
