"""Transient single-page government payroll preview. Never persist OCR output."""
import io
import os
import re
import subprocess
from decimal import Decimal

from PIL import Image, ImageOps


def _run(command, data):
    return subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={**os.environ, "OMP_THREAD_LIMIT": "1"}, check=True, timeout=8).stdout


def single_page(data):
    info = _run(["pdfinfo", "-"], data)
    return re.findall(rb"(?m)^Pages:[ \t]+(\d+)[ \t]*$", info) == [b"1"]


def _ocr(image, digits=False):
    buffer = io.BytesIO()
    image.save(buffer, "PPM")
    args = ["tesseract", "stdin", "stdout", "--psm", "7" if digits else "6"]
    if digits:
        args.extend(["-c", "tessedit_char_whitelist=0123456789,."])
    return _run(args, buffer.getvalue()).decode(errors="replace").strip()


def _bands(image, left):
    # Shaded caption bars locate totals even when the labels are white on blue.
    w, h = image.size
    strip = image.crop((int(w * left), 0, int(w * (left + .16)), h))
    rows = strip.point(lambda v: 255 if v < 180 else 0).resize((1, h), Image.Resampling.BOX)
    start = None
    for y, value in enumerate(rows.tobytes()):
        if value > 115:
            if start is None:
                start = y
        elif start is not None:
            if .009 * h < y - start < .025 * h and .32 * h < start < .67 * h:
                yield (start + y) // 2
            start = None


def _amount(image, left, right, y):
    w, h = image.size
    strip = image.crop((int(w*left), y-40, int(w*right), y+40))
    binary = strip.point(lambda v: 255 if v < 155 else 0)
    columns = binary.resize((strip.width, 1), Image.Resampling.BOX).tobytes()
    edge = next((i for i, v in enumerate(columns) if v > 92 and i > 50 and
                 max(columns[i+4:i+10], default=0) < 65), None)
    if left > .5:
        # Some older forms have open-ended horizontal rules and no right edge.
        edge = next((i for i in reversed(range(len(columns))) if columns[i] > 10), None)
    if edge is None:
        return None
    right_x = int(w*left) + edge - (4 if left > .5 else 5)
    crop = image.crop((right_x-int(.084*w), y-40, right_x, y+40))
    rows = crop.point(lambda v: 255 if v < 160 else 0).resize((1,80), Image.Resampling.BOX)
    lines = [i for i, v in enumerate(rows.tobytes()) if v > 132]
    top = max((i for i in lines if i < 40), default=0)
    bottom = min((i for i in lines if i > 40), default=80)
    if bottom - top < 23:
        return None
    digits = crop.crop((0, top+4, crop.width, bottom-4))
    value = _ocr(ImageOps.expand(digits, 10, 255), True)
    if re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d{1,9})\.\d{2}", value):
        return Decimal(value.replace(",", ""))


def totals(image):
    h = image.height
    bars = list(_bands(image, .19))
    for gross_y, net_y in zip(bars, bars[1:]):
        if not .025*h < net_y - gross_y < .04*h:
            continue
        other = next((y for y in _bands(image, .56) if abs(y - gross_y) < .012*h), None)
        if other is None:
            continue
        gross = _amount(image, .39, .56, gross_y)
        net = _amount(image, .39, .56, net_y)
        deductions = _amount(image, .81, 1, other)
        if gross and net is not None and deductions is not None and gross == net + deductions:
            return dict(gross=str(gross), net=str(net), deductions=str(deductions))
    return {}


def identifiers(image):
    # Segment the right-hand column so a colon cannot become a leading digit.
    w, h = image.size
    header = image.crop((w//2, int(.04*h), w, int(.35*h)))
    buffer = io.BytesIO()
    header.save(buffer, "PPM")
    tsv = _run(["tesseract", "stdin", "stdout", "--psm", "6", "tsv"], buffer.getvalue())
    lines = {}
    for row in tsv.decode(errors="replace").splitlines():
        cells = row.split("\t")
        if len(cells) == 12 and cells[0] == "5":
            lines.setdefault(tuple(cells[2:5]), []).append(cells)
    result = {}
    for line in lines.values():
        label = " ".join(c[11] for c in line).lower()
        key = "staff" if "staff no" in label else "reference" if "employee reference" in label else None
        if not key:
            continue
        x, y, width, height = map(int, line[-1][6:10])
        if width < .04*w:
            continue
        crop = header.crop((x, max(y-4, 0), x+width+3, y+height+4))
        # Remove isolated punctuation before the first full-height glyph.
        ink = crop.point(lambda v: 255 if v < 155 else 0)
        density = ink.resize((ink.width, 1), Image.Resampling.BOX).tobytes()
        start = next((i for i, v in enumerate(density) if v > 115), 0)
        if 0 < start < 10:
            start = 0
        digits = _ocr(ImageOps.expand(crop.crop((max(0, start-4), 0, crop.width, crop.height)), 10, 255), True)
        if re.fullmatch(r"\d{7}" if key == "staff" else r"\d{8}", digits):
            result[key] = digits
    return result


def fields(text):
    def match(pattern):
        found = re.search(pattern, text, re.I)
        return found[1] if found else None
    return {
        "staff": match(r"Staff\s*No\.?[ :i|]*(\d{7})\b"),
        "reference": match(r"Employee\s*Reference[ :|]*(\d{8})\b"),
        "period": match(r"Pay\s*Period[ =:|]*((?:\d\d-)?[A-Za-z]{3}-\d{4})\b"),
    }


def preview(data):
    if data.startswith(b"%PDF"):
        if not single_page(data):
            raise ValueError("Select one payslip")
        data = _run(["pdftoppm", "-singlefile", "-scale-to", "2921", "-"], data)
    with Image.open(io.BytesIO(data)) as source:
        if source.width * source.height > 24000000:
            raise ValueError("Image too large")
        source.thumbnail((2921, 2921))
        image = ImageOps.exif_transpose(source).convert("L")
    for page in (image, image.transpose(Image.Transpose.ROTATE_180)):
        header = _ocr(page.crop((0, 0, page.width, int(.43*page.height))))
        if re.search(r"Staff\s*Paysli", header, re.I):
            return {**fields(header), **identifiers(page), **totals(page)}
    raise ValueError("Unrecognized layout")
