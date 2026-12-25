"""
documents.py : save the result files sent by the patient (radiology report, photos, MRI or X-ray images).

What we accept:
  - PDF               (a report)
  - JPG, PNG          (a photo of a report, or an image)
  - DICOM (.dcm)      (the medical image format of MRI, scanners, X-rays)

Safety rules:
  - only these file types are accepted, and at most 20 MB per file;
  - each file is saved with a RANDOM name (never the patient's name), in the uploads/ folder;
  - the app NEVER interprets the files: it only shows them to the doctor.

For DICOM files, we make a PNG preview so the doctor can see the image in the browser.
This needs the "pydicom" library (pip install pydicom). Without it, the DICOM file can still be
downloaded and opened in a real DICOM viewer.

IMPORTANT: in real life, these files are health data: they need a certified health data host (HDS).
For the demo, use only fictional files.
"""

import os
import secrets

import db

UPLOAD_FOLDER = os.path.join(db.FOLDER, "uploads")
MAX_SIZE_MB = 20

# file extension -> kind of document
ALLOWED = {".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".dcm": "dicom"}


def kind_of(file_name):
    """"report.PDF" -> "pdf" ; "scan.dcm" -> "dicom" ; "virus.exe" -> None (refused)"""
    extension = os.path.splitext(file_name or "")[1].lower()
    return ALLOWED.get(extension)


def looks_like_its_type(path, kind):
    """Check the first bytes of the file, so a renamed file (e.g. a program called "x.pdf") is refused."""
    with open(path, "rb") as f:
        start = f.read(132)
    if kind == "pdf":
        return start.startswith(b"%PDF")
    if kind == "image":
        return start.startswith(b"\xff\xd8\xff") or start.startswith(b"\x89PNG")     # JPG or PNG
    if kind == "dicom":
        return start[128:132] == b"DICM"                                             # DICOM signature
    return False


def make_dicom_preview(dicom_path, png_path):
    """Make a PNG picture from a DICOM image (middle slice if there are several). Return True if it worked."""
    try:
        import numpy as np
        import pydicom
        from PIL import Image
    except ImportError:
        return False                       # pydicom not installed: no preview, the file can still be downloaded
    try:
        data = pydicom.dcmread(dicom_path)
        pixels = data.pixel_array.astype("float32")
        if pixels.ndim == 3 and pixels.shape[-1] not in (3, 4):
            pixels = pixels[pixels.shape[0] // 2]          # several slices: take the one in the middle
        low, high = np.percentile(pixels, 1), np.percentile(pixels, 99)   # simple contrast, for viewing only
        if high <= low:
            high = low + 1
        pixels = np.clip((pixels - low) / (high - low) * 255, 0, 255).astype("uint8")
        Image.fromarray(pixels).save(png_path)
        return True
    except Exception:
        return False                       # unusual DICOM: no preview, but the file is kept


def save_upload(uploaded_file):
    """Save a file sent by the patient.
    Return (stored_name, kind, preview_name), or None if the file is refused."""
    kind = kind_of(uploaded_file.filename)
    if kind is None:
        return None

    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    extension = os.path.splitext(uploaded_file.filename)[1].lower()
    stored_name = secrets.token_hex(12) + extension          # random name, e.g. 3f9a1c...e2.pdf
    path = os.path.join(UPLOAD_FOLDER, stored_name)
    uploaded_file.save(path)

    # Check the real content of the file and its size
    too_big = os.path.getsize(path) > MAX_SIZE_MB * 1024 * 1024
    if too_big or not looks_like_its_type(path, kind):
        os.remove(path)
        return None

    preview_name = None
    if kind == "dicom":
        preview_name = stored_name.replace(".dcm", "_preview.png")
        if not make_dicom_preview(path, os.path.join(UPLOAD_FOLDER, preview_name)):
            preview_name = None
    return stored_name, kind, preview_name


# =====================================================================
# Check that the document is the RIGHT exam (we never read the values)
# =====================================================================
