"""
make_demo_pdf.py : makes samples/compte_rendu_FICTIF.pdf, the FICTIONAL report as a PDF,
like the PDF a patient downloads from Mon espace santé (the text is inside the file).
Made from samples/compte_rendu_FICTIF.txt. No real patient.

Run:  python make_demo_pdf.py        (needs: pip install reportlab)
"""

import os

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

FOLDER = os.path.dirname(os.path.abspath(__file__))
TEXT_FILE = os.path.join(FOLDER, "samples", "compte_rendu_FICTIF.txt")
PDF_FILE = os.path.join(FOLDER, "samples", "compte_rendu_FICTIF.pdf")

TITLES = ("CENTRE HOSPITALIER", "COMPTE RENDU", "Évolution :", "Traitement de sortie :", "Devenir :", "Motif")


def make(pdf_file=PDF_FILE, admission=None, discharge=None):
    """Write the PDF. With admission / discharge dates, the dates of the stay are changed in the text
    (the app does it for the demo patient, so her document has dates of THIS year)."""
    with open(TEXT_FILE, encoding="utf-8") as f:
        text = f.read()
    if admission and discharge:
        text = text.replace("02/06/2025", admission.strftime("%d/%m/%Y")).replace("09/06/2025", discharge.strftime("%d/%m/%Y"))
    lines = text.splitlines()
    page = canvas.Canvas(pdf_file, pagesize=A4)
    page.setTitle("Compte rendu d'hospitalisation - document FICTIF")
    width, height = A4
    y = height - 60
    for line in lines:
        bold = line.startswith(TITLES)
        size = 14 if line.startswith("COMPTE RENDU") else 10.5
        page.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        if line.startswith("COMPTE RENDU"):
            y -= 8
        page.drawString(56, y, line)
        y -= 20 if line.startswith("COMPTE RENDU") else 15
        if line.startswith("CENTRE HOSPITALIER"):
            page.line(56, y + 6, width - 56, y + 6)
    page.setFont("Helvetica", 8)
    page.drawString(56, 40, "Document fictif - projet étudiant")
    page.save()
    return pdf_file


def main():
    print("Saved:", make())


if __name__ == "__main__":
    main()