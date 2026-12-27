"""Ephemeral OCR of a Lesotho national ID front. Never store the image or OCR transcript."""
import io
import logging
import math
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from threading import BoundedSemaphore
from time import perf_counter

from services.id_photo import mask_thresholds, photo_regions
from pypdf import PdfReader
from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat

# Initialise JPEG and PPM codecs once per worker, before the first upload.
Image.preinit()
slots = BoundedSemaphore(1)


def _card(image, *, region_only=False, photo=False):
    w, h = image.size
    small = image.resize((w // 8, h // 8), reducing_gap=2.0 if region_only else None)
    thresholds = mask_thresholds(small) if photo else (205, 235)
    for threshold in thresholds:
        mask = small.point(lambda p: 255 if p < threshold else 0).filter(
            ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(5))
        if mask.histogram()[255] >= small.width * small.height * .03:
            break
    if not mask.getbbox():
        raise ValueError

    def area(angle):
        x, y, r, b = mask.rotate(angle, expand=True).getbbox()
        return (r - x) * (b - y)

    # Refine a coarse estimate only on the optional quick path.
    if region_only:
        coarse = min(range(-90, 90, 6), key=area)
        angle = min(range(coarse - 4, coarse + 5, 2), key=area)
    else:
        angle = min(range(-90, 90, 2), key=area)
    angle = min(range(angle - 2, angle + 3), key=area)
    x, y, r, b = [v * 8 for v in mask.rotate(angle, expand=True).getbbox()]
    if min(r - x, b - y) < 220:
        raise ValueError
    if region_only:
        # Map just the detected rectangle back into the source page.
        a = math.radians(angle)
        cos, sin = math.cos(a), math.sin(a)
        # The expanded page has the original parity on each axis.
        def center(length, other):
            span = length * abs(cos) + other * abs(sin)
            return length / 2 + math.ceil((span - length) / 2 - 1e-9)

        dx, dy = x - center(w, h), y - center(h, w)
        matrix = (cos, -sin, w / 2 + cos * dx - sin * dy,
                  sin, cos, h / 2 + sin * dx + cos * dy)
        card = image.transform((r - x, b - y), Image.Transform.AFFINE, matrix,
                               resample=Image.Resampling.BICUBIC, fillcolor=255)
    else:
        card = image.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC,
                            fillcolor=255).crop((x, y, r, b))
    if card.height > card.width:
        card = card.transpose(Image.Transpose.ROTATE_90)
    card.thumbnail((1900, 1300))
    return (card, threshold < 205) if photo else card


def _read(image, digits=False, *, dense=False):
    buf = io.BytesIO()
    image.save(buf, "PPM")
    options = ["7", "-c", "tessedit_char_whitelist=0123456789"] if digits else ["6" if dense else "11"]
    return subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", *options],
        input=buf.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        check=True, timeout=6, env={**os.environ, 'OMP_THREAD_LIMIT': '1'},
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


def _page_image(data):
    """Accept only plain single-image scans. Render overlays, masks and crops normally."""
    if len(data) > 5 * 1024 * 1024 or b"/ObjStm" in data:
        return None
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted or "/OCProperties" in reader.root_object:
        return None
    tree = reader.root_object["/Pages"]
    if tree.get("/Count") != 1 or len(tree["/Kids"]) != 1 or tree["/Kids"][0].get_object().get("/Type") != "/Page":
        return None
    page = reader.pages[0]
    if page.rotation or any(k in page for k in (
        "/Annots", "/Group", "/UserUnit", "/SMask", "/CropBox", "/TrimBox",
    )):
        return None
    width, height = map(float, (page.mediabox.width, page.mediabox.height))
    if not (0 < width <= 14400 and 0 < height <= 14400) or any(page.mediabox.lower_left):
        return None
    resources = page["/Resources"]
    if set(resources) - {"/XObject", "/ProcSet"} or len(resources["/XObject"]) != 1:
        return None
    content = page["/Contents"]
    if not isinstance(content, dict) or "/Filter" in content or len(content.get_data()) > 1024:
        return None
    ops = page.get_contents().operations
    if not ops or ops[0] != ([], b"q") or ops[-1] != ([], b"Q"):
        return None
    inner = ops[1:-1]
    if inner and inner[0] == ([1, 0, 0, 1, 0, 0], b"cm"):
        inner = inner[1:]
    if (len(inner) != 2 or inner[0] != ([width, 0, 0, height, 0, 0], b"cm")
            or inner[1][1] != b"Do" or len(inner[1][0]) != 1):
        return None
    obj = resources["/XObject"][inner[1][0][0]]
    if (obj.get("/Subtype") != "/Image" or obj.get("/BitsPerComponent") != 8
            or obj.get("/ColorSpace") not in ("/DeviceRGB", "/DeviceGray")
            or set(obj) - {"/Type", "/Subtype", "/Width", "/Height", "/ColorSpace",
                           "/BitsPerComponent", "/Filter", "/Length"}
            or obj.get("/Filter") not in ("/DCTDecode", ["/DCTDecode"], ["/FlateDecode", "/DCTDecode"])):
        return None
    with Image.open(io.BytesIO(obj.get_data()), formats=["JPEG"]) as im:
        if (im.mode != ("RGB" if obj["/ColorSpace"] == "/DeviceRGB" else "L")
                or im.size != (obj["/Width"], obj["/Height"]) or im.width * im.height > 40000000
                or min(im.size) < 220 or abs(im.width / im.height * height / width - 1) > .01):
            return None
        scale = 3600 / max(width, height)
        size = (math.ceil(width * scale), math.ceil(height * scale))
        if min(size) < 220:
            return None
        im.draft("L", tuple(int(v * .9) for v in size))
        gray = im if im.mode == "L" else im.convert("L")
        return gray.resize(size, Image.Resampling.BILINEAR)


def _normalize_light(image):
    # A dim sheet can fall entirely below the card detector's background
    # threshold. Ignore isolated highlights when estimating paper white.
    histogram = image.histogram()
    pixels = image.width * image.height
    if sum(histogram[235:]) <= pixels * .01 and sum(histogram[32:]) > pixels * .01:
        return ImageOps.autocontrast(image, cutoff=(0, 1))
    return image


def _restore_edges(card):
    # Estimate fine detail relative to contrast on the small deskewed crop.
    contrast = ImageStat.Stat(card).stddev[0]
    if contrast > 10:
        detail = ImageChops.difference(card, card.filter(ImageFilter.BoxBlur(1)))
        if ImageStat.Stat(detail).rms[0] < .13 * contrast:
            return card.filter(ImageFilter.UnsharpMask(radius=1, percent=160, threshold=3))
    return card


def _read_regions(text, digits, *, split_rows):
    # The blank gutter between surname and first name lets both blocks run
    # concurrently. Keep the original layout when ink crosses that gutter.
    split = round(text.height * .62)
    pad = max(2, round(text.height * .007))
    parallel = split_rows and text.height >= 200 and (
        text.crop((0, split - pad, text.width, split + pad)).getextrema()[0] >= 128
    )
    with ThreadPoolExecutor(max_workers=2 if parallel else 1) as pool:
        number = pool.submit(_read, digits, True)
        if parallel:
            upper = pool.submit(_read, text.crop((0, 0, text.width, split)))
            lower = _read(text.crop((0, split, text.width, text.height)))
            transcript = upper.result() + "\n" + lower
        else:
            transcript = _read(text)
        digits_read = "".join(number.result().split())
    result = fields(transcript, digits_read)
    if parallel and len(result) != 6:
        # Retry the original layout with the independent digit check intact.
        result = fields(_read(text), digits_read)
    return result


def _fast_fields(image, *, orient=False):
    if orient:
        card, shadow = _card(image, region_only=True, photo=True)
    else:
        card = _card(image, region_only=True)
    w, h = card.size
    if orient:
        card = _restore_edges(card)
        # Deskew leaves two possible directions. Prefer the end with the
        # printed heading. This only orders OCR, never validates the result.
        left, top = round(.30 * w), round(.05 * h)
        right, bottom = round(.76 * w), round(.20 * h)
        heading = card.crop((left, top, right, bottom))
        opposite = card.crop((w - right, h - bottom, w - left, h - top))
        top_ink = sum(heading.histogram()[:120])
        bottom_ink = sum(opposite.histogram()[:120])
        if bottom_ink > top_ink:
            card = card.transpose(Image.Transpose.ROTATE_180)
        ambiguous = min(top_ink, bottom_ink) >= .8 * max(top_ink, bottom_ink)
        regions = photo_regions(card, ambiguous=ambiguous, shadow=shadow)
        if regions:
            upper, lower, digits = regions
            with ThreadPoolExecutor(max_workers=2) as pool:
                number = pool.submit(_read, digits, True)
                header = pool.submit(_read, upper)
                details = _read(lower, dense=not shadow)
                return fields(header.result() + "\n" + details, "".join(number.result().split()))
    # Leave room below the digits for rounding during quarter turns.
    box = (round(.495 * w), round(.26 * h), round(.88 * w), round((.36 if orient else .344) * h))
    # Keep the headings and six labels, skipping the portrait and issue metadata.
    text = card.crop((round(.285 * w), 0, w, round(.70 * h)))
    if orient:
        # Slight downsampling smooths interpolation artifacts after deskew.
        text = text.resize((round(text.width * .95), round(text.height * .95)),
                           Image.Resampling.BICUBIC)
    digits = card.crop(box)
    return _read_regions(text, digits, split_rows=orient)


def _prepare(data, formats):
    with Image.open(io.BytesIO(data), formats=formats) as source:
        if min(source.size) < 220 or source.width * source.height > 24000000:
            raise ValueError
        source.thumbnail((3600, 3600))
        ImageOps.exif_transpose(source, in_place=True)
        return source.convert("L")


def scan(data):
    started = perf_counter()
    pdf = data.startswith(b"%PDF-")
    if pdf:
        try:
            image = _page_image(data)
        except Exception:
            # Unsupported PDF structures are handled by the bounded renderer below.
            image = None
    else:
        image = _normalize_light(_prepare(data, ["JPEG", "PNG"]))
    prepared = perf_counter()
    if image is not None:
        try:
            result = _fast_fields(image) if pdf else _fast_fields(image, orient=True)
            if len(result) == 6:
                finished = perf_counter()
                if finished - started >= 1:
                    logging.getLogger(__name__).info(
                        "Slow ID preview prepare_ms=%d recognition_ms=%d",
                        (prepared - started) * 1000, (finished - prepared) * 1000,
                    )
                return result
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
    return _render_scan(data) if pdf else _full_fields(image)


def _render_scan(data):
    page = subprocess.run(
        ["pdftoppm", "-singlefile", "-scale-to", "3600", "-gray", "-"],
        input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=8,
    ).stdout
    return _full_fields(_prepare(page, ["PPM"]))


def _full_fields(image):
    card = _card(image)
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
