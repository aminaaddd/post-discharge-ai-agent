"""
make_demo_report.py : make a picture (PNG) of the FICTIONAL report samples/compte_rendu_FICTIF.txt,
to PRINT it (or show it on a screen) and test the "Scan my report" page with the camera.
    python make_demo_report.py
It writes samples/compte_rendu_FICTIF.png (an A4 page). No real patient: everything is invented.
"""
import os
from PIL import Image, ImageDraw, ImageFont

FOLDER = os.path.dirname(os.path.abspath(__file__))


def font(size, bold=False):
    """A normal font: DejaVu on Linux, Arial on Windows, otherwise the default one."""
    names = (["DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf"] if bold
             else ["DejaVuSans.ttf", "arial.ttf", "Arial.ttf"])
    folders = ["", "/usr/share/fonts/truetype/dejavu/", "C:/Windows/Fonts/", "/Library/Fonts/"]
    for name in names:
        for folder in folders:
            try:
                return ImageFont.truetype(folder + name, size)
            except OSError:
                continue
    return ImageFont.load_default()


def main():
    with open(os.path.join(FOLDER, "samples", "compte_rendu_FICTIF.txt"), encoding="utf-8") as f:
        lines = f.read().splitlines()
    page = Image.new("RGB", (1240, 1754), "white")            # A4 at 150 dpi
    draw = ImageDraw.Draw(page)
    y = 110
    for line in lines:
        is_title = line.isupper() or line.endswith(":") or line.startswith(("CENTRE", "Devenir", "Traitement"))
        f = font(34 if line.startswith("COMPTE") else 27, bold=is_title)
        if line.strip():
            draw.text((110, y), line, fill=(20, 20, 20), font=f)
        y += 48 if line.strip() else 26
    draw.text((110, 1650), "Document fictif - projet étudiant", fill=(120, 120, 120), font=font(20))
    out = os.path.join(FOLDER, "samples", "compte_rendu_FICTIF.png")
    page.save(out)
    print("Saved:", out)


if __name__ == "__main__":
    main()
