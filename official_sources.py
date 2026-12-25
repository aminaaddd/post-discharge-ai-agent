"""
official_sources.py : ONE place to get information from OFFICIAL French sources.

The rule of the project: we never invent a phone number, an address or a medicine name.
Everything comes from an official source, and every answer says WHERE it comes from and WHEN.

Used by:
  - app.py         (the map, the "urgent help" sheet, the family doctor's details)
  - mcp_server.py  (the same functions, given to an AI assistant as "tools", with MCP)

The sources:
  1. API Adresse (IGN Géoplateforme)  -> an address or a postal code becomes a position on the map
     https://data.geopf.fr/geocodage/search          (free, no key)
  2. Annuaire Santé, API FHIR (ANS)    -> health professionals (RPPS) and their workplaces
     https://gateway.api.esante.gouv.fr/fhir/v2      (free key: https://portal.api.esante.gouv.fr)
     The key goes in the header "ESANTE-API-KEY". Put it in an environment variable, NEVER in the code:
         export ESANTE_API_KEY="your-key"
  3. FINESS (ANS, published on data.gouv.fr)        -> labs, pharmacies, hospitals with their GPS position
     You download it once and prepare it with:  python prepare_places.py <the FINESS csv file>
  4. National numbers (15, 112, 114, 116 117, 3237)  -> contacts.json, checked on service-public.gouv.fr
  5. Base de données publique des médicaments (BDPM) -> the official page of a medicine
     https://base-donnees-publique.medicaments.gouv.fr   (file CIS_bdpm.txt, optional)

Safety:
  - We only call the web addresses of the list ALLOWED_HOSTS (official sites).
  - We send no patient data to these sites: only a postal code / city, or a doctor's name.
  - No answer is a medical advice. We give contact details and official links, that's all.
"""

import json
import math
import os
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

FOLDER = os.path.dirname(os.path.abspath(__file__))
DATA_FOLDER = os.path.join(FOLDER, "data")

# The only web sites we are allowed to call (official French sources)
ALLOWED_HOSTS = {
    "data.geopf.fr",                       # IGN Géoplateforme (API Adresse)
    "api-adresse.data.gouv.fr",            # the old address of the same API
    "gateway.api.esante.gouv.fr",          # Annuaire Santé (ANS)
}

ANNUAIRE_URL = os.environ.get("ANNUAIRE_FHIR_URL", "https://gateway.api.esante.gouv.fr/fhir/v2")
BDPM_PAGE = "https://base-donnees-publique.medicaments.gouv.fr/extrait.php?specid="
BDPM_SEARCH = "https://base-donnees-publique.medicaments.gouv.fr/index.php"
SANTE_FR_SEARCH = "https://www.sante.fr/annuaire"


class SourceError(Exception):
    """The official source could not answer (no internet, no key, site down...)."""


# =====================================================================
# Small helpers
# =====================================================================
def answer(data, source, url):
    """Every answer has the same shape: the data + where it comes from + the day we got it."""
    return {"data": data, "source": source, "url": url, "retrieved_on": date.today().isoformat()}


def fetch_json(url, headers=None, timeout=10):
    """GET a JSON answer, ONLY from an allowed official site."""
    host = urllib.parse.urlparse(url).hostname
    if host not in ALLOWED_HOSTS:
        raise SourceError("Not an allowed official site: " + str(host))
    request = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise SourceError(f"{host} answered {error.code}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise SourceError(f"Can't reach {host} (internet?)") from error


def distance_km(lat1, lon1, lat2, lon2):
    """Distance between 2 points on Earth, in km (the "haversine" formula)."""
    r = 6371
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# =====================================================================
# 1. Address -> position (API Adresse, IGN)
# =====================================================================
def geocode(text):
    """ "75015" or "10 rue de la Paix Paris" -> {"lat", "lon", "label"}.
    We send only what the patient typed (a postal code or a city), never a name."""
    query = urllib.parse.urlencode({"q": text, "limit": 1})
    for base in ("https://data.geopf.fr/geocodage/search?", "https://api-adresse.data.gouv.fr/search/?"):
        try:
            result = fetch_json(base + query)
        except SourceError:
            continue
        features = result.get("features") or []
        if features:
            lon, lat = features[0]["geometry"]["coordinates"]       # GeoJSON: longitude first!
            props = features[0].get("properties", {})
            return answer({"lat": lat, "lon": lon, "label": props.get("label", text), "postcode": props.get("postcode")},
                          "API Adresse (IGN Géoplateforme)", "https://adresse.data.gouv.fr")
        return answer(None, "API Adresse (IGN Géoplateforme)", "https://adresse.data.gouv.fr")
    raise SourceError("API Adresse can't be reached")


def postcode_of(lat, lon):
    """A position -> its postal code (API Adresse "reverse"). Used to ask data.gouv.fr only for this area."""
    query = urllib.parse.urlencode({"lat": lat, "lon": lon, "limit": 1})
    for base in ("https://data.geopf.fr/geocodage/reverse?", "https://api-adresse.data.gouv.fr/reverse/?"):
        try:
            features = fetch_json(base + query).get("features") or []
        except SourceError:
            continue
        return features[0].get("properties", {}).get("postcode") if features else None
    raise SourceError("API Adresse can't be reached")


# =====================================================================
# 2. Health professionals (Annuaire Santé, FHIR API of the ANS)
# =====================================================================
def _annuaire(path, params):
    key = os.environ.get("ESANTE_API_KEY")
    if not key:
        raise SourceError("No ESANTE_API_KEY: create a free key on https://portal.api.esante.gouv.fr")
    return fetch_json(ANNUAIRE_URL + path + "?" + urllib.parse.urlencode(params),
                      headers={"ESANTE-API-KEY": key})


def _resources(bundle, kind):
    return [e["resource"] for e in bundle.get("entry", []) if e.get("resource", {}).get("resourceType") == kind]


def _telecoms(resource):
    """Phone numbers and secure health e-mails (MSSanté) written in a FHIR resource."""
    phones, emails = [], []
    for t in resource.get("telecom", []) or []:
        if t.get("system") == "phone" and t.get("value"):
            phones.append(t["value"])
        elif t.get("system") == "email" and t.get("value"):
            emails.append(t["value"])
    return phones, emails


def _address(resource):
    for a in resource.get("address", []) or []:
        lines = " ".join(a.get("line", []) or [])
        return " ".join(x for x in [lines, a.get("postalCode", ""), a.get("city", "")] if x).strip()
    return ""


def find_professional(family_name, given_name=None):
    """Find a doctor in the official directory, by name. Return a list of
    {"name", "rpps", "mssante", "workplaces": [{"name", "address", "phones"}]}.
    Only PUBLIC data (open access). A doctor's personal phone is not public."""
    # "Modèle" -> "Modele": the directory writes names in capitals, often without accents
    plain = unicodedata.normalize("NFKD", family_name).encode("ascii", "ignore").decode()
    params = {"name": plain, "_revinclude": "PractitionerRole:practitioner", "_count": 10}
    bundle = _annuaire("/Practitioner", params)
    roles = _resources(bundle, "PractitionerRole")
    people = []
    for p in _resources(bundle, "Practitioner"):
        names = p.get("name") or [{}]
        given = " ".join(names[0].get("given", []) or [])
        if given_name and given_name.lower() not in given.lower():
            continue
        rpps = next((i.get("value") for i in p.get("identifier", []) if i.get("value")), None)
        _, emails = _telecoms(p)
        workplaces = []
        for role in roles:
            if role.get("practitioner", {}).get("reference", "").endswith(p.get("id", "?")):
                phones, _ = _telecoms(role)
                org = role.get("organization", {}).get("reference", "")
                workplaces.append({"organization": org, "phones": phones})
        people.append({"name": (" ".join(names[0].get("prefix", []) or []) + " " + given + " " +
                                names[0].get("family", "")).strip(),
                       "rpps": rpps, "mssante": emails, "workplaces": workplaces})
    return answer(people, "Annuaire Santé (ANS) - données en libre accès", "https://annuaire.esante.gouv.fr")


def find_organizations(postal_code=None, city=None, name=None):
    """Health structures (hospitals, labs...) of the official directory, by postal code / city / name."""
    params = {"_count": 20}
    if postal_code:
        params["address-postalcode"] = postal_code
    if city:
        params["address-city"] = city.upper()
    if name:
        params["name"] = name
    bundle = _annuaire("/Organization", params)
    result = []
    for o in _resources(bundle, "Organization"):
        phones, emails = _telecoms(o)
        result.append({"name": o.get("name", ""), "address": _address(o), "phones": phones, "mssante": emails})
    return answer(result, "Annuaire Santé (ANS) - données en libre accès", "https://annuaire.esante.gouv.fr")


# =====================================================================
# 3. Places near the patient (FINESS, prepared by prepare_places.py)
# =====================================================================
# What kind of place for what kind of task. The words are read in the task's name and sentence.
PLACE_KINDS = {
    "lab":      ["prise de sang", "bilan", "biolog", "créatinine", "creatinine", "kaliémie", "ionogramme",
                 "inr", "nfs", "hémoglobine", "tsh", "fonction rénale", "fonction renale", "hépatique",
                 "lipidique", "glycémie", "blood test", "kidney", "liver"],
    "imaging":  ["échographie", "echographie", "écho", "radio", "scanner", "irm", "imagerie", "tdm",
                 "doppler", "ultrasound", "x-ray", "mri", "scan"],
    "pharmacy": ["traitement", "ordonnance", "médicament", "medicament", "medicine"],
}


def place_kind_for_task(task):
    """"Surveillance de la fonction rénale" -> "lab" ; "Échographie cardiaque" -> "imaging" ; otherwise None.
    A visit to a doctor gets no map (we show the official directory instead)."""
    text = " ".join(str(task.get(k) or "") for k in ("description", "description_en", "source_sentence")).lower()
    for kind in ("imaging", "lab"):              # imaging first: "écho" is more precise than "bilan"
        if any(word in text for word in PLACE_KINDS[kind]):
            return kind
    return None


_PLACES_CACHE = {}


def load_places(demo=False):
    """The REAL places (data/places.json, made by finess.py from the official FINESS file),
    or, only if demo=True, the FICTIONAL demo places (data/places_demo.json, clearly marked).
    Return None if the real places are not downloaded yet."""
    file_name = "places_demo.json" if demo else "places.json"
    path = os.path.join(DATA_FOLDER, file_name)
    if not os.path.exists(path):
        return None
    changed = os.path.getmtime(path)
    if _PLACES_CACHE.get(path, (None,))[0] != changed:          # read the big file only once
        with open(path, encoding="utf-8") as f:
            _PLACES_CACHE[path] = (changed, json.load(f))
    content = dict(_PLACES_CACHE[path][1])
    content["is_demo"] = demo
    return content


# A scan can also be done in a hospital: the "imaging" map shows imaging centers AND hospitals.
KIND_GROUPS = {"lab": ["lab"], "imaging": ["imaging", "hospital"], "pharmacy": ["pharmacy"], "hospital": ["hospital"]}


def places_near(lat, lon, kind, limit=8, demo=False):
    """The closest places of this kind ("lab", "imaging", "pharmacy", "hospital"), sorted by distance.
    We show the CLOSEST places, never "the best": the app does not judge quality.
    Return None if the official places are not downloaded yet (the map then offers to download them)."""
    content = load_places(demo)
    if content is None:
        return None
    kinds = KIND_GROUPS.get(kind, [kind])
    found = []
    for place in content["places"]:
        if place.get("kind") not in kinds or place.get("lat") is None:
            continue
        found.append((distance_km(lat, lon, place["lat"], place["lon"]), place))
    found.sort(key=lambda x: x[0])
    nearest = [{**place, "distance_km": round(d, 1)} for d, place in found[:limit]]
    result = answer(nearest, content.get("source", ""), content.get("url", ""))
    result["is_demo"] = demo
    result["data_date"] = content.get("date", "")
    return result


# =====================================================================
# 4. National numbers (contacts.json, checked on official sites)
# =====================================================================
def national_numbers(lang="fr"):
    with open(os.path.join(FOLDER, "contacts.json"), encoding="utf-8") as f:
        contacts = json.load(f)
    numbers = [{"number": c["number"], "urgent": c["urgent"], **c[lang]} for c in contacts["national"]]
    result = answer(numbers, "service-public.gouv.fr, sante.fr, 3237.fr", contacts["_sources"][0])
    result["all_sources"] = contacts["_sources"]
    return result


# =====================================================================
# 5. Medicines: the official page (BDPM)
# =====================================================================
def medicine_page(name):
    """The official BDPM page of a medicine. If the file CIS_bdpm.txt is in data/ (downloaded from
    https://base-donnees-publique.medicaments.gouv.fr/telechargement), we find the exact page.
    Otherwise we give the official search page. We NEVER give advice about the medicine."""
    path = os.path.join(DATA_FOLDER, "CIS_bdpm.txt")
    first = name.split()[0].lower() if name.split() else ""
    matches = []
    if first and os.path.exists(path):
        with open(path, encoding="latin-1") as f:            # the official file is in latin-1
            for line in f:
                columns = line.rstrip("\n").split("\t")
                if len(columns) > 2 and columns[1].lower().startswith(first):
                    matches.append({"cis": columns[0], "name": columns[1], "form": columns[2],
                                    "url": BDPM_PAGE + columns[0]})
                    if len(matches) >= 5:
                        break
    return answer({"matches": matches, "search_page": BDPM_SEARCH},
                  "Base de données publique des médicaments (ANSM, HAS, Assurance Maladie)", BDPM_SEARCH)


# Quick test:  python official_sources.py
if __name__ == "__main__":
    print(json.dumps(national_numbers()["data"][:2], ensure_ascii=False, indent=2))
    print(json.dumps(places_near(48.8566, 2.3522, "lab", limit=2), ensure_ascii=False, indent=2))
    try:
        print(geocode("75015"))
    except SourceError as e:
        print("API Adresse:", e)
