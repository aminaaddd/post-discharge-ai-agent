"""
prepare_places.py : make the file of REAL places for the map (labs, imaging centers, hospitals, pharmacies)
from the OFFICIAL FINESS file of the ANS (Agence du Numérique en Santé).

1. Download the FINESS file WITH GPS positions (latitude, longitude), for example the
   "Référentiel Finess (t_finess)" on data.gouv.fr:
       https://www.data.gouv.fr/datasets/referentiel-finess-t-finess
   (FINESS changed to "FINESS+" in July 2026: if a newer file exists on the ANS page of data.gouv.fr, use it.)
2. Run, with the departments you want (smaller file, faster map):
       python prepare_places.py t-finess.csv --dept 75 --dept 92
3. It writes data/places.json. The app uses it instead of the fictional demo places.

The column names of these files change sometimes. This script FINDS them by their name and PRINTS
what it found. If a column is not found, give it yourself, for example:  --lat-col latitude
"""

import argparse
import csv
import json
import os
import re
import sys
from datetime import date

FOLDER = os.path.dirname(os.path.abspath(__file__))

# Possible names of each column (lowercase). The first one found wins.
CANDIDATES = {
    "id":        ["finess", "nofinesset", "finess_et", "num_finess"],
    "name":      ["rs", "raison_sociale", "rslongue", "raison_sociale_longue", "nom", "denomination"],
    "category":  ["categ_lib", "libcategetab", "categorie_libelle", "categ_lib_court", "libelle_categorie",
                  "categorie", "categ_libelle"],
    "lat":       ["latitude", "lat", "y_wgs84", "coord_lat"],
    "lon":       ["longitude", "lon", "lng", "x_wgs84", "coord_lon"],
    "phone":     ["tel", "telephone", "num_tel"],
    "postcode":  ["cp", "code_postal", "codepostal", "com_cp"],
    "city":      ["com_lib", "commune", "libelle_commune", "ville", "ligneacheminement"],
    "street":    ["adresse", "adresse_complete", "voie", "lib_voie", "libvoie"],
    "number":    ["num_voie", "numvoie", "numero_voie"],
    "dept":      ["dep_code", "departement", "dep", "code_departement"],
}

# FINESS category label -> kind of place on our map
KIND_RULES = [
    ("lab",      r"laboratoire"),
    ("imaging",  r"radiolog|imagerie|scanograph|r[ée]sonance magn"),
    ("pharmacy", r"pharmacie d'officine|^pharmacie"),
    ("hospital", r"centre hospitalier|^chu|h[ôo]pital|clinique|centre de lutte contre le cancer"),
]


def find_column(header, wanted, forced=None):
    lower = {h.lower().strip(): h for h in header}
    if forced:
        return lower.get(forced.lower())
    for name in CANDIDATES[wanted]:
        if name in lower:
            return lower[name]
    return None


def open_csv(path):
    """Open the CSV with the right encoding and separator."""
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            with open(path, encoding=encoding) as f:
                sample = f.read(20000)
            break
        except UnicodeDecodeError:
            continue
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    f = open(path, encoding=encoding, newline="")
    return f, csv.DictReader(f, delimiter=delimiter)


def to_float(text):
    try:
        return float(str(text).replace(",", "."))
    except (TypeError, ValueError):
        return None


def main():
    parser = argparse.ArgumentParser(description="Prepare data/places.json from the official FINESS file.")
    parser.add_argument("csv_file")
    parser.add_argument("--dept", action="append", default=[], help="keep only this department (e.g. 75), can repeat")
    for wanted in ("lat", "lon", "name", "category"):
        parser.add_argument(f"--{wanted}-col", default=None)
    args = parser.parse_args()

    f, reader = open_csv(args.csv_file)
    header = reader.fieldnames or []
    columns = {w: find_column(header, w, getattr(args, f"{w}_col", None) if w in ("lat", "lon", "name", "category") else None)
               for w in CANDIDATES}
    print("Columns found:")
    for wanted, column in columns.items():
        print(f"   {wanted:9} -> {column}")
    missing = [w for w in ("name", "category", "lat", "lon") if not columns[w]]
    if missing:
        print("\nMissing columns:", missing)
        print("The columns of your file are:", header)
        print("Give them yourself, for example: --lat-col latitude --lon-col longitude")
        sys.exit(1)

    places, counts = [], {}
    for row in reader:
        category = row.get(columns["category"], "") or ""
        kind = next((k for k, pattern in KIND_RULES if re.search(pattern, category, re.I)), None)
        if kind is None:
            continue
        postcode = (row.get(columns["postcode"]) or "") if columns["postcode"] else ""
        dept = (row.get(columns["dept"]) or "") if columns["dept"] else postcode[:2]
        if args.dept and not any(str(dept).startswith(d) or postcode.startswith(d) for d in args.dept):
            continue
        lat, lon = to_float(row.get(columns["lat"])), to_float(row.get(columns["lon"]))
        if lat is None or lon is None or not (-90 <= lat <= 90):
            continue                                   # no GPS position (or not in degrees): not on the map
        address = " ".join(x for x in [row.get(columns["number"]) if columns["number"] else "",
                                        row.get(columns["street"]) if columns["street"] else "",
                                        postcode, row.get(columns["city"]) if columns["city"] else ""] if x).strip()
        places.append({"id": row.get(columns["id"]) if columns["id"] else None, "kind": kind,
                       "name": row.get(columns["name"], "").strip(), "category": category.strip(),
                       "address": address, "phone": (row.get(columns["phone"]) or "").strip() if columns["phone"] else "",
                       "lat": round(lat, 6), "lon": round(lon, 6)})
        counts[kind] = counts.get(kind, 0) + 1
    f.close()

    os.makedirs(os.path.join(FOLDER, "data"), exist_ok=True)
    out = os.path.join(FOLDER, "data", "places.json")
    with open(out, "w", encoding="utf-8") as g:
        json.dump({"_about": "Places from the official FINESS file (ANS). Made by prepare_places.py.",
                   "source": "FINESS (Agence du Numérique en Santé), via data.gouv.fr",
                   "url": "https://www.data.gouv.fr/datasets/referentiel-finess-t-finess",
                   "date": date.today().isoformat(), "file": os.path.basename(args.csv_file),
                   "places": places}, g, ensure_ascii=False)
    print(f"\n{len(places)} places saved in {out}: {counts}")


if __name__ == "__main__":
    main()
