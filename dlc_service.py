#!/usr/bin/env python3
"""Rajasthan DLC (District Level Committee) Minimum Circle Rate service.

Checks live availability of Rajasthan GIS DLCInfo (https://gis.rajasthan.gov.in/DLCInfo/)
and manages investor-verified DLC rates saved per parcel/village in pipeline/dlc_rates.json,
computing minimum government circle valuation across sq.m, sq.yd, hectare, and bigha.
"""

from pathlib import Path
import json
import threading
import time

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

ROOT = Path(__file__).resolve().parent
DLC_STORE_PATH = ROOT / "pipeline" / "dlc_rates.json"
DLC_GIS_URL = "https://gis.rajasthan.gov.in/DLCInfo/"
EPANJIYAN_DLC_URL = "https://epanjiyan.rajasthan.gov.in/#/public/dlcrate"
SQM_PER_SQYD = 0.836127
SQM_PER_BIGHA = 2529.29  # Rajasthan pucca bigha


class DlcRateService:
    """Thread-safe DLC rate lookup + verified rate storage & valuation calculator."""

    def __init__(self, store_path=DLC_STORE_PATH):
        self.store_path = Path(store_path)
        self._lock = threading.Lock()
        self._saved = {}
        self._gis_probe_ts = 0.0
        self._gis_online = False
        self._gis_status_msg = ""
        self._load()

    def _load(self):
        if not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._saved = raw
        except (OSError, ValueError):
            self._saved = {}

    def _save(self):
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._saved, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def _probe_gis_dlc(self):
        now = time.time()
        with self._lock:
            if (now - self._gis_probe_ts) < 180 and self._gis_status_msg:
                return self._gis_online, self._gis_status_msg
        try:
            r = requests.get(DLC_GIS_URL, timeout=4, verify=False)
            online = r.status_code == 200
            msg = (
                "Rajasthan GIS DLCInfo is online, but requires interactive portal selection."
                if online
                else f"Rajasthan GIS DLCInfo returned HTTP {r.status_code}."
            )
        except requests.RequestException:
            online = False
            msg = "Could not verify live DLC rate automatically (gis.rajasthan.gov.in/DLCInfo is currently unreachable/offline, and e-Panjiyan DLC search is interactive)."
        with self._lock:
            self._gis_probe_ts = time.time()
            self._gis_online = online
            self._gis_status_msg = msg
        return online, msg

    def _to_sqm_rate(self, rate_val, unit):
        val = float(rate_val)
        if val <= 0:
            raise ValueError("Rate must be greater than zero.")
        u = str(unit or "sqm").lower()
        if u in ("sqyd", "sq.yd", "gaj"):
            return val / SQM_PER_SQYD
        if u == "bigha":
            return val / SQM_PER_BIGHA
        if u in ("ha", "hectare"):
            return val / 10000.0
        return val

    def _compute_breakdown(self, rate_per_sqm, area_sqm):
        r_sqm = round(float(rate_per_sqm), 2)
        r_sqyd = round(r_sqm * SQM_PER_SQYD, 2)
        r_bigha = round(r_sqm * SQM_PER_BIGHA, 2)
        r_ha = round(r_sqm * 10000.0, 2)
        est_value = round(r_sqm * float(area_sqm), 2) if area_sqm and area_sqm > 0 else None
        return {
            "rate_per_sqm": r_sqm,
            "rate_per_sqyd": r_sqyd,
            "rate_per_bigha": r_bigha,
            "rate_per_ha": r_ha,
            "area_sqm": round(float(area_sqm), 2) if area_sqm and area_sqm > 0 else None,
            "estimated_min_value_inr": est_value,
        }

    def get_parcel_dlc(self, parcel_key, area_sqm=None):
        key = str(parcel_key or "").strip()
        with self._lock:
            saved = dict(self._saved.get(key)) if key and key in self._saved else None
        online, msg = self._probe_gis_dlc()

        if saved:
            calc = self._compute_breakdown(saved["rate_per_sqm"], area_sqm)
            return {
                "ok": True,
                "verified": True,
                "source": saved.get("source", "e-Panjiyan / GIS DLC"),
                "category": saved.get("category", "Residential / Urban"),
                "zone_name": saved.get("zone_name", ""),
                "updated_at": saved.get("updated_at", ""),
                "gis_online": online,
                "gis_message": msg,
                "dlc_gis_url": DLC_GIS_URL,
                "epanjiyan_dlc_url": EPANJIYAN_DLC_URL,
                **calc,
            }

        return {
            "ok": True,
            "verified": False,
            "gis_online": online,
            "gis_message": msg,
            "area_sqm": round(float(area_sqm), 2) if area_sqm and area_sqm > 0 else None,
            "dlc_gis_url": DLC_GIS_URL,
            "epanjiyan_dlc_url": EPANJIYAN_DLC_URL,
        }

    def save_parcel_dlc(self, parcel_key, rate_val, unit="sqm", category="", zone_name="", source="", area_sqm=None):
        key = str(parcel_key or "").strip()
        if not key:
            raise ValueError("Missing parcel_key.")
        r_sqm = self._to_sqm_rate(rate_val, unit)
        entry = {
            "rate_per_sqm": round(r_sqm, 2),
            "input_rate": float(rate_val),
            "input_unit": str(unit or "sqm"),
            "category": str(category or "").strip() or "Residential / Urban",
            "zone_name": str(zone_name or "").strip(),
            "source": str(source or "").strip() or "e-Panjiyan DLC",
            "updated_at": time.strftime("%d/%m/%Y %H:%M"),
        }
        with self._lock:
            self._saved[key] = entry
            self._save()
        return self.get_parcel_dlc(key, area_sqm=area_sqm)

    def delete_parcel_dlc(self, parcel_key):
        key = str(parcel_key or "").strip()
        if not key:
            return False
        with self._lock:
            existed = key in self._saved
            if existed:
                self._saved.pop(key, None)
                self._save()
            return existed
