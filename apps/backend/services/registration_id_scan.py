"""Ephemeral OCR of a Lesotho national ID front. Never store the image or OCR transcript."""
import io
import re
import subprocess
from datetime import date, datetime
from threading import BoundedSemaphore

from PIL import Image, ImageFilter, ImageOps

slots = BoundedSemaphore(1)


def _card(image):
    w, h = image.size
    small = image.resize((w // 8, h // 8))
    for threshold in (205, 235):
        mask = small.point(lambda p: 255 if p < threshold else 0).filter(
            ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(5))
        if mask.histogram()[255] >= small.width * small.height * .03:
            break
    if not mask.getbbox():
        raise ValueError

    def area(angle):
        x, y, r, b = mask.rotate(angle, expand=True).getbbox()
        return (r - x) * (b - y)

    angle = min(range(-90, 90, 2), key=area)
    angle = min(range(angle - 2, angle + 3), key=area)
    x, y, r, b = [v * 8 for v in mask.rotate(angle, expand=True).getbbox()]
    if min(r - x, b - y) < 220:
        raise ValueError
    card = image.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC,
                        fillcolor=255).crop((x, y, r, b))
    if card.height > card.width:
        card = card.transpose(Image.Transpose.ROTATE_90)
    card.thumbnail((1900, 1300))
    return card


def _read(image, digits=False):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    options = ["7", "-c", "tessedit_char_whitelist=0123456789"] if digits else ["11"]
    return subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", *options],
        input=buf.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        check=True, timeout=6,
    ).stdout.decode("utf8", "replace").strip()


def fields(transcript, number):
    lines = " ".join(transcript.split())
    if not re.search(r"Kingdom of Lesotho|National Identity Card", lines, re.I):
        return {}
    found = re.search(r"\bID Number\s+(\d{12})\b", lines, re.I)
    if not found or number != found[1]:
        return {}
    result = {"national_id": number}
    for label, end, key in [("Surname", "First Name", "last_name"),
                            ("First Name", "Nationality", "first_name")]:
        name = re.search(rf"\b{label}\s+([A-Za-z' -]{{2,65}}?)\s+{end}\b", lines, re.I)
        if name and all(len(word) > 1 for word in name[1].split()):
            result[key] = name[1].strip()
    sex = re.search(r"\bSex\s+(male|female)\b", lines, re.I)
    if sex:
        result["gender"] = sex[1].lower()
    birth = re.search(r"Date of Birth\s+(?:Sex\s+(?:male|female)\s+)?(\d{2}/\d{2}/\d{4})\b", lines, re.I)
    if birth:
        try:
            dob = datetime.strptime(birth[1], "%d/%m/%Y").date()
            if 1900 <= dob.year and dob < date.today():
                result["date_of_birth"] = dob.isoformat()
        except ValueError:
            pass
    if re.search(r"\bNationality Mosotho\b", lines, re.I):
        result["nationality"] = "Mosotho"
    return result


def scan(data):
    if data.startswith(b"%PDF-"):
        data = subprocess.run(
            ["pdftoppm", "-singlefile", "-scale-to", "3600", "-gray", "-"],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=8,
        ).stdout
        formats = ["PPM"]
    else:
        formats = ["JPEG", "PNG"]
    with Image.open(io.BytesIO(data), formats=formats) as source:
        if min(source.size) < 220 or source.width * source.height > 24000000:
            raise ValueError
        source.thumbnail((3600, 3600))
        card = _card(ImageOps.exif_transpose(source).convert("L"))
    for front in (card, card.transpose(Image.Transpose.ROTATE_180)):
        transcript = _read(front)
        if not re.search(r"\bID Number\s+\d{12}\b", " ".join(transcript.split()), re.I):
            continue
        w, h = front.size
        box = (round(.495*w), round(.26*h), round(.88*w), round(.344*h))
        number = "".join(_read(front.crop(box), True).split())
        result = fields(transcript, number)
        if result:
            return result
    return {}
