#!/usr/bin/env python3
"""Local server combining the Jaipur Mapbox frontend with live Bhu Naksha owner lookup.

Reuses pipeline/khasra_owner.py directly without modifying it.

Usage:
    python server.py
Then open http://localhost:8000
"""

from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import html as html_lib
import json
import re
import sys
import threading
import time

import requests

ROOT = Path(__file__).resolve().parent
PIPELINE_DIR = ROOT / "pipeline"
CACHE_PATH = PIPELINE_DIR / "jaipur_index_cache.json"
DEED_NOTES_PATH = PIPELINE_DIR / "deed_notes.json"

sys.path.insert(0, str(PIPELINE_DIR))
import khasra_owner as ko  # noqa: E402
from rera_service import ReraService  # noqa: E402
from zoning_service import ZoningService  # noqa: E402
from court_service import RcmsCourtService  # noqa: E402
from govt_service import GovtProjectsService  # noqa: E402
from dlc_service import DlcRateService  # noqa: E402

HOST = "127.0.0.1"
PORT = 8000
JAIPUR_DIST_CODE = "09"
UDAIPUR_DIST_CODE = "27"
SALUMBER_DIST_CODE = "46"
OWNER_CACHE_TTL = 600  # 10 minutes

DISTRICT_CODE_BY_NAME = {
    "JAIPUR": JAIPUR_DIST_CODE,
    "UDAIPUR": UDAIPUR_DIST_CODE,
    "SALUMBER": SALUMBER_DIST_CODE,
    "SALUMBAR": SALUMBER_DIST_CODE,
}

# Tehsils historically tagged under Udaipur (27) in Rajdharaa tiles that now sit under Salumber (46)
SALUMBER_SPLIT_TEHSILS = {"260", "285", "290", "291", "391"}

# Mapping from Rajdharaa vector tile TEHSIL names -> Bhu Naksha 3-digit tehsil codes
TEHSIL_CODES_BY_DISTRICT = {
    JAIPUR_DIST_CODE: {
        "AMER": "014",
        "AMBER": "014",
        "KISHANGARH RENWAL": "037",
        "RENWAL": "037",
        "KOTKHAWDA": "040",
        "CHAKSU": "072",
        "CHOMU": "078",
        "JAMWARAMGARH": "086",
        "JAMWA RAMGARH": "086",
        "JAIPUR": "087",
        "DUDU": "114",
        "PHULERA": "162",
        "PHULERA (HQ. SAMBHAR)": "162",
        "SAMBHAR": "162",
        "PHAGI": "165",
        "BASSI": "177",
        "MOZAMABAD": "229",
        "MAUZAMABAD": "229",
        "SHAHPURA": "272",
        "SANGANER": "295",
        "ANDHI": "357",
        "MADHORAJPURA": "358",
        "JOBNER": "359",
        "TUNGA": "360",
        "KALWAR": "377",
        "RAMPURA DABRI": "398",
        "RAMPURA DABARI": "398",
        "JALSU": "399",
    },
    UDAIPUR_DIST_CODE: {
        "RISHABDEO": "021",
        "RISHABHDEO": "021",
        "RISHABHDEV": "021",
        "KOTRA": "041",
        "KOTDA": "041",
        "KHERWARA": "049",
        "KHERWADA": "049",
        "GIRWA": "065",
        "GOGUNDA": "066",
        "JHADOL": "095",
        "JHAROL": "095",
        "BADGAON": "167",
        "BADGAUN": "167",
        "BARGAON": "167",
        "MAVLI": "227",
        "VALLABHNAGAR": "266",
        "BHINDAR": "331",
        "BHINDER": "331",
        "KANOD": "332",
        "KURABAD": "342",
        "KURAWAD": "342",
        "NAYAGAON": "370",
        "SAYRA": "401",
        "GHASA": "403",
        "PHALASIYA": "417",
        "BARAPAL": "425",
    },
    SALUMBER_DIST_CODE: {
        "LASADIYA": "260",
        "LASADIA": "260",
        "SEMARI": "285",
        "SARADA": "290",
        "SALUMBAR": "291",
        "SALUMBER": "291",
        "JHALLARA": "391",
    },
}

AREA_RE = re.compile(r"क्षेत्रफल\s*:\s*([^\n|]+)")
AREA_HA_RE = re.compile(r"क्षेत्रफल\s*:\s*([0-9.]+)\s*Hectare")
KHATA_RE = re.compile(r"खाता\s*संख्या\s*:\s*([0-9]+)")
OLD_KHATA_RE = re.compile(r"पुराना\s*खाता\s*संख्या\s*:\s*([0-9]+)")
LAND_TYPE_RE = re.compile(r"भूमि\s*किस्म\s*\[[^\]]*\]\s*:\s*([^\[\n]+)")
KHASRA_RE = re.compile(r"[0-9]+(/[0-9]+)*")

REL_RE = re.compile(
    r"\b((?:पुत्र|पुत्री|पत्नि|पत्नी|विधवा|पौत्र|पौत्री|माता|पिता)\s+[^\s]+(?:\s+[^\s]+)?)"
)
REL_HINDI_RE = re.compile(
    r"((?:पुत्र|पुत्री|पत्नि|पत्नी|विधवा|पौत्र|पौत्री|माता|पिता)\s+.+?)(?=\s+हिस्सा-|\s+जाति-|\s+सा\.|\s+निवासी|\s+मकान|$)"
)
SHARE_RE = re.compile(r"हिस्सा-\s*([0-9/]+|पूर्ण)")
CASTE_RE = re.compile(
    r"जाति-\s*(.+?)(?=\s+सा\.|\s+निवासी|\s+मकान|\s+खातेदार|\s+हिस्सा-|$)"
)
RESIDENCE_RE = re.compile(
    r"((?:सा\.|निवासी|मकान\s*संख्या-)\s*.+?)(?=\s+खातेदार|\s+हिस्सा-|\s+बैंक|\s+संस्था|$)"
)
MORTGAGE_SPLIT_RE = re.compile(r"\(\s*पूर्ण\s*खाता\s*\)\s*(.+)$")
MORTGAGE_KW_RE = re.compile(
    r"(बैंक|bank|u\.b\.i|s\.b\.i|p\.n\.b|b\.o\.b|hdfc|icici|axis|शाखा|बंधक|ऋण|रहन|केनरा|सहकारी|ग्रामीण)",
    re.I,
)
GOVT_KW_RE = re.compile(r"(राज\.\s*सरकार|राजस्थान\s*सरकार|भारत\s*सरकार|केंद्र\s*सरकार|सरकार)")
COMMON_KW_RE = re.compile(r"(चारागाह|चरागाह|चरनोट|गोचर|श्मशान|कब्रिस्तान|सार्वजनिक)")
INST_KW_RE = re.compile(
    r"(नगर\s*निगम|नगर\s*पालिका|नगर\s*परिषद|विकास\s*प्राधिकरण|विकास\s*प्रन्यास|"
    r"रेलवे|विभाग|प्राधिकरण|प्रन्यास|न्यायालय|ट्रस्ट|समिति|सोसायटी|सोसाइटी|"
    r"मन्दिर|मंदिर|मस्जिद|गुरुद्वारा|स्कूल|विद्यालय|विश्वविद्यालय|अस्पताल|"
    r"लिमिटेड|प्रा\.\s*लि\.|company|pvt\.?\s*ltd|ltd\.?|foundation|trust|board|uit|jda|riico|pwd|nhai)",
    re.I,
)
RESTRICTED_LAND_RE = re.compile(
    r"(सड़क|सडक|रास्ता|गै\.मु\.रास्ता|गै\.मु\.सड़क|नाला|नदी|तालाब|बावड़ी|कुआं|"
    r"चरागाह|चरनोट|चारागाह|गोचर|आबादी|श्मशान|कब्रिस्तान|सरकारी|रेलवे|नहर|पहाड़|पहाड|जंगल|वन)"
)


def parse_owner_entries(info_text):
    """Parse structured per-owner metadata from Bhu Naksha info text."""
    if not info_text:
        return []

    raw_blocks = []
    current = None
    for line in info_text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        m = ko.OWNER_LINE.match(line)
        if m:
            current = [m.group(1)]
            raw_blocks.append(current)
        elif line == "राज. सरकार" or line == "राजस्थान सरकार":
            raw_blocks.append([line])
            current = None
        elif line.startswith(("क्षेत्रफल", "खाता संख्या", "खसरा संख्या", "भूमि किस्म")):
            current = None
        elif current is not None:
            current.append(line)

    entries = []
    for parts in raw_blocks:
        full = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if not full:
            continue
        name = ko.NAME_END.split(full)[0].strip(" :-")
        if not name:
            continue

        rel_m = REL_HINDI_RE.search(full)
        share_m = SHARE_RE.search(full)
        caste_m = CASTE_RE.search(full)
        res_m = RESIDENCE_RE.search(full)
        mort_m = MORTGAGE_SPLIT_RE.search(full)

        mortgage = ""
        if mort_m:
            cand = mort_m.group(1).strip(" :-")
            if cand:
                mortgage = cand
        elif MORTGAGE_KW_RE.search(full):
            # Fallback: capture text after second हिस्सा- if present
            parts_h = full.split("हिस्सा-")
            if len(parts_h) >= 3:
                mortgage = parts_h[-1].strip(" :-")

        tenancy = ""
        if "खातेदार" in full:
            tenancy = "खातेदार"
        elif "संस्था के लिए" in full:
            tenancy = "संस्था के लिए"
        elif "चरागाह" in full or "सामान्य काम" in full:
            tenancy = "सार्वजनिक / चारागाह"

        entries.append(
            {
                "name": name,
                "is_minor": "नाबालिग" in name or "नाबालिग" in full,
                "relation": rel_m.group(1).strip() if rel_m else "",
                "share": share_m.group(1).strip() if share_m else "",
                "caste": caste_m.group(1).strip() if caste_m else "",
                "residence": res_m.group(1).strip() if res_m else "",
                "tenancy": tenancy,
                "mortgage": mortgage,
                "raw": full,
            }
        )
    return entries


def build_deal_risk(owner_entries, owners_list, land_type, ror_area_sqm, map_area_sqm, owner_plots):
    """Build deterministic investor due-diligence & deal-risk signals from official Bhu Naksha data."""
    names_joined = " ".join(owners_list or [e["name"] for e in owner_entries])
    count = len(owner_entries) or len(owners_list)
    mortgages = []
    seen_mort = set()
    minor_count = 0
    for e in owner_entries:
        if e.get("is_minor"):
            minor_count += 1
        m = (e.get("mortgage") or "").strip()
        if m and m not in seen_mort:
            seen_mort.add(m)
            mortgages.append(m)

    is_govt = bool(GOVT_KW_RE.search(names_joined))
    is_common = bool(COMMON_KW_RE.search(names_joined))
    is_inst = bool(INST_KW_RE.search(names_joined))
    is_public_entity = is_govt or is_common or is_inst

    if is_govt:
        category = "Government Land"
    elif is_common:
        category = "Common / Pasture (Charagah)"
    elif is_inst:
        category = "Authority / Institution"
    elif count == 1:
        category = "Private (Sole Owner)"
    elif count > 1:
        category = f"Private (Joint · {count} Owners)"
    else:
        category = "Unlinked / Unknown"

    restricted_type = bool(land_type and RESTRICTED_LAND_RE.search(land_type))

    # Area variance between official ROR area and map sheet polygon area
    area_diff_pct = None
    if ror_area_sqm and map_area_sqm and ror_area_sqm > 0:
        area_diff_pct = round(abs(map_area_sqm - ror_area_sqm) / ror_area_sqm * 100, 1)

    flags = []
    if is_govt or is_common:
        flags.append(
            {
                "severity": "high",
                "label": "Non-Private Land",
                "detail": f"Recorded as {category}. Generally not directly transferable.",
            }
        )
    elif is_inst:
        flags.append(
            {
                "severity": "warn",
                "label": "Institutional / Authority Owner",
                "detail": "Check allotment/lease/NOC terms directly with the owning body.",
            }
        )

    if restricted_type:
        flags.append(
            {
                "severity": "high",
                "label": f"Restricted Land Class ({land_type})",
                "detail": "Land classification indicates public/utility/restricted usage.",
            }
        )

    if mortgages:
        flags.append(
            {
                "severity": "high",
                "label": f"Bank Loan / Lien ({len(mortgages)})",
                "detail": "; ".join(mortgages[:3]) + ("…" if len(mortgages) > 3 else ""),
            }
        )

    if minor_count > 0:
        flags.append(
            {
                "severity": "warn",
                "label": f"Minor Co-Owner ({minor_count})",
                "detail": "Sale involving a minor (नाबालिग) typically requires guardian/court approval.",
            }
        )

    if not is_public_entity and count >= 6:
        flags.append(
            {
                "severity": "warn",
                "label": f"High Fragmentation ({count} co-owners)",
                "detail": "All co-owners/heirs normally must consent to a clean transfer.",
            }
        )
    elif not is_public_entity and count >= 2:
        flags.append(
            {
                "severity": "info",
                "label": f"Joint Ownership ({count} co-owners)",
                "detail": "Verify every co-owner's share (हिस्सा) and consent.",
            }
        )
    elif not is_public_entity and count == 1:
        flags.append(
            {
                "severity": "ok",
                "label": "Single Owner Record",
                "detail": "Sole recorded holder on this Khata.",
            }
        )

    if area_diff_pct is not None and area_diff_pct >= 10:
        flags.append(
            {
                "severity": "warn",
                "label": f"Area Mismatch ({area_diff_pct}%)",
                "detail": f"ROR {ror_area_sqm:,.0f} m² vs map polygon {map_area_sqm:,.0f} m². Verify on ground.",
            }
        )
    elif area_diff_pct is not None:
        flags.append(
            {
                "severity": "ok",
                "label": f"Area Matches Map ({area_diff_pct}% diff)",
                "detail": f"ROR {ror_area_sqm:,.0f} m² vs map polygon {map_area_sqm:,.0f} m².",
            }
        )

    if not mortgages and count > 0 and not (is_govt or is_common):
        flags.append(
            {
                "severity": "ok",
                "label": "No Bank Lien Listed",
                "detail": "No mortgage note seen in Jamabandi text (still get an EC check).",
            }
        )

    # Determine overall risk badge
    if is_govt or is_common or restricted_type:
        level = "restricted"
        level_label = "Restricted"
    elif mortgages or (not is_public_entity and count >= 10):
        level = "high"
        level_label = "High Caution"
    elif minor_count > 0 or is_inst or (not is_public_entity and count >= 2) or (area_diff_pct is not None and area_diff_pct >= 10):
        level = "medium"
        level_label = "Verify"
    elif count == 1:
        level = "low"
        level_label = "Lower Risk"
    else:
        level = "medium"
        level_label = "Incomplete"

    return {
        "level": level,
        "level_label": level_label,
        "category": category,
        "is_public_entity": is_public_entity,
        "owner_count": count,
        "minor_count": minor_count,
        "mortgages": mortgages,
        "land_type": land_type or "",
        "ror_area_sqm": round(ror_area_sqm, 1) if ror_area_sqm else None,
        "map_area_sqm": round(map_area_sqm, 1) if map_area_sqm else None,
        "area_diff_pct": area_diff_pct,
        "portfolio_count": len(owner_plots or []),
        "flags": flags,
    }


def parse_nakal_html(html_text):
    """Extract ownership text, khata, area, and land type from PlotReportRJ HTML."""
    if not html_text or "......NO DATA" in html_text:
        return {"owners": [], "area_text": "", "khata_no": "", "land_type": "", "raw_info": ""}

    cleaned = re.sub(
        r"<style[^>]*>.*?</style>|<script[^>]*>.*?</script>",
        "",
        html_text,
        flags=re.S | re.I,
    )
    cleaned = re.sub(r"<br\s*/?>|</p>|</tr>|</div>|</td>|</th>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html_lib.unescape(cleaned).replace("\xa0", " ")

    lines = [re.sub(r"\s+", " ", ln).strip() for ln in cleaned.splitlines()]
    lines = [ln for ln in lines if ln]

    start_idx = next(
        (i for i, ln in enumerate(lines) if "क्षेत्रफल" in ln and ("Hectare" in ln or "खाता" in ln)),
        -1,
    )
    if start_idx == -1:
        return {"owners": [], "area_text": "", "khata_no": "", "land_type": "", "raw_info": ""}

    block_lines = []
    for ln in lines[start_idx:]:
        if ln.startswith(("सक्षम अधिकारी", "नोट :-", "नोट:")):
            break
        block_lines.append(ln)

    block = "\n".join(block_lines).strip()
    if not block:
        return {"owners": [], "area_text": "", "khata_no": "", "land_type": "", "raw_info": ""}

    # Normalize lines for owner_names() by stripping header rows
    owner_lines = []
    for ln in block_lines:
        if ln.startswith(("खसरा संख्या", "भूमि किस्म", "क्षेत्रफल", "खाता संख्या")):
            continue
        owner_lines.append(ln)

    owners = ko.owner_names("\n".join(owner_lines))
    area_match = AREA_RE.search(block)
    area_text = area_match.group(1).strip() if area_match else ""
    if "खाता" in area_text:
        area_text = area_text.split("खाता")[0].strip()
    khata_match = KHATA_RE.search(block)
    old_khata_match = OLD_KHATA_RE.search(block)
    land_match = LAND_TYPE_RE.search(block)
    return {
        "owners": owners,
        "owner_details": parse_owner_entries("\n".join(owner_lines)),
        "area_text": area_text,
        "khata_no": khata_match.group(1).strip() if khata_match else "",
        "old_khata_no": old_khata_match.group(1).strip() if old_khata_match else "",
        "land_type": land_match.group(1).strip() if land_match else "",
        "raw_info": block,
    }


def clean_str(val):
    s = str(val or "").strip()
    return "" if s.lower() in ("none", "null", "nan") else s


def parse_plot_info(info_text):
    names = ko.owner_names(info_text)
    area_match = AREA_RE.search(info_text)
    khata_match = KHATA_RE.search(info_text)
    return {
        "owners": names,
        "owner_details": parse_owner_entries(info_text),
        "area_text": area_match.group(1).strip() if area_match else "",
        "khata_no": khata_match.group(1).strip() if khata_match else "",
        "raw_info": info_text.strip(),
    }


class BhuNakshaService:
    """Thread-safe wrapper around pipeline/khasra_owner.py with persistent Jaipur code cache."""

    def __init__(self):
        self._lock = threading.Lock()
        self._session_local = threading.local()
        self._owner_cache = {}
        self._levels_cache = {}
        self._index = self._load_cache()

    def _load_cache(self):
        if CACHE_PATH.exists():
            try:
                data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("tehsils", {})
                    data.setdefault("sheets", {})
                    data.setdefault("bhucode_map", {})
                    data.setdefault("ri_remap", {})
                    return data
            except (OSError, ValueError):
                pass
        return {"tehsils": {}, "sheets": {}, "bhucode_map": {}, "ri_remap": {}}

    def _save_cache(self):
        try:
            CACHE_PATH.write_text(
                json.dumps(self._index, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _get_session(self):
        sess = getattr(self._session_local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(
                {
                    "User-Agent": "Mozilla/5.0",
                    "Referer": ko.BASE + "Viewmap/",
                    "X-Requested-With": "XMLHttpRequest",
                }
            )
            # Best-effort cookie warm-up (Viewmap HTML sometimes returns 503 while REST stays 200)
            try:
                sess.get(ko.BASE + "Viewmap/", timeout=15)
            except requests.RequestException:
                pass
            self._session_local.session = sess
        return sess

    def get_children(self, codes):
        key = ",".join(codes)
        with self._lock:
            cached = self._levels_cache.get(key)
        if cached is not None:
            return cached

        sess = self._get_session()
        items = ko.children(sess, codes)
        with self._lock:
            self._levels_cache[key] = items
        return items

    def _ensure_tehsil_index(self, dist_code, tehsil_code):
        cache_key = tehsil_code if dist_code == JAIPUR_DIST_CODE else f"{dist_code}:{tehsil_code}"
        with self._lock:
            existing = self._index["tehsils"].get(cache_key)
        if existing:
            return existing

        villages = {}
        names = {}
        ris = self.get_children([dist_code, tehsil_code])
        for ri_code, _ in ris:
            try:
                halkas = self.get_children([dist_code, tehsil_code, ri_code])
            except ko.LookupFailed:
                continue
            for halka_code, _ in halkas:
                try:
                    vills = self.get_children(
                        [dist_code, tehsil_code, ri_code, halka_code]
                    )
                except ko.LookupFailed:
                    continue
                for v_code, v_name in vills:
                    # Prefer current (चालु) entry if a village appears twice
                    if v_code not in villages or "चालु" in v_name:
                        villages[v_code] = [
                            dist_code,
                            tehsil_code,
                            ri_code,
                            halka_code,
                            v_code,
                        ]
                        names[v_code] = v_name

        entry = {"villages": villages, "names": names}
        with self._lock:
            self._index["tehsils"][cache_key] = entry
            self._save_cache()
        return entry

    def get_sheets(self, village_codes):
        gis_prefix = "".join(village_codes)
        with self._lock:
            cached = self._index["sheets"].get(gis_prefix)
        if cached:
            return cached

        items = self.get_children(village_codes)
        sheets = [code for code, _ in items]
        with self._lock:
            self._index["sheets"][gis_prefix] = sheets
            self._save_cache()
        return sheets

    def _fingerprint_village(self, dist_code, tehsil_code, bhucode, samples):
        """Auto-identify a Bhu Naksha village from sibling (khasra, area_ha) plot fingerprints.

        Accepts a village only when multiple plots match both Khasra ID and area (or a
        distinctive subdivided Khasra matches uniquely with low error) and strictly beats
        the runner-up candidate.
        """
        valid_samples = []
        seen = set()
        for item in samples:
            kid = clean_str(item.get("khasra"))
            try:
                est_ha = float(item.get("area_ha", 0))
            except (TypeError, ValueError):
                est_ha = 0.0
            if kid and kid not in seen and KHASRA_RE.fullmatch(kid) and est_ha > 0.015:
                seen.add(kid)
                valid_samples.append((kid, est_ha))
        if not valid_samples:
            return None, "", ""

        # Prefer subdivided Khasra numbers (containing '/') and larger plots (less tile noise)
        valid_samples.sort(key=lambda kv: ("/" not in kv[0], -kv[1]))
        probe_samples = valid_samples[:4]

        idx = self._ensure_tehsil_index(dist_code, tehsil_code)
        vills = idx["villages"]
        names = idx["names"]

        def score_village(entry):
            vc, codes = entry
            sheets = self.get_sheets_cached_or_default(codes)
            gis_prefix = "".join(codes) + sheets[0]
            sess = requests.Session()
            sess.headers.update(
                {
                    "User-Agent": "Mozilla/5.0",
                    "Referer": ko.BASE + "Viewmap/",
                    "X-Requested-With": "XMLHttpRequest",
                }
            )
            matched = 0
            errs = []
            for kid, est_ha in probe_samples:
                try:
                    r = sess.post(
                        ko.BASE + "rest/MapInfo/getPlotInfo",
                        data={
                            "state": ko.STATE,
                            "giscode": gis_prefix,
                            "plotno": kid,
                            "srcpage": "viewmap",
                        },
                        timeout=15,
                    )
                    if r.status_code == 200 and r.text.strip():
                        info = r.json().get("info", "")
                        m = AREA_HA_RE.search(info)
                        if m:
                            portal_ha = float(m.group(1))
                            err = abs(portal_ha - est_ha) / max(est_ha, 0.005)
                            if err < 0.35:
                                matched += 1
                                errs.append(err)
                except (requests.RequestException, ValueError):
                    continue
            if matched == 0:
                return None
            avg_err = sum(errs) / len(errs)
            return (matched, -avg_err, avg_err, vc, codes, names.get(vc, ""))

        with ThreadPoolExecutor(max_workers=12) as ex:
            results = [res for res in ex.map(score_village, vills.items()) if res]

        if not results:
            return None, "", ""

        results.sort(key=lambda t: (t[0], t[1]), reverse=True)
        best = results[0]
        best_matched, _, best_err, best_vc, best_codes, best_name = best
        runner_up = results[1] if len(results) > 1 else None

        confident = False
        if best_matched >= 2:
            if runner_up is None or best_matched > runner_up[0]:
                confident = True
            elif best_err < runner_up[2] * 0.5:
                confident = True
        elif best_matched == 1 and runner_up is None and best_err < 0.15:
            # Allow unique single match only for a subdivided khasra with tight area match
            if any("/" in k for k, _ in probe_samples):
                confident = True

        if not confident:
            return None, "", ""

        if bhucode:
            with self._lock:
                self._index["bhucode_map"][bhucode] = best_codes
                self._save_cache()
        return best_codes, best_name, "AUTO_FINGERPRINT"

    def get_sheets_cached_or_default(self, village_codes):
        gis_prefix = "".join(village_codes)
        with self._lock:
            cached = self._index["sheets"].get(gis_prefix)
        if cached:
            return cached
        return ["001"]

    def _resolve_district_and_tehsil(self, district_name, tehsil_name):
        dist_key = clean_str(district_name).upper()
        teh_key = clean_str(tehsil_name).upper()
        base_dist = DISTRICT_CODE_BY_NAME.get(dist_key, "")

        # Check Salumber first if district is Udaipur (pre-split tiles tag Salumber as Udaipur)
        if base_dist == UDAIPUR_DIST_CODE and teh_key in TEHSIL_CODES_BY_DISTRICT[SALUMBER_DIST_CODE]:
            return SALUMBER_DIST_CODE, TEHSIL_CODES_BY_DISTRICT[SALUMBER_DIST_CODE][teh_key]

        if base_dist:
            t_code = TEHSIL_CODES_BY_DISTRICT.get(base_dist, {}).get(teh_key, "")
            return base_dist, t_code

        # Fallback: infer district from tehsil name
        for d_code, t_map in TEHSIL_CODES_BY_DISTRICT.items():
            if teh_key in t_map:
                return d_code, t_map[teh_key]
        return "", ""

    def _split_19digit_bhucode(self, bhucode):
        """Split a full 19-digit Bhu Naksha BHUCODE: DD|TTT|RRRR|HHHHH|VVVVV."""
        if len(bhucode) == 19 and bhucode.isdigit():
            dd = bhucode[0:2]
            ttt = bhucode[2:5]
            if dd == UDAIPUR_DIST_CODE and ttt in SALUMBER_SPLIT_TEHSILS:
                dd = SALUMBER_DIST_CODE
            return [dd, ttt, bhucode[5:9], bhucode[9:14], bhucode[14:19]]
        return None

    def _lookup_village_name_cached(self, codes):
        d_code, t_code, v_code = codes[0], codes[1], codes[4]
        key = t_code if d_code == JAIPUR_DIST_CODE else f"{d_code}:{t_code}"
        with self._lock:
            t_idx = self._index["tehsils"].get(key, {})
        return t_idx.get("names", {}).get(v_code, "")

    def _get_village_status_name(self, codes):
        """Return the official Bhu Naksha village label (e.g. 'बिछडी (गत)' or 'बिछडी (चालु)')."""
        if not codes or len(codes) < 5:
            return ""
        cached_name = self._lookup_village_name_cached(codes)
        if cached_name:
            return cached_name
        try:
            items = self.get_children(codes[:4])
        except ko.LookupFailed:
            return ""
        target_v = codes[4]
        best = ""
        for vc, vn in items:
            if vc == target_v:
                if "चालु" in vn:
                    return vn
                best = vn
        return best

    @staticmethod
    def _is_deactivated_name(village_name):
        return bool(village_name) and "(गत)" in village_name

    def _get_district_search_group(self, dist_code):
        if not dist_code:
            return []
        if dist_code == UDAIPUR_DIST_CODE:
            return [UDAIPUR_DIST_CODE, SALUMBER_DIST_CODE]
        if dist_code == SALUMBER_DIST_CODE:
            return [SALUMBER_DIST_CODE, UDAIPUR_DIST_CODE]
        return [dist_code]

    def _find_nic_candidates(self, dist_code, nic, skip_codes=None, scan_uncached=False):
        """Find all Bhu Naksha village code paths matching VILL_CODE_NIC, preferring '(चालु)' over '(गत)'."""
        if not nic:
            return []
        nic_variants = [nic, nic.zfill(5)] if nic.isdigit() else [nic]
        skip_tuple = tuple(skip_codes) if skip_codes else None
        search_dists = self._get_district_search_group(dist_code)

        found = {}  # tuple(codes) -> (is_active, is_not_old, codes, name)

        def collect_from_index(idx):
            if not idx:
                return
            for nv in nic_variants:
                if nv in idx["villages"]:
                    codes = idx["villages"][nv]
                    ct = tuple(codes)
                    if ct == skip_tuple:
                        continue
                    vname = idx["names"].get(nv, "")
                    is_active = 1 if "चालु" in vname else 0
                    is_not_old = 0 if self._is_deactivated_name(vname) else 1
                    prev = found.get(ct)
                    if prev is None or (is_active, is_not_old) > (prev[0], prev[1]):
                        found[ct] = (is_active, is_not_old, codes, vname)

        # 1. Search already-cached tehsils first (fast!)
        with self._lock:
            cached_items = list(self._index["tehsils"].items())
        for key, idx in cached_items:
            d_of_key = JAIPUR_DIST_CODE if ":" not in key else key.split(":")[0]
            if not search_dists or d_of_key in search_dists:
                collect_from_index(idx)

        # Return immediately if we already found an active (चालु) match in cache
        if any(item[0] == 1 for item in found.values()):
            ranked = sorted(found.values(), key=lambda t: (t[0], t[1]), reverse=True)
            return [(codes, name) for _, _, codes, name in ranked]

        # 2. Optionally scan remaining uncached tehsils in the district (+ split district)
        if scan_uncached and search_dists:
            with self._lock:
                cached_keys = set(self._index["tehsils"].keys())
            missing_pairs = []
            for d_code in search_dists:
                for t_code in sorted(set(TEHSIL_CODES_BY_DISTRICT.get(d_code, {}).values())):
                    key = t_code if d_code == JAIPUR_DIST_CODE else f"{d_code}:{t_code}"
                    if key not in cached_keys:
                        missing_pairs.append((d_code, t_code))

            if missing_pairs:
                def _index_pair(pair):
                    try:
                        return self._ensure_tehsil_index(pair[0], pair[1])
                    except ko.LookupFailed:
                        return None

                with ThreadPoolExecutor(max_workers=6) as ex:
                    for idx in ex.map(_index_pair, missing_pairs):
                        collect_from_index(idx)

        ranked = sorted(found.values(), key=lambda t: (t[0], t[1]), reverse=True)
        return [(codes, name) for _, _, codes, name in ranked]

    def _probe_sheets(self, village_codes):
        """Try fetching sheet list for exact village_codes without raising; return list or None."""
        gis_prefix = "".join(village_codes)
        with self._lock:
            cached = self._index["sheets"].get(gis_prefix)
        if cached:
            return cached
        try:
            sess = requests.Session()
            sess.headers.update(
                {
                    "User-Agent": "Mozilla/5.0",
                    "Referer": ko.BASE + "Viewmap/",
                    "X-Requested-With": "XMLHttpRequest",
                }
            )
            items = ko.children(sess, village_codes)
            sheets = [code for code, _ in items]
            with self._lock:
                self._index["sheets"][gis_prefix] = sheets
                self._save_cache()
            return sheets
        except ko.LookupFailed:
            return None

    def _resolve_split_bhucode(self, direct_codes, bhu):
        """Resolve a 19-digit BHUCODE even after district/tehsil reorganization (e.g. Mavli -> Ghasa)."""
        orig_d, orig_t, ri, halka, vill = direct_codes
        ri_key = f"{orig_d}:{orig_t}:{ri}"

        # 1. Exact code directly from tile
        if self._probe_sheets(direct_codes):
            return direct_codes, "DIRECT_BHUCODE"

        # 2. Previously learned (old_dist, old_tehsil, ri) -> (new_dist, new_tehsil) remap
        with self._lock:
            remapped = self._index["ri_remap"].get(ri_key)
        if remapped and len(remapped) == 2:
            cand = [remapped[0], remapped[1], ri, halka, vill]
            if self._probe_sheets(cand):
                with self._lock:
                    self._index["bhucode_map"][bhu] = cand
                    self._save_cache()
                return cand, "BHUCODE_REMAP"

        # 3. Same tehsil across split district (27 <-> 46 for Salumber)
        candidates = []
        seen = {tuple(direct_codes)}
        alt_dists = []
        if orig_d == UDAIPUR_DIST_CODE:
            alt_dists.append(SALUMBER_DIST_CODE)
        elif orig_d == SALUMBER_DIST_CODE:
            alt_dists.append(UDAIPUR_DIST_CODE)

        for ad in alt_dists:
            cand = [ad, orig_t, ri, halka, vill]
            if tuple(cand) not in seen:
                seen.add(tuple(cand))
                candidates.append(cand)

        # 4. Same district (plus split district) across all tehsils, keeping RI|Halka|Village intact
        dist_group = [orig_d] + alt_dists
        for d_code in dist_group:
            t_codes = sorted(set(TEHSIL_CODES_BY_DISTRICT.get(d_code, {}).values()))
            for t_code in t_codes:
                cand = [d_code, t_code, ri, halka, vill]
                if tuple(cand) not in seen:
                    seen.add(tuple(cand))
                    candidates.append(cand)

        if not candidates:
            return None, ""

        # Probe candidates in parallel (first match wins; typically ~1s across ~17 tehsils)
        with ThreadPoolExecutor(max_workers=10) as ex:
            for cand, sheets in zip(candidates, ex.map(self._probe_sheets, candidates)):
                if sheets:
                    with self._lock:
                        self._index["bhucode_map"][bhu] = cand
                        self._index["ri_remap"][ri_key] = [cand[0], cand[1]]
                        self._save_cache()
                    return cand, "DIRECT_BHUCODE_REMAPPED"

        return None, ""

    def resolve_village(self, district_name, tehsil_name, vill_code_nic, bhucode, samples=None):
        """Return (codes_5, village_name_hi, matched_by) or (None, '', '').

        Strictly rejects deactivated '(गत)' ghost villages in favor of current '(चालु)' entries.
        """
        dist_code, tehsil_code = self._resolve_district_and_tehsil(district_name, tehsil_name)
        nic = clean_str(vill_code_nic)
        bhu = clean_str(bhucode)
        fallback_old = None

        # Derive NIC code from the last 5 digits of a 19-digit BHUCODE if tile left VILL_CODE_NIC blank
        if not nic and len(bhu) == 19 and bhu.isdigit():
            nic = bhu[14:19]

        # 0. Check previously cached BHUCODE -> village codes mapping first (unless it's a '(गत)' ghost)
        if bhu:
            with self._lock:
                known_codes = self._index["bhucode_map"].get(bhu)
            if known_codes and len(known_codes) == 5:
                vname = self._get_village_status_name(known_codes)
                if not self._is_deactivated_name(vname):
                    return known_codes, vname, "BHUCODE_CACHE"
                fallback_old = (known_codes, vname, "BHUCODE_CACHE")

        # 1. Direct 19-digit BHUCODE (with automatic split-district & split-tehsil remap)
        #    Reject if Bhu Naksha marks that entry '(गत)' (deactivated/migrated to another tehsil/RI).
        direct_codes = self._split_19digit_bhucode(bhu)
        if direct_codes:
            resolved_codes, how = self._resolve_split_bhucode(direct_codes, bhu)
            if resolved_codes:
                vname = self._get_village_status_name(resolved_codes)
                if not self._is_deactivated_name(vname):
                    return resolved_codes, vname, how
                # Old '(गत)' ghost entry! Don't save/trust it — search for the current '(चालु)' village.
                fallback_old = (resolved_codes, vname, how)

        # 2. Check already-cached tehsils for VILL_CODE_NIC (preferring '(चालु)')
        if nic:
            cached_cands = self._find_nic_candidates(
                dist_code,
                nic,
                skip_codes=fallback_old[0] if fallback_old else None,
                scan_uncached=False,
            )
            if cached_cands and "चालु" in cached_cands[0][1]:
                codes, vname = cached_cands[0]
                if bhu:
                    with self._lock:
                        self._index["bhucode_map"][bhu] = codes
                        self._save_cache()
                how = "VILL_CODE_NIC_ACTIVE" if fallback_old else "VILL_CODE_NIC"
                return codes, vname, how

        # 3. Exact VILL_CODE_NIC inside the parcel's District + Tehsil
        nic_variants = [nic, nic.zfill(5)] if nic and nic.isdigit() else ([nic] if nic else [])
        if nic_variants and dist_code and tehsil_code:
            idx = self._ensure_tehsil_index(dist_code, tehsil_code)
            for nv in nic_variants:
                if nv in idx["villages"]:
                    codes = idx["villages"][nv]
                    vname = idx["names"].get(nv, "")
                    if not self._is_deactivated_name(vname):
                        if bhu:
                            with self._lock:
                                self._index["bhucode_map"][bhu] = codes
                                self._save_cache()
                        return codes, vname, "VILL_CODE_NIC"
                    if fallback_old is None:
                        fallback_old = (codes, vname, "VILL_CODE_NIC")

        # 4. Full-district scan for active '(चालु)' village matching VILL_CODE_NIC
        #    (handles ANY reorganized tehsil/RI where old entry is '(गत)' or missing)
        if nic and dist_code:
            all_cands = self._find_nic_candidates(
                dist_code,
                nic,
                skip_codes=fallback_old[0] if fallback_old else None,
                scan_uncached=True,
            )
            if all_cands:
                codes, vname = all_cands[0]
                if bhu:
                    with self._lock:
                        self._index["bhucode_map"][bhu] = codes
                        self._save_cache()
                how = "VILL_CODE_NIC_ACTIVE" if fallback_old else "VILL_CODE_NIC_DISTRICT_SCAN"
                return codes, vname, how

        # 5. Automatic multi-plot fingerprint matching for municipal (no-NIC) pockets
        if dist_code and tehsil_code and samples and fallback_old is None:
            return self._fingerprint_village(dist_code, tehsil_code, bhu, samples)

        if fallback_old is not None:
            return fallback_old

        return None, "", ""

    def _reset_session(self):
        self._session_local.session = None
        return self._get_session()

    def _fetch_nakal_fallback(self, sess, giscode, khasra, timeout=8):
        """Fetch Bhu Naksha's PlotReportRJ HTML for land class (भूमि किस्म), old Khata, or blank-info fallback."""
        try:
            r = sess.post(
                ko.BASE + "rest/LPMReportRJ/PlotReportRJ",
                data={
                    "state": ko.STATE,
                    "giscode": giscode,
                    "plotno": khasra,
                    "sameownerplotreport": "false",
                    "derivedlayerids": "-1,",
                    "selectedlayerids": "-1,",
                    "scaletextfield": "0",
                    "logged": "",
                },
                timeout=timeout,
            )
            if r.status_code != 200 or not r.text:
                return None
        except requests.RequestException:
            return None
        parsed = parse_nakal_html(r.text)
        if parsed["owners"] or parsed["raw_info"] or parsed.get("land_type") or parsed.get("old_khata_no"):
            return parsed
        return None

    def fetch_owner(self, village_codes, khasra, sheet=None, village_hi="", matched_by="MANUAL"):
        khasra = clean_str(khasra)
        if not KHASRA_RE.fullmatch(khasra):
            raise ko.LookupFailed(
                f"Invalid khasra number: '{khasra}' (expected e.g. 12 or 1256/287)"
            )

        sheets = [clean_str(sheet)] if clean_str(sheet) else self.get_sheets(village_codes)
        if not sheets:
            raise ko.LookupFailed("No map sheets found for this village on Bhu Naksha.")

        sess = self._get_session()
        now = time.time()
        last_error = None
        fallback_blank_result = None

        for sh in sheets:
            giscode = "".join(village_codes) + sh
            cache_key = (giscode, khasra)
            with self._lock:
                cached = self._owner_cache.get(cache_key)
            if cached and (now - cached[0]) < OWNER_CACHE_TTL and not cached[1].get("no_owner_text"):
                return dict(cached[1], matched_by=matched_by, cached=True)

            r = ko.post(
                sess,
                "rest/MapInfo/getPlotInfo",
                state=ko.STATE,
                giscode=giscode,
                plotno=khasra,
                srcpage="viewmap",
            )
            if not r.text.strip():
                # Retry once with a fresh session in case the load-balanced node/session was stale
                sess = self._reset_session()
                r = ko.post(
                    sess,
                    "rest/MapInfo/getPlotInfo",
                    state=ko.STATE,
                    giscode=giscode,
                    plotno=khasra,
                    srcpage="viewmap",
                )
            if not r.text.strip():
                # Final fallback: PlotReportRJ can occasionally resolve plots missing from getPlotInfo
                nakal = self._fetch_nakal_fallback(sess, giscode, khasra)
                if nakal and nakal["owners"]:
                    nakal_url = f"{ko.BASE}08/plotreportRJ.jsp?state={ko.STATE}&giscode={giscode}&plotno={khasra}"
                    owner_details = nakal.get("owner_details") or []
                    deal_risk = build_deal_risk(
                        owner_details,
                        nakal["owners"],
                        nakal.get("land_type", ""),
                        None,
                        None,
                        [],
                    )
                    result = {
                        "ok": True,
                        "khasra": khasra,
                        "giscode": giscode,
                        "codes": village_codes,
                        "sheet": sh,
                        "village_hi": village_hi,
                        "gisinfo": "",
                        "nakal_url": nakal_url,
                        "same_owner_nakal_url": f"{nakal_url}&sameownerplotreport=Y",
                        "owners": nakal["owners"],
                        "owner_details": owner_details,
                        "owner_plots": [],
                        "area_text": nakal["area_text"],
                        "khata_no": nakal["khata_no"],
                        "old_khata_no": nakal.get("old_khata_no", ""),
                        "land_type": nakal.get("land_type", ""),
                        "deal_risk": deal_risk,
                        "raw_info": nakal["raw_info"],
                        "matched_by": matched_by,
                        "source_endpoint": "PlotReportRJ",
                        "cached": False,
                    }
                    with self._lock:
                        self._owner_cache[cache_key] = (now, result)
                    return result
                last_error = (
                    f"Khasra '{khasra}' was not found on sheet {sh}."
                    + (" Sub-divided numbers (with /) may differ on live Bhu Naksha." if "/" in khasra else "")
                )
                continue

            try:
                data = r.json()
            except ValueError:
                raise ko.LookupFailed("Portal returned an unexpected response format.")

            info = str(data.get("info") or "")
            gisinfo = clean_str(data.get("gisinfo"))
            formatted_area = clean_str(data.get("formatedArea"))
            owner_plots = data.get("ownerplots") if isinstance(data.get("ownerplots"), list) else []
            owner_plots = [str(x).strip() for x in owner_plots if str(x).strip()]
            ror_area_sqm = None
            map_area_sqm = None
            try:
                if data.get("area") is not None:
                    ror_area_sqm = float(data.get("area"))
            except (TypeError, ValueError):
                pass
            try:
                if data.get("map_area") is not None:
                    map_area_sqm = float(data.get("map_area"))
            except (TypeError, ValueError):
                pass
            nakal_url = f"{ko.BASE}08/plotreportRJ.jsp?state={ko.STATE}&giscode={giscode}&plotno={khasra}"
            same_owner_nakal_url = f"{nakal_url}&sameownerplotreport=Y"

            # Extract Hindi village name from gisinfo if village_hi wasn't already populated
            resolved_village_hi = village_hi
            if not resolved_village_hi and gisinfo:
                m_vill = re.search(r"गाँव\s*:\s*\d+\s*([^,]+)", gisinfo)
                if m_vill:
                    resolved_village_hi = m_vill.group(1).strip()

            parsed = parse_plot_info(info)
            land_type = ""
            old_khata_no = ""
            source_endpoint = "getPlotInfo"

            # If getPlotInfo returned a polygon with blank/unparsed owner text:
            # 1) retry getPlotInfo with a fresh session (handles stale node/transient drop),
            # 2) fall back to PlotReportRJ HTML (uses a separate server endpoint with full ROR text).
            if not parsed["owners"] and not parsed["raw_info"]:
                sess = self._reset_session()
                r_retry = ko.post(
                    sess,
                    "rest/MapInfo/getPlotInfo",
                    state=ko.STATE,
                    giscode=giscode,
                    plotno=khasra,
                    srcpage="viewmap",
                )
                if r_retry.text.strip():
                    try:
                        retry_data = r_retry.json()
                        retry_info = str(retry_data.get("info") or "")
                        retry_parsed = parse_plot_info(retry_info)
                        if retry_parsed["owners"] or retry_parsed["raw_info"]:
                            parsed = retry_parsed
                            gisinfo = clean_str(retry_data.get("gisinfo")) or gisinfo
                            formatted_area = clean_str(retry_data.get("formatedArea")) or formatted_area
                            if isinstance(retry_data.get("ownerplots"), list):
                                owner_plots = [str(x).strip() for x in retry_data["ownerplots"] if str(x).strip()]
                            source_endpoint = "getPlotInfo_retry"
                    except ValueError:
                        pass

            # Enrich with PlotReportRJ for official land class (भूमि किस्म) & old Khata number
            # (use a short timeout when getPlotInfo already succeeded so a slow report server never stalls clicks).
            nakal_timeout = 12 if (not parsed["owners"] and not parsed["raw_info"]) else 5
            nakal = self._fetch_nakal_fallback(sess, giscode, khasra, timeout=nakal_timeout)
            if nakal:
                land_type = nakal.get("land_type", "")
                old_khata_no = nakal.get("old_khata_no", "")
                if not parsed["owners"] and (nakal["owners"] or (nakal["raw_info"] and not parsed["raw_info"])):
                    parsed = {
                        "owners": nakal["owners"] or parsed["owners"],
                        "owner_details": nakal.get("owner_details") or parsed.get("owner_details", []),
                        "area_text": nakal["area_text"] or parsed["area_text"],
                        "khata_no": nakal["khata_no"] or parsed["khata_no"],
                        "raw_info": nakal["raw_info"] or parsed["raw_info"],
                    }
                    source_endpoint = "PlotReportRJ"

            area_text = parsed["area_text"] or (f"{formatted_area} Hectare" if formatted_area else "")
            owner_details = parsed.get("owner_details") or []
            deal_risk = build_deal_risk(
                owner_details,
                parsed["owners"],
                land_type,
                ror_area_sqm,
                map_area_sqm,
                owner_plots,
            )

            result = {
                "ok": True,
                "khasra": khasra,
                "giscode": giscode,
                "codes": village_codes,
                "sheet": sh,
                "village_hi": resolved_village_hi,
                "gisinfo": gisinfo,
                "nakal_url": nakal_url,
                "same_owner_nakal_url": same_owner_nakal_url,
                "owners": parsed["owners"],
                "owner_details": owner_details,
                "owner_plots": owner_plots,
                "area_text": area_text,
                "khata_no": parsed["khata_no"],
                "old_khata_no": old_khata_no,
                "land_type": land_type,
                "deal_risk": deal_risk,
                "raw_info": parsed["raw_info"],
                "matched_by": matched_by,
                "source_endpoint": source_endpoint,
                "cached": False,
            }

            if not parsed["owners"] and not parsed["raw_info"]:
                # Do NOT cache empty owner responses so clicking again retries live Bhu Naksha.
                result["no_owner_text"] = True
                result["no_owner_reason"] = (
                    "Bhu Naksha found this plot polygon, but both getPlotInfo and PlotReportRJ "
                    "(after a fresh-session retry) returned no Jamabandi ownership text. Click the "
                    "Official Nakal button below to verify directly on the portal."
                )
                if fallback_blank_result is None:
                    fallback_blank_result = result
                continue

            with self._lock:
                self._owner_cache[cache_key] = (now, result)
            return result

        if fallback_blank_result is not None:
            return fallback_blank_result

        raise ko.LookupFailed(last_error or f"Khasra '{khasra}' not found on this village.")


class DeedNotesStore:
    """Thread-safe local JSON store for investor-verified e-Panjiyan deed & EC logs per parcel."""

    def __init__(self, path=DEED_NOTES_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data = {}
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._data = raw
        except (OSError, ValueError):
            self._data = {}

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list_notes(self, parcel_key):
        k = clean_str(parcel_key)
        if not k:
            return []
        with self._lock:
            return list(self._data.get(k, []))

    def add_note(self, parcel_key, entry):
        k = clean_str(parcel_key)
        if not k:
            raise ValueError("Missing parcel key.")
        note = {
            "id": f"dn_{int(time.time() * 1000)}",
            "category": clean_str(entry.get("category")) or "deed",
            "deed_type": clean_str(entry.get("deed_type")) or "Sale Deed",
            "doc_no": clean_str(entry.get("doc_no")),
            "year": clean_str(entry.get("year")),
            "status": clean_str(entry.get("status")) or "deed_logged",
            "parties": clean_str(entry.get("parties")),
            "amount": clean_str(entry.get("amount")),
            "notes": clean_str(entry.get("notes")),
            "source": clean_str(entry.get("source")) or "e-Panjiyan",
            "created_at": time.strftime("%d/%m/%Y %H:%M"),
        }
        if not (note["doc_no"] or note["parties"] or note["notes"] or note["amount"]):
            raise ValueError("Enter at least a document number, parties, or note.")
        with self._lock:
            items = self._data.setdefault(k, [])
            items.insert(0, note)
            self._save()
        return note

    def delete_note(self, parcel_key, note_id):
        k = clean_str(parcel_key)
        nid = clean_str(note_id)
        if not k or not nid:
            return False
        with self._lock:
            items = self._data.get(k, [])
            new_items = [x for x in items if x.get("id") != nid]
            if len(new_items) == len(items):
                return False
            if new_items:
                self._data[k] = new_items
            else:
                self._data.pop(k, None)
            self._save()
            return True


SERVICE = BhuNakshaService()
RERA_SERVICE = ReraService()
ZONING_SERVICE = ZoningService()
COURT_SERVICE = RcmsCourtService()
GOVT_SERVICE = GovtProjectsService()
DLC_SERVICE = DlcRateService()
DEED_NOTES = DeedNotesStore()


class AppHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle_owner_lookup(self, payload):
        khasra = clean_str(payload.get("khasra", ""))
        district = clean_str(payload.get("district", ""))
        tehsil = clean_str(payload.get("tehsil", ""))
        village = clean_str(payload.get("village", ""))
        bhucode = clean_str(payload.get("bhucode", ""))
        vill_code_nic = clean_str(payload.get("vill_code_nic", ""))
        samples = payload.get("samples") or []
        if not isinstance(samples, list):
            samples = []

        if not khasra:
            return self._send_json({"ok": False, "error": "Missing Khasra ID."}, status=400)

        try:
            codes, vname_hi, matched_by = SERVICE.resolve_village(
                district, tehsil, vill_code_nic, bhucode, samples=samples
            )
            if not codes:
                return self._send_json(
                    {
                        "ok": False,
                        "error": (
                            f"Could not uniquely match this parcel ({village or 'unknown area'}) "
                            "to a live Bhu Naksha village record automatically. Zoom out slightly "
                            "and click again so more sibling plots are visible, or verify on "
                            "bhunaksha.rajasthan.gov.in."
                        ),
                        "khasra": khasra,
                    }
                )

            primary_result = None
            primary_error = None
            try:
                primary_result = SERVICE.fetch_owner(
                    codes, khasra, village_hi=vname_hi, matched_by=matched_by
                )
            except ko.LookupFailed as e:
                primary_error = str(e)

            # If primary lookup returned real owners/Jamabandi text, return it immediately!
            if primary_result and not primary_result.get("no_owner_text"):
                return self._send_json(primary_result)

            # Universal safety net: if the resolved village returned blank owner text OR missing plot,
            # check if another (चालु) village entry shares the same VILL_CODE_NIC across the district.
            dist_code, _ = SERVICE._resolve_district_and_tehsil(district, tehsil)
            nic_for_retry = vill_code_nic or (
                bhucode[14:19] if len(bhucode) == 19 and bhucode.isdigit() else ""
            )
            if dist_code and nic_for_retry:
                alt_cands = SERVICE._find_nic_candidates(
                    dist_code, nic_for_retry, skip_codes=codes, scan_uncached=True
                )
                for alt_codes, alt_name in alt_cands:
                    try:
                        alt_res = SERVICE.fetch_owner(
                            alt_codes,
                            khasra,
                            village_hi=alt_name,
                            matched_by="VILL_CODE_NIC_ACTIVE",
                        )
                        if alt_res and not alt_res.get("no_owner_text"):
                            if bhucode:
                                with SERVICE._lock:
                                    SERVICE._index["bhucode_map"][bhucode] = alt_codes
                                    SERVICE._save_cache()
                            return self._send_json(alt_res)
                    except ko.LookupFailed:
                        continue

            if primary_result:
                return self._send_json(primary_result)
            return self._send_json({"ok": False, "error": primary_error or "Plot not found.", "khasra": khasra})
        except ko.LookupFailed as e:
            return self._send_json({"ok": False, "error": str(e), "khasra": khasra})

    def _handle_rera_check(self, payload):
        try:
            lat = float(payload.get("lat"))
            lng = float(payload.get("lng"))
        except (TypeError, ValueError):
            return self._send_json({"ok": False, "error": "Missing or invalid lat/lng."}, status=400)
        try:
            radius_m = int(payload.get("radius_m") or 1000)
        except (TypeError, ValueError):
            radius_m = 1000
        khasra = clean_str(payload.get("khasra", ""))
        village = clean_str(payload.get("village", ""))
        parcel_bbox = payload.get("parcel_bbox")
        try:
            res = RERA_SERVICE.check_parcel(
                lat=lat,
                lng=lng,
                radius_m=radius_m,
                khasra=khasra,
                village=village,
                parcel_bbox=parcel_bbox,
            )
            return self._send_json(res)
        except Exception as e:
            return self._send_json({"ok": False, "error": f"RERA lookup failed: {e}"}, status=502)

    def _handle_rcms_check(self, payload):
        district = clean_str(payload.get("district", ""))
        tehsil = clean_str(payload.get("tehsil", ""))
        village_hi = clean_str(payload.get("village_hi", ""))
        khasra = clean_str(payload.get("khasra", ""))
        gisinfo = clean_str(payload.get("gisinfo", ""))
        try:
            res = COURT_SERVICE.search_khasra(district, tehsil, village_hi, khasra, gisinfo=gisinfo)
            return self._send_json(res)
        except Exception as e:
            return self._send_json(
                {
                    "ok": False,
                    "checked": False,
                    "cases": [],
                    "case_count": 0,
                    "error": f"RCMS lookup failed: {e}",
                    "portal_url": "https://gcms.rajasthan.gov.in/gcmsportal/RcmsCaseSearch.aspx",
                },
                status=502,
            )

    def _handle_govt_check(self, payload):
        try:
            lat = float(payload.get("lat"))
            lng = float(payload.get("lng"))
        except (TypeError, ValueError):
            return self._send_json({"ok": False, "error": "Missing or invalid lat/lng."}, status=400)
        try:
            radius_m = int(payload.get("radius_m") or 1000)
        except (TypeError, ValueError):
            radius_m = 1000
        try:
            return self._send_json(GOVT_SERVICE.check_parcel(lat=lat, lng=lng, radius_m=radius_m))
        except Exception as e:
            return self._send_json({"ok": False, "error": f"Govt projects lookup failed: {e}"}, status=502)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path not in (
            "/api/owner",
            "/api/rera/check",
            "/api/deed-notes",
            "/api/courts/rcms",
            "/api/govt/check",
            "/api/dlc",
        ):
            return self._send_json({"ok": False, "error": "Not found"}, status=404)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 65536)) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._send_json({"ok": False, "error": "Invalid JSON body."}, status=400)
        data = payload if isinstance(payload, dict) else {}
        if parsed.path == "/api/rera/check":
            return self._handle_rera_check(data)
        if parsed.path == "/api/govt/check":
            return self._handle_govt_check(data)
        if parsed.path == "/api/dlc":
            try:
                area_val = data.get("area_sqm")
                area_sqm = float(area_val) if area_val is not None and str(area_val).strip() else None
                res = DLC_SERVICE.save_parcel_dlc(
                    parcel_key=clean_str(data.get("parcel_key", "")),
                    rate_val=data.get("rate"),
                    unit=clean_str(data.get("unit", "sqm")) or "sqm",
                    category=clean_str(data.get("category", "")),
                    zone_name=clean_str(data.get("zone_name", "")),
                    source=clean_str(data.get("source", "")),
                    area_sqm=area_sqm,
                )
                return self._send_json(res)
            except (ValueError, TypeError) as e:
                return self._send_json({"ok": False, "error": str(e)}, status=400)
        if parsed.path == "/api/courts/rcms":
            return self._handle_rcms_check(data)
        if parsed.path == "/api/deed-notes":
            try:
                key = clean_str(data.get("parcel_key", ""))
                note = DEED_NOTES.add_note(key, data)
                return self._send_json({"ok": True, "note": note, "notes": DEED_NOTES.list_notes(key)})
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, status=400)
        return self._handle_owner_lookup(data)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        key = clean_str(params.get("key", [""])[0])
        if parsed.path == "/api/dlc":
            deleted = DLC_SERVICE.delete_parcel_dlc(key)
            return self._send_json({"ok": deleted})
        if parsed.path != "/api/deed-notes":
            return self._send_json({"ok": False, "error": "Not found"}, status=404)
        note_id = clean_str(params.get("id", [""])[0])
        deleted = DEED_NOTES.delete_note(key, note_id)
        return self._send_json({"ok": deleted, "notes": DEED_NOTES.list_notes(key)})

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path == "/api/health":
            return self._send_json(
                {
                    "ok": True,
                    "service": "rajasthan-bhunaksha-proxy",
                    "districts": ["JAIPUR", "UDAIPUR", "SALUMBER"],
                }
            )

        if parsed.path == "/api/levels":
            raw_codes = clean_str(params.get("codes", [""])[0])
            codes = [c.strip() for c in raw_codes.split(",") if c.strip()]
            try:
                items = [{"code": c, "name": n} for c, n in SERVICE.get_children(codes)]
                return self._send_json({"ok": True, "items": items})
            except ko.LookupFailed as e:
                return self._send_json({"ok": False, "error": str(e)}, status=502)

        if parsed.path == "/api/owner":
            return self._handle_owner_lookup(
                {
                    "khasra": params.get("khasra", [""])[0],
                    "district": params.get("district", [""])[0],
                    "tehsil": params.get("tehsil", [""])[0],
                    "village": params.get("village", [""])[0],
                    "bhucode": params.get("bhucode", [""])[0],
                    "vill_code_nic": params.get("vill_code_nic", [""])[0],
                    "samples": [],
                }
            )

        if parsed.path == "/api/owner-by-giscode":
            raw_codes = clean_str(params.get("codes", [""])[0])
            codes = [c.strip() for c in raw_codes.split(",") if c.strip()]
            sheet = clean_str(params.get("sheet", [""])[0])
            khasra = clean_str(params.get("khasra", [""])[0])
            bhucode = clean_str(params.get("bhucode", [""])[0])
            village_hi = clean_str(params.get("village_hi", [""])[0])

            if len(codes) != 5 or not khasra:
                return self._send_json(
                    {"ok": False, "error": "Expected 5 location codes and a Khasra ID."},
                    status=400,
                )

            try:
                result = SERVICE.fetch_owner(
                    codes,
                    khasra,
                    sheet=sheet or None,
                    village_hi=village_hi,
                    matched_by="MANUAL",
                )
                village_en = clean_str(params.get("village", [""])[0]).upper()
                if bhucode and result.get("ok") and "M CORP" not in village_en:
                    with SERVICE._lock:
                        SERVICE._index["bhucode_map"][bhucode] = codes
                        SERVICE._save_cache()
                return self._send_json(result)
            except ko.LookupFailed as e:
                return self._send_json({"ok": False, "error": str(e)})

        if parsed.path == "/api/rera/geojson":
            refresh = clean_str(params.get("refresh", [""])[0]) in ("1", "true", "yes")
            try:
                return self._send_json(RERA_SERVICE.get_geojson(force_refresh=refresh))
            except Exception as e:
                return self._send_json({"ok": False, "error": f"RERA GIS load failed: {e}"}, status=502)

        if parsed.path == "/api/rera/check":
            return self._handle_rera_check(
                {
                    "lat": params.get("lat", [""])[0],
                    "lng": params.get("lng", [""])[0],
                    "radius_m": params.get("radius_m", ["1000"])[0],
                    "khasra": params.get("khasra", [""])[0],
                    "village": params.get("village", [""])[0],
                }
            )

        if parsed.path == "/api/rera/project":
            pid = clean_str(params.get("id", [""])[0])
            if not pid:
                return self._send_json({"ok": False, "error": "Missing RERA project id."}, status=400)
            try:
                det = RERA_SERVICE.get_project_detail(pid)
                if not det:
                    return self._send_json({"ok": False, "error": "RERA project not found."}, status=404)
                return self._send_json({"ok": True, "project": det})
            except Exception as e:
                return self._send_json({"ok": False, "error": f"RERA detail fetch failed: {e}"}, status=502)

        if parsed.path == "/api/deed-notes":
            key = clean_str(params.get("key", [""])[0])
            return self._send_json({"ok": True, "notes": DEED_NOTES.list_notes(key)})

        if parsed.path == "/api/zoning/geojson":
            raw_bbox = clean_str(params.get("bbox", [""])[0])
            city = clean_str(params.get("city", ["jaipur"])[0]) or "jaipur"
            try:
                parts = [float(x) for x in raw_bbox.split(",")]
                if len(parts) != 4:
                    raise ValueError("bbox requires 4 numbers")
                return self._send_json(
                    ZONING_SERVICE.get_bbox_geojson(parts[0], parts[1], parts[2], parts[3], city=city)
                )
            except ValueError as e:
                return self._send_json({"ok": False, "error": f"Invalid bbox: {e}"}, status=400)
            except Exception as e:
                return self._send_json({"ok": False, "error": f"Zoning fetch failed: {e}"}, status=502)

        if parsed.path == "/api/courts/rcms":
            return self._handle_rcms_check(
                {
                    "district": params.get("district", [""])[0],
                    "tehsil": params.get("tehsil", [""])[0],
                    "village_hi": params.get("village_hi", [""])[0],
                    "khasra": params.get("khasra", [""])[0],
                }
            )

        if parsed.path == "/api/govt/geojson":
            try:
                return self._send_json(GOVT_SERVICE.get_geojson())
            except Exception as e:
                return self._send_json({"ok": False, "error": f"Govt GIS load failed: {e}"}, status=502)

        if parsed.path == "/api/govt/check":
            return self._handle_govt_check(
                {
                    "lat": params.get("lat", [""])[0],
                    "lng": params.get("lng", [""])[0],
                    "radius_m": params.get("radius_m", ["1000"])[0],
                }
            )

        if parsed.path == "/api/govt/project":
            pid = clean_str(params.get("id", [""])[0])
            proj = GOVT_SERVICE.get_project(pid)
            if not proj:
                return self._send_json({"ok": False, "error": "Govt project not found."}, status=404)
            return self._send_json({"ok": True, "project": proj})

        if parsed.path == "/api/dlc":
            key = clean_str(params.get("key", [""])[0])
            raw_area = clean_str(params.get("area_sqm", [""])[0])
            try:
                area_sqm = float(raw_area) if raw_area else None
            except ValueError:
                area_sqm = None
            return self._send_json(DLC_SERVICE.get_parcel_dlc(key, area_sqm=area_sqm))

        if parsed.path == "/api/zoning/check":
            try:
                lat = float(params.get("lat", [""])[0])
                lng = float(params.get("lng", [""])[0])
            except (TypeError, ValueError):
                return self._send_json({"ok": False, "error": "Missing or invalid lat/lng."}, status=400)
            city = clean_str(params.get("city", [""])[0])
            try:
                return self._send_json(ZONING_SERVICE.check_point(lat, lng, city=city))
            except Exception as e:
                return self._send_json({"ok": False, "error": f"Zoning check failed: {e}"}, status=502)

        # Block direct HTTP access to internal Python scripts and cache files
        if parsed.path.startswith("/pipeline/") or parsed.path.endswith(".py"):
            return self._send_json({"ok": False, "error": "Forbidden"}, status=403)

        return super().do_GET()

    def end_headers(self):
        buf = getattr(self, "_headers_buffer", [])
        if not any(b"cache-control:" in line.lower() for line in buf):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        super().end_headers()

    def log_message(self, fmt, *args):
        if "/api/" in (args[0] if args else ""):
            sys.stderr.write(f"[API] {fmt % args}\n")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    RERA_SERVICE.warm_up_async()
    server = ThreadingHTTPServer((HOST, PORT), AppHandler)
    print(f"Jaipur & Udaipur Plots + Bhu Naksha + RERA server running at http://{HOST}:{PORT}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
