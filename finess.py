"""
finess.py : the REAL places of the map (labs, pharmacies, hospitals) for all of France,
from the OFFICIAL FINESS file published by the Ministry of Health on data.gouv.fr.

The steps (all automatic, started by the button on the map page, or by:  python finess.py):
  1. FIND the newest file: we ask the OFFICIAL MCP server of data.gouv.fr (mcp_datagouv.py)
     "where is the FINESS file with GPS positions?". If the MCP server does not answer,
     we ask the normal data.gouv.fr API (same information).
  2. DOWNLOAD it (about 50 MB, one time).
  3. READ it. This official file is special:
       - no header line, separator ";"
       - 2 kinds of lines: "structureet" (name, address, phone, category)
                           "geolocalisation" (the position, in LAMBERT 93 meters, not in degrees)
     So we join the 2 kinds of lines by the FINESS number, and we change Lambert 93 into
     latitude / longitude with the official formula of the IGN (lambert93_to_gps).
  4. KEEP only what the map needs (labs, pharmacies, hospitals, imaging) -> data/places.json

Nothing about the patient is sent: we download the whole public file once.
"""

import csv
import json
import math
import os
import re
import sys
import urllib.request
from datetime import date

import official_sources as official

DATA_FOLDER = official.DATA_FOLDER
RAW_FILE = os.path.join(DATA_FOLDER, "finess_geo.csv")
PLACES_FILE = os.path.join(DATA_FOLDER, "places.json")
DATASET_ID = "53699569a3a729239d2046eb"      # "FINESS Extraction du Fichier des établissements" (data.gouv.fr)
DATASET_PAGE = "https://www.data.gouv.fr/datasets/" + DATASET_ID
API_URL = "https://www.data.gouv.fr/api/1/datasets/" + DATASET_ID + "/"
ALLOWED_DOWNLOAD = ("https://static.data.gouv.fr/", "https://www.data.gouv.fr/")

# FINESS category -> kind of place on our map (we read the category NAME, e.g. "Pharmacie d'Officine")
KIND_RULES = [
    ("lab",      r"laboratoire"),
    ("imaging",  r"radiolog|imagerie|scanograph|r[ée]sonance magn"),
    ("pharmacy", r"pharmacie d'officine"),
    ("hospital", r"centre hospitalier|^c\.?h\.?u|h[ôo]pital|clinique|centre de lutte contre le cancer|soins pluridisciplinaire"),
]

# The progress, read by the map page while it works
STATUS = {"state": "idle", "step": "", "percent": 0, "error": None}


# =====================================================================
# Lambert 93 (meters) -> GPS (degrees). Official formula of the IGN (note ALG0004).
# =====================================================================
N = 0.7256077650532670
C = 11754255.426096
XS, YS = 700000.0, 12655612.049876
E = 0.0818191910428158          # eccentricity of the GRS 1980 ellipsoid
LON0 = math.radians(3)          # central meridian of Lambert 93


def lambert93_to_gps(x, y):
    r = math.hypot(x - XS, y - YS)
    gamma = math.atan((x - XS) / (YS - y))
    lon = LON0 + gamma / N
    iso = -1 / N * math.log(abs(r / C))           # "isometric latitude"
    lat = 2 * math.atan(math.exp(iso)) - math.pi / 2
    for _ in range(12):                           # a few loops are enough to be very precise
        s = E * math.sin(lat)
        lat = 2 * math.atan(((1 + s) / (1 - s)) ** (E / 2) * math.exp(iso)) - math.pi / 2
    return math.degrees(lat), math.degrees(lon)


# =====================================================================
# 1. Find the newest file (MCP first, then the normal API)
# =====================================================================
def find_file_url():
    """Return (url, how) of the newest "établissements géolocalisés" CSV."""
    try:
        import mcp_datagouv
        url = mcp_datagouv.find_finess_geo_url(DATASET_ID)
        if url:
            return url, "MCP data.gouv.fr"
    except Exception as error:                    # no mcp package, server down...
        print("[finess] MCP:", error)
    with urllib.request.urlopen(API_URL, timeout=30) as answer:
        dataset = json.load(answer)
    for resource in dataset.get("resources", []):
        title = (resource.get("title") or "").lower()
        if "géolocalis" in title and (resource.get("format") or "").lower() == "csv":
            return resource["url"], "API data.gouv.fr"
    raise official.SourceError("FINESS: file with positions not found on data.gouv.fr")


# =====================================================================
# 2. Download
# =====================================================================
def download(url):
    if not url.startswith(ALLOWED_DOWNLOAD):
        raise official.SourceError("FINESS: unexpected address " + url)
    os.makedirs(DATA_FOLDER, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as answer, open(RAW_FILE + ".part", "wb") as f:
        total = int(answer.headers.get("Content-Length") or 0)
        done = 0
        while True:
            block = answer.read(1 << 16)
            if not block:
                break
            f.write(block)
            done += len(block)
            if total:
                STATUS["percent"] = round(80 * done / total)
    os.replace(RAW_FILE + ".part", RAW_FILE)


# =====================================================================
# 3. Read the official file
# =====================================================================
def open_text(path):
    for encoding in ("utf-8", "latin-1"):
        try:
            with open(path, encoding=encoding) as f:
                f.read(200000)
            return open(path, encoding=encoding, newline="")
        except UnicodeDecodeError:
            continue
    return open(path, encoding="latin-1", newline="")


def read_file(path):
    """The places of the official file: [{"id", "kind", "name", "category", "address", "phone", "lat", "lon"}]
    We do NOT trust fixed column numbers: we look for each value in the line (so a small change of format
    in the official file does not break the app). At the end we print what we found, to check."""
    structures, positions, seen = {}, {}, {}
    with open_text(path) as f:
        sample = f.read(4096)
        f.seek(0)
        separator = ";" if sample.count(";") >= sample.count(",") else ","
        for row in csv.reader(f, delimiter=separator):
            if len(row) < 3:
                continue
            kind_of_line = row[0].strip().lower()
            seen[kind_of_line[:20]] = seen.get(kind_of_line[:20], 0) + 1
            number = row[1].strip()
            if kind_of_line.startswith("structure"):
                kind, category = None, ""
                for field in row[2:]:                      # the category name, wherever it is
                    kind = next((k for k, pattern in KIND_RULES if re.search(pattern, field, re.I)), None)
                    if kind:
                        category = field
                        break
                if kind:
                    town = next((x for x in row if re.match(r"^\d{5} \S", x.strip())), "")      # "75015 PARIS"
                    phone = next((x for x in row if re.fullmatch(r"0\d{9}", x.strip())), "")
                    street = " ".join(x for x in row[7:10] if x.strip()) if len(row) > 9 else ""
                    name = (row[4] if len(row) > 4 and row[4].strip() else row[3] if len(row) > 3 else "").strip()
                    structures[number] = {"id": number, "kind": kind, "name": name, "category": category.strip(),
                                          "address": (street + " " + town.strip()).strip(), "phone": phone.strip()}
            elif kind_of_line.startswith("geoloc"):
                # 2 numbers that look like Lambert 93 meters (x: 100 000 - 1 300 000, y: 6 000 000 - 7 200 000)
                numbers = []
                for field in row[2:]:
                    try:
                        numbers.append(float(field.replace(",", ".")))
                    except ValueError:
                        continue
                x = next((v for v in numbers if 100000 <= v <= 1300000), None)
                y = next((v for v in numbers if 6000000 <= v <= 7200000), None)
                if x is not None and y is not None:
                    positions[number] = lambert93_to_gps(x, y)
    places = []
    for number, place in structures.items():
        if number in positions:
            lat, lon = positions[number]
            places.append({**place, "lat": round(lat, 6), "lon": round(lon, 6)})
    print(f"[finess] lines by kind: {dict(list(seen.items())[:6])}")
    print(f"[finess] {len(structures)} places of the right kind, {len(positions)} positions, {len(places)} with both")
    return places

def build(url=None):
    """The whole job. Used by the map page (in the background) and by: python finess.py"""
    STATUS.update(state="working", step="find", percent=0, error=None)
    try:
        how = "fichier local"
        if not os.path.exists(RAW_FILE):
            url, how = find_file_url()
            STATUS["step"] = "download"
            download(url)
        STATUS.update(step="read", percent=85)
        places = read_file(RAW_FILE)
        if not places:
            raise official.SourceError("FINESS: no place read (the format of the file changed?)")
        counts = {}
        for p in places:
            counts[p["kind"]] = counts.get(p["kind"], 0) + 1
        with open(PLACES_FILE, "w", encoding="utf-8") as f:
            json.dump({"_about": "Places from the official FINESS file. Made by finess.py.",
                       "source": "FINESS (Ministère de la Santé), data.gouv.fr", "found_by": how,
                       "url": DATASET_PAGE, "date": date.today().isoformat(), "counts": counts,
                       "places": places}, f, ensure_ascii=False)
        STATUS.update(state="done", step="", percent=100)
        print(f"[finess] {len(places)} places saved: {counts}")
    except Exception as error:
        STATUS.update(state="error", error=str(error))
        print("[finess] error:", error)


if __name__ == "__main__":
    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):     # python finess.py my_downloaded_file.csv
        os.makedirs(DATA_FOLDER, exist_ok=True)
        if os.path.abspath(sys.argv[1]) != RAW_FILE:
            import shutil
            shutil.copy(sys.argv[1], RAW_FILE)
    build()
