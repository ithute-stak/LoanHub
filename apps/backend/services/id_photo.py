"""Locate printed rows on unevenly lit or oblique ID photos. No identity data."""
from PIL import Image, ImageChops, ImageFilter


def mask_thresholds(small):
    # A shadow on white paper can form a second, darker background peak.
    hist = small.histogram()
    pixels = small.width * small.height
    peak = max(range(90, 201), key=hist.__getitem__)
    if hist[peak] > pixels * .02 and sum(hist[235:]) > pixels * .25:
        # A narrow dark border also has a strong peak. Require a broad
        # interior patch before changing the normal card detector.
        patch = small.point(lambda p: 255 if abs(p - peak) < 6 else 0)
        interior = patch.filter(ImageFilter.MinFilter(7)).crop(
            (3, 3, small.width - 3, small.height - 3)
        )
        if interior.histogram()[255] > pixels * .01:
            return round(peak * .86), 205, 235
    return 205, 235


def _alignment(card):
    w, h = card.size
    block = card.crop((round(.30*w), round(.255*h), round(.82*w), round(.70*h)))
    ink = block.reduce(max(1, w // 350)).point(lambda p: 255 if p < 120 else 0)

    def score(angle):
        rows = ink.rotate(angle).resize((1, ink.height), Image.Resampling.BOX)
        return sum(v*v for v in rows.tobytes())

    baseline = score(0)
    best, angle = max((score(a), a) for a in range(-7, 8))
    return best / max(baseline, 1), angle


def _bands(contrast):
    # Require five approximately evenly spaced print lines starting with
    # the number. Do not split text on ambiguous or overlapping rows.
    w, h = contrast.size
    block = contrast.crop((round(.30*w), 0, round(.79*w), h))
    ink = block.point(lambda p: 255 if p < 110 else 0)
    rows = ink.resize((1, h), Image.Resampling.BOX).tobytes()
    spans = []
    for i, density in enumerate(rows):
        if density < 14:
            continue
        if spans and i - spans[-1][1] <= 2:
            spans[-1][1] = i
        else:
            spans.append([i, i])
    bands = [(a, b) for a, b in spans if .26*h < a < .72*h and .02*h < b-a < .055*h]
    if len(bands) >= 5 and all(.06*h < b[0]-a[0] < .095*h and b[0]-a[1] > .01*h
                               for a, b in zip(bands[:4], bands[1:5])):
        return bands[:5]
    return None


def photo_regions(card, *, ambiguous, shadow):
    """Recover the reading angle and row boundaries independently of the card edges."""
    w, h = card.size
    number = card.crop((round(.51*w), round(.28*h), round(.75*w), round(.36*h)))
    washed = sum(number.histogram()[:60]) < .02 * number.width * number.height
    if not (washed or ambiguous or shadow):
        return None

    gain, angle = _alignment(card)
    if ambiguous:
        flipped = card.transpose(Image.Transpose.ROTATE_180)
        other_gain, other_angle = _alignment(flipped)
        if other_gain > max(1.15, gain):
            card, angle, gain = flipped, other_angle, other_gain
    if gain > 1.15:
        card = card.rotate(angle, Image.Resampling.BICUBIC, fillcolor=255)
    elif not (washed or shadow):
        return None

    # Remove slowly varying illumination for row detection. Preserve original
    # intensities for the independent number check.
    background = card.filter(ImageFilter.BoxBlur(max(2, round(w / 66))))
    contrast = ImageChops.subtract(card, background, .45, 245)
    bands = _bands(contrast)
    if not bands:
        return None
    start, end = bands[0]
    pad = round(.015*h)
    digits = card.crop((round(.495*w), start-pad, round(.88*w), end+pad))
    split = (bands[1][1] + bands[2][0]) // 2
    bottom = bands[-1][1] + round(.02*h)
    left = round(.285*w)
    source = contrast if shadow else card
    return source.crop((left, 0, w, split)), source.crop((left, split, w, bottom)), digits
