"""
scan.py : read a PHOTO of a discharge report (taken with the phone or the computer camera).

What happens (the browser already found the sheet of paper and straightened it):
  1. read_photo()   : Tesseract (OCR) reads the text of the photo, WORD BY WORD, with the position
                      of each word. We group the words into lines.
  2. find_zones()   : we find the parts of the report, with the same rules as extraction.py:
                         - "medicines"  : the discharge treatment (blue frame)
                         - "follow_up"  : what to do after the hospital (yellow frame)
                         - "patient"    : the name and the dates of the stay (grey frame)
                      Each zone gets a frame (x, y, width, height) that the page draws on the photo.
  3. The text goes to extraction.analyze(): the SAME pipeline as for the PARHAF files
     (rules + local AI + proof sentence + the code computes the dates).
  4. lines_of_sentence(): for each task, we find the line of the photo it comes from,
     so the patient can tap a task and SEE where it is written on the paper.

Needs: pip install pytesseract pillow opencv-python
       + the Tesseract program with the French language (Windows: https://github.com/UB-Mannheim/tesseract/wiki,
         tick "French" during the installation).

Safety: a photo of a REAL report is real health data. For the demo, scan the FICTIONAL report
(samples/compte_rendu_FICTIF.png, printed or on a screen). Photos are saved in scans/ (never on GitHub).
"""

import os
import re
import secrets

import extraction
from llm_extractor import words_of

FOLDER = os.path.dirname(os.path.abspath(__file__))
SCAN_FOLDER = os.path.join(FOLDER, "scans")

# Words that show a line is about something to DO after the hospital (even outside the "Devenir" part)
FOLLOW_UP_WORDS = re.compile(
    r"\b(rendez-vous|rdv|consultation|contr[ôo]le|bilan|surveillance|[ée]chographie|scanner|irm|radio|"
    r"prise de sang|kin[ée]|r[ée][ée]ducation|pes[ée]e|poids|tension|revoir|revu)\b", re.I)
PATIENT_WORDS = re.compile(r"\b(madame|monsieur|mme|m\.|n[ée]e? le|hospitalis[ée]e?|du \d|entr[ée]e|sortie|"
                           r"m[ée]decin traitant)\b", re.I)
# A time written in a sentence: "dans 1 mois", "à J10", "le 23/06/2025", "tous les matins"
TIME_WORDS = re.compile(r"\b(dans|d'ici|sous)\s+\S+\s+(jours?|semaines?|mois|ans?)\b|\bJ\s?\+?\d+|"
                        r"\d{1,2}/\d{1,2}|tous les|chaque", re.I)
MEDICINE_SECTIONS = ("discharge_meds",)


def new_scan_id():
    return secrets.token_hex(8)


# =====================================================================
# 1. OCR: the words and their positions
# =====================================================================
def prepare_image(path):
    """Make the photo easier to read: grey, bigger if small, light contrast.
    (OpenCV is optional: without it we read the photo as it is.)"""
    from PIL import Image
    image = Image.open(path).convert("RGB")
    try:
        import cv2
        import numpy as np
        gray = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2GRAY)
        if gray.shape[1] < 1400:                                  # small photo: make it bigger
            scale = 1400 / gray.shape[1]
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)   # better contrast
        return Image.fromarray(gray), image.size
    except ImportError:
        return image.convert("L"), image.size


def read_photo(path):
    """Return (lines, width, height). Each line = {"text", "x", "y", "w", "h"} in the ORIGINAL photo size."""
    import pytesseract
    ready, (width, height) = prepare_image(path)
    scale_x, scale_y = width / ready.size[0], height / ready.size[1]
    data = pytesseract.image_to_data(ready, lang="fra", config="--psm 4", output_type=pytesseract.Output.DICT)

    lines = {}
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        if not word or float(data["conf"][i]) < 30:              # empty or not sure at all: skip
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        line = lines.setdefault(key, {"words": [], "x1": x, "y1": y, "x2": x + w, "y2": y + h})
        line["words"].append(word)
        line["x1"], line["y1"] = min(line["x1"], x), min(line["y1"], y)
        line["x2"], line["y2"] = max(line["x2"], x + w), max(line["y2"], y + h)

    result = []
    for line in sorted(lines.values(), key=lambda l: (l["y1"], l["x1"])):
        result.append({"text": " ".join(line["words"]),
                       "x": round(line["x1"] * scale_x), "y": round(line["y1"] * scale_y),
                       "w": round((line["x2"] - line["x1"]) * scale_x), "h": round((line["y2"] - line["y1"]) * scale_y)})
    return result, width, height


def read_pdf(pdf_path, image_path, max_pages=4):
    """A PDF from Mon espace santé (the hospital made it on a computer): the text is INSIDE the file,
    so we read it directly (no OCR, no reading mistakes). We also draw the pages as one image,
    to show the frames and the proofs on it, like for a photo.
    Return (lines, width, height) with the same shape as read_photo()."""
    import pdfplumber
    import pypdfium2
    from PIL import Image

    scale = 2.0                                     # 72 dpi in the PDF -> 144 dpi in the image
    pictures, lines, top = [], [], 0
    pdf_draw = pypdfium2.PdfDocument(pdf_path)
    with pdfplumber.open(pdf_path) as pdf:
        for number, page in enumerate(pdf.pages[:max_pages]):
            picture = pdf_draw[number].render(scale=scale).to_pil().convert("RGB")
            for line in page.extract_text_lines(return_chars=False):
                text = " ".join(line["text"].split())
                if text:
                    lines.append({"text": text, "x": round(line["x0"] * scale), "y": round(line["top"] * scale) + top,
                                  "w": round((line["x1"] - line["x0"]) * scale),
                                  "h": round((line["bottom"] - line["top"]) * scale)})
            pictures.append(picture)
            top += picture.size[1] + 16             # a small gap between 2 pages
    pdf_draw.close()
    if not pictures:
        return [], 0, 0
    width, height = max(p.size[0] for p in pictures), top - 16
    sheet = Image.new("RGB", (width, height), "#dfe5ee")
    y = 0
    for picture in pictures:
        sheet.paste(picture, (0, y))
        y += picture.size[1] + 16
    sheet.save(image_path)
    if len(lines) < 3:                              # a PDF made from a photo (no text inside): OCR it
        return read_photo(image_path)
    return lines, width, height


# =====================================================================
# 2. The parts of the report, and their frames
# =====================================================================
def line_kind(text, section, index):
    """What kind of line is it? "medicines", "follow_up", "patient" or None."""
    if section in MEDICINE_SECTIONS or (section != "header" and extraction.read_medications(text)):
        return "medicines"
    # In "Devenir" (and in the conclusion), a line is a thing to do if it has an action word or a time.
    # (So the signature or the secretary's phone at the end are not framed as "to do".)
    if section in ("follow_up", "conclusion", "evolution") and (FOLLOW_UP_WORDS.search(text) or
                                                                (section == "follow_up" and TIME_WORDS.search(text))):
        return "follow_up"
    if section == "header" and index < 12 and PATIENT_WORDS.search(text):
        return "patient"
    return None


def find_zones(lines):
    """Give a kind to each line, then join the lines next to each other with the same kind into a zone.
    Return the zones: [{"kind", "x", "y", "w", "h", "lines": [indexes]}]"""
    section = "header"
    for index, line in enumerate(lines):
        title = extraction.find_section_title(extraction.clean_line(line["text"]))
        if title:
            section = title
            line["kind"] = "title"
            line["section"] = section
            continue
        line["section"] = section
        line["kind"] = line_kind(line["text"], section, index)

    zones = []
    for index, line in enumerate(lines):
        kind = line["kind"]
        if kind in (None, "title"):
            continue
        last = zones[-1] if zones else None
        # same kind, and the line just below (no big empty space): same zone
        if last and last["kind"] == kind and line["y"] - (last["y"] + last["h"]) < 2.5 * line["h"]:
            x2 = max(last["x"] + last["w"], line["x"] + line["w"])
            y2 = max(last["y"] + last["h"], line["y"] + line["h"])
            last["x"], last["y"] = min(last["x"], line["x"]), min(last["y"], line["y"])
            last["w"], last["h"] = x2 - last["x"], y2 - last["y"]
            last["lines"].append(index)
        else:
            zones.append({"kind": kind, "x": line["x"], "y": line["y"], "w": line["w"], "h": line["h"], "lines": [index]})

    # a little margin around each frame, so it does not touch the letters
    for zone in zones:
        margin = 10
        zone["x"], zone["y"] = max(0, zone["x"] - margin), max(0, zone["y"] - margin)
        zone["w"], zone["h"] = zone["w"] + 2 * margin, zone["h"] + 2 * margin
    return zones


# =====================================================================
# 3. Where is the sentence of a task, on the photo?
# =====================================================================
def lines_of_sentence(sentence, lines):
    """The indexes of the photo lines where the sentence is written (1 to 3 lines next to each other),
    or [] if not found. A sentence is often cut on 2 lines on paper."""
    wanted = words_of(sentence or "")
    if not wanted:
        return []
    best, best_value, best_score = [], -1.0, 0.0
    for start in range(len(lines)):
        for size in (1, 2, 3):
            window = list(range(start, min(start + size, len(lines))))
            found = set()
            for i in window:
                found |= words_of(lines[i]["text"])
            score = len(wanted & found) / len(wanted)
            value = score - 0.1 * (len(window) - 1)       # a longer window must be clearly better
            if value > best_value:
                best, best_value, best_score = window, value, score
    return best if best_score >= 0.6 else []


def text_of(lines):
    """The text of the photo, one line per line (what extraction.analyze() reads)."""
    return "\n".join(line["text"] for line in lines)
