#!/usr/bin/env python3
"""Live Rajasthan Revenue Court (RCMS) case lookup via gcms.rajasthan.gov.in.

Queries https://gcms.rajasthan.gov.in/gcmsportal/RcmsCaseSearch.aspx (no CAPTCHA)
by District -> Tehsil -> Village -> Khasra and returns any matching revenue
court disputes (SDM / Tehsildar / Collector / Revenue Appellate cases).
"""

import html as html_lib
import re
import threading
import time
import unicodedata

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

RCMS_URL = "https://gcms.rajasthan.gov.in/gcmsportal/RcmsCaseSearch.aspx"
RCMS_CACHE_TTL = 1800  # 30 minutes

# English/tile tehsil names -> Hindi substrings used in RCMS ddlTehsil
TEHSIL_HI_HINTS = {
    "JAIPUR": ["जयपुर"],
    "AMER": ["आमेर", "अमेर"],
    "AMBER": ["आमेर", "अमेर"],
    "SANGANER": ["सांगानेर"],
    "JHOTWARA": ["झोटवाड़ा", "झोटवाडा"],
    "CHAKSU": ["चाकसू"],
    "CHOMU": ["चौमूं", "चौमू"],
    "BASSI": ["बस्सी"],
    "SHAHPURA": ["शाहपुरा"],
    "PHAGI": ["फागी"],
    "DUDU": ["दूदू"],
    "JAMWARAMGARH": ["जमवारामगढ़", "जमवारामगढ"],
    "JAMWA RAMGARH": ["जमवारामगढ़", "जमवारामगढ"],
    "KOTKHAWDA": ["कोटखावदा"],
    "KALWAR": ["कालवाड़", "कालवाड"],
    "JALSU": ["जालसू"],
    "JOBNER": ["जोबनेर"],
    "TUNGA": ["तूंगा"],
    "ANDHI": ["आंधी"],
    "MADHORAJPURA": ["माधोराजपुरा"],
    "RAMPURA DABRI": ["रामपुरा डाबड़ी", "रामपुरा डाबरी"],
    "PHULERA": ["फुलेरा", "सांभर"],
    "SAMBHAR": ["सांभर", "फुलेरा"],
    "MOZAMABAD": ["मौजमाबाद", "मोजमाबाद"],
    "KISHANGARH RENWAL": ["किशनगढ़ रेनवाल", "रेनवाल"],
    "GIRWA": ["गिर्वा"],
    "BADGAON": ["बड़गांव", "बडगाँव", "बड़गाँव"],
    "KURABAD": ["कुराबड़", "कुराबड", "कुरावड़"],
    "BARAPAL": ["बारापाल"],
    "MAVLI": ["मावली"],
    "GHASA": ["घासा"],
    "VALLABHNAGAR": ["वल्लभनगर"],
    "BHINDER": ["भीण्डर", "भींडर"],
    "KANOD": ["कानोड़", "कानोड"],
    "GOGUNDA": ["गोगुन्दा", "गोगुंदा"],
    "SAYRA": ["सायरा"],
    "JHADOL": ["झाडोल", "झाड़ोल"],
    "PHALASIYA": ["फलासिया", "फलासियां"],
    "KOTRA": ["कोटड़ा", "कोटडा"],
    "KHERWARA": ["खेरवाड़ा", "खेरवाडा"],
    "NAYAGAON": ["नयागांव", "नयागाँव"],
    "RISHABHDEO": ["ऋषभदेव"],
    "SALUMBER": ["सलूम्बर", "सलूंबर"],
    "SARADA": ["सराड़ा", "सराडा"],
    "LASADIYA": ["लसाड़िया", "लसाडिया"],
    "SEMARI": ["सेमारी"],
    "JHALLARA": ["झल्लारा"],
}


def _norm_hi(s):
    s = unicodedata.normalize("NFC", str(s or ""))
    s = re.sub(r"\([^)]*\)", " ", s)  # strip (चालु), (गत), (ग्रामीण)
    s = re.sub(r"[\s\.\-_,/]+", "", s)
    # Normalize nukta / anusvara variations for looser Hindi matching
    s = s.replace("ड़", "ड़").replace("ढ़", "ढ़").replace("ँ", "ं")
    return s.strip().lower()


def _extract_hidden(text):
    fields = {}
    for m in re.finditer(r'<input[^>]+type=["\']hidden["\'][^>]*>', text, re.I):
        tag = m.group(0)
        nm = re.search(r'name=["\']([^"\']+)["\']', tag, re.I)
        vm = re.search(r'value=["\']([^"\']*)["\']', tag, re.I)
        if nm:
            fields[nm.group(1)] = html_lib.unescape(vm.group(1)) if vm else ""
    return fields


def _extract_options(text, select_id):
    m = re.search(
        rf'<select[^>]*id=["\']{re.escape(select_id)}["\'][^>]*>(.*?)</select>',
        text,
        re.S | re.I,
    )
    if not m:
        return []
    out = []
    for v, t in re.findall(
        r'<option[^>]*value=["\']([^"\']*)["\'][^>]*>([^<]*)</option>', m.group(1), re.I
    ):
        val = html_lib.unescape(v).strip()
        txt = html_lib.unescape(t).strip()
        if val and txt.lower() != "select":
            out.append((val, txt))
    return out


def _parse_case_tables(html_text):
    cases = []
    for tbl in re.findall(r"<table[^>]*>(.*?)</table>", html_text, re.S | re.I):
        if "वाद संख्या" not in tbl and "अदालत का नाम" not in tbl:
            continue
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tbl, re.S | re.I)
        if len(rows) < 2:
            continue
        for row in rows[1:]:
            cells = [
                re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(c))).strip()
                for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S | re.I)
            ]
            if len(cells) >= 7:
                cases.append(
                    {
                        "sr_no": cells[0],
                        "case_no": cells[1],
                        "court_name": cells[2],
                        "filing_date": cells[3],
                        "plaintiff": cells[4],
                        "respondent": cells[5],
                        "khasra": cells[6],
                        "area": cells[7] if len(cells) > 7 else "",
                    }
                )
    return cases


class RcmsCourtService:
    """Thread-safe client for Rajasthan Revenue Court (RCMS) Village + Khasra search."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache = {}  # (dist_key, tehsil_key, village_key, khasra) -> (ts, result)

    def _postback(self, sess, page_html, event_target, extra):
        data = _extract_hidden(page_html)
        data["__EVENTTARGET"] = event_target
        data["__EVENTARGUMENT"] = ""
        data["selected_tab"] = "3"
        data["ctl00$MainContent$rbVillKhasra"] = "rbVillage"
        data.update(extra)
        r = sess.post(RCMS_URL, data=data, timeout=15, verify=False)
        r.raise_for_status()
        return r.text

    def _match_tehsils(self, tehsil_en, gisinfo, options):
        """Return all matching (val, txt) tehsil options, preferring live Bhu Naksha Hindi tehsil."""
        matched = []
        seen = set()

        # 1. Extract live Hindi tehsil from Bhu Naksha gisinfo ("तहसील : 342 कुरावड़")
        tehsil_hi = ""
        m_t = re.search(r"तहसील\s*:\s*\d+\s*([^,]+)", str(gisinfo or ""))
        if m_t:
            tehsil_hi = m_t.group(1).strip()

        hints = []
        if tehsil_hi:
            hints.append(tehsil_hi)

        up = str(tehsil_en or "").strip().upper()
        if up in TEHSIL_HI_HINTS:
            hints.extend(TEHSIL_HI_HINTS[up])
        elif up:
            for k, v in TEHSIL_HI_HINTS.items():
                if k in up or up in k:
                    hints.extend(v)
                    break

        norm_hints = [_norm_hi(h) for h in hints if h]
        # Normalize common ब/व phonetic variation in Kurabad/Kurawad
        expanded_hints = []
        for nh in norm_hints:
            expanded_hints.append(nh)
            if "व" in nh or "ब" in nh:
                expanded_hints.append(nh.replace("व", "ब"))

        for val, txt in options:
            nt = _norm_hi(txt)
            nt_b = nt.replace("व", "ब")
            for nh in expanded_hints:
                if nh and (nh == nt or nh == nt_b or nh in nt or nt in nh or nh in nt_b):
                    if val not in seen:
                        seen.add(val)
                        matched.append((val, txt))
                    break
        return matched

    def _match_village(self, village_hi, options):
        nv = _norm_hi(village_hi)
        if not nv:
            return []
        exact = []
        partial = []
        for val, txt in options:
            nt = _norm_hi(txt)
            if not nt:
                continue
            if nt == nv:
                exact.append((val, txt))
            elif nv in nt or nt in nv:
                partial.append((val, txt))
        return exact if exact else partial[:2]

    def search_khasra(self, district, tehsil, village_hi, khasra, gisinfo=""):
        khasra = str(khasra or "").strip()
        village_hi = str(village_hi or "").strip()
        tehsil = str(tehsil or "").strip()
        district = str(district or "").strip()
        gisinfo = str(gisinfo or "").strip()

        cache_key = (district.upper(), tehsil.upper(), village_hi, khasra)
        now = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and (now - cached[0]) < RCMS_CACHE_TTL:
                return dict(cached[1], cached=True)

        if not village_hi or not khasra:
            return {
                "ok": True,
                "checked": False,
                "cases": [],
                "case_count": 0,
                "village_case_khasras": 0,
                "note": "Waiting for Hindi village name from Bhu Naksha to query RCMS Revenue Courts.",
                "portal_url": RCMS_URL,
            }

        dist_up = district.upper()
        if "UDAIPUR" in dist_up:
            dist_candidates = ["उदयपुर", "सलूम्बर"]
        elif "SALUMB" in dist_up:
            dist_candidates = ["सलूम्बर", "उदयपुर"]
        else:
            dist_candidates = ["जयपुर", "जयपुर (ग्रामीण)"]

        sess = requests.Session()
        sess.headers.update({"User-Agent": "Mozilla/5.0"})
        r0 = sess.get(RCMS_URL, timeout=15, verify=False)
        r0.raise_for_status()
        base_html = r0.text

        matched_district = ""
        matched_tehsil = ""
        matched_village = ""
        total_village_khasras = 0
        all_cases = []
        matched_any_village = False

        for d_val in dist_candidates:
            p_dist = self._postback(
                sess,
                base_html,
                "ctl00$MainContent$ddlVillDistrict",
                {"ctl00$MainContent$ddlVillDistrict": d_val},
            )
            tehsil_opts = _extract_options(p_dist, "ctl00_MainContent_ddlTehsil")
            tehsil_matches = self._match_tehsils(tehsil, gisinfo, tehsil_opts)
            if not tehsil_matches:
                continue

            for t_val, t_txt in tehsil_matches[:3]:
                p_teh = self._postback(
                    sess,
                    p_dist,
                    "ctl00$MainContent$ddlTehsil",
                    {
                        "ctl00$MainContent$ddlVillDistrict": d_val,
                        "ctl00$MainContent$ddlTehsil": t_val,
                    },
                )
                vill_opts = _extract_options(p_teh, "ctl00_MainContent_ddlVillage")
                v_matches = self._match_village(village_hi, vill_opts)
                if not v_matches:
                    continue

                matched_any_village = True
                matched_district = d_val
                matched_tehsil = t_txt

                for v_val, v_txt in v_matches:
                    matched_village = v_txt
                    p_vill = self._postback(
                        sess,
                        p_teh,
                        "ctl00$MainContent$ddlVillage",
                        {
                            "ctl00$MainContent$ddlVillDistrict": d_val,
                            "ctl00$MainContent$ddlTehsil": t_val,
                            "ctl00$MainContent$ddlVillage": v_val,
                        },
                    )
                    khasra_opts = _extract_options(p_vill, "ctl00_MainContent_ddlkhasra")
                    total_village_khasras = max(total_village_khasras, len(khasra_opts))

                    # Match exact khasra or sub-division/parent khasra
                    base_k = khasra.split("/")[0].strip() if "/" in khasra else khasra
                    target_k_vals = []
                    for kv, kt in khasra_opts:
                        k_clean = kv.split("\t")[0].strip()
                        if k_clean == khasra or kt.strip() == khasra or (base_k and k_clean == base_k):
                            target_k_vals.append(kv)

                    for kv in target_k_vals[:2]:
                        data = _extract_hidden(p_vill)
                        data["__EVENTTARGET"] = ""
                        data["__EVENTARGUMENT"] = ""
                        data["selected_tab"] = "3"
                        data["ctl00$MainContent$rbVillKhasra"] = "rbVillage"
                        data["ctl00$MainContent$ddlVillDistrict"] = d_val
                        data["ctl00$MainContent$ddlTehsil"] = t_val
                        data["ctl00$MainContent$ddlVillage"] = v_val
                        data["ctl00$MainContent$ddlkhasra"] = kv
                        data["ctl00$MainContent$btnSearchVillKhasra"] = "खोजें"
                        r_search = sess.post(RCMS_URL, data=data, timeout=15, verify=False)
                        r_search.raise_for_status()
                        all_cases.extend(_parse_case_tables(r_search.text))

                if matched_any_village:
                    break

            if matched_any_village:
                break

        # Deduplicate by (case_no, khasra)
        seen = set()
        deduped = []
        for c in all_cases:
            ck = (c["case_no"], c["khasra"], c["court_name"])
            if ck not in seen:
                seen.add(ck)
                deduped.append(c)

        result = {
            "ok": True,
            "checked": matched_any_village,
            "district_hi": matched_district,
            "tehsil_hi": matched_tehsil,
            "village_hi": matched_village or village_hi,
            "khasra": khasra,
            "cases": deduped,
            "case_count": len(deduped),
            "village_case_khasras": total_village_khasras,
            "portal_url": RCMS_URL,
            "cached": False,
        }
        with self._lock:
            self._cache[cache_key] = (now, result)
        return result
