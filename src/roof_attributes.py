"""
Roof attributes that are not in the city model: surface material, solar panels
and other rooftop structures.

Material and solar come from the 2025 orthophoto, so they describe the roof as
it is today. Rooftop structures come from the 2015 nDSM and are therefore as
old as the height data.
"""

import cv2
import numpy as np

# --- material classes, in the order they are tested -------------------------
# "shadow" is not a material: those pixels carry no usable colour, so they are
# reported separately and excluded from the material shares rather than being
# forced into a class they cannot support.
MATERIALS = ["solar", "green", "tiled", "glass", "metal", "gravel_flat",
             "shadow", "unknown"]
NON_MATERIAL = {"shadow"}

# Thresholds calibrated against measured signatures on this tile. Hues in
# degrees. Red tiles sit at hue ~22 with saturation ~92 and B-R ~ -59;
# vegetation at hue ~106 with 2G-R-B ~ +39 and texture ~10; the teal metal roof
# on B06 at hue ~176 with texture ~3. Hue and texture together are what keep
# green-painted metal out of the "green roof" class -- with no near-infrared
# band there is no cleaner separator available.
SHADOW_MAX_V = 60          # too dark to judge colour from
SOLAR_MIN_TEXTURE = 14.0   # cell grid; smooth sheet metal does not reach this
SOLAR_MAX_SAT = 55         # panels read neutral; B06's teal roof does not
SOLAR_MIN_BLUE = 6         # B - R, for panels seen in full sun
SOLAR_MAX_V = 170
SOLAR_DARK_FRACTION = 0.70  # ... or simply much darker than the roof around it
# Relaxed test used only to complete an array that a strict seed already found.
SOLAR_WEAK_TEXTURE = 9.0
SOLAR_WEAK_SAT = 65
SOLAR_WEAK_DARK_FRACTION = 0.92
SOLAR_WEAK_BLUE = -6
GREEN_MIN_INDEX = 28       # 2G - R - B
GREEN_HUE = (70, 145)      # excludes the blue-green of patinated/painted metal
GREEN_MIN_SAT = 40
GREEN_MIN_TEXTURE = 5.0    # planting is mottled, sheet metal is not
TILE_HUE = (5, 45)         # red-orange
TILE_MIN_SAT = 55
GLASS_MIN_V = 225
GLASS_MAX_SAT = 40
METAL_MAX_SAT = 75
METAL_MAX_TEXTURE = 8.0
MIN_SOLAR_PATCH_SQM = 4.0
MIN_MATERIAL_SHARE = 0.05  # below this a class is noise, not a surface


def local_texture(gray, sigma=2.0):
    """Local standard deviation -- smooth metal is low, gravel and panels high."""
    g = gray.astype(np.float32)
    mean = cv2.GaussianBlur(g, (0, 0), sigma)
    var = cv2.GaussianBlur(g * g, (0, 0), sigma) - mean * mean
    return np.sqrt(np.clip(var, 0, None))


def classify_materials(rgb, mask, pixel_size_m):
    """
    Per-pixel surface class inside `mask`.

    Returns (label array, {material: share of masked area}). Shares below
    MIN_MATERIAL_SHARE are folded away so the result reads as a short list.
    """
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    hue = hsv[:, :, 0].astype(np.float32) * 2.0     # OpenCV packs hue into 0..179
    sat = hsv[:, :, 1].astype(np.float32)
    val = hsv[:, :, 2].astype(np.float32)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    texture = local_texture(gray)
    r, g, b = (rgb[:, :, i].astype(np.float32) for i in range(3))
    green_index = 2 * g - r - b

    labels = np.full(rgb.shape[:2], MATERIALS.index("unknown"), np.uint8)

    shadow = val < SHADOW_MAX_V

    # Panels are always finely structured and never red, but their brightness
    # depends on the roof: dark grey against a white membrane (B03), mid-blue
    # against nothing else at all when they cover the whole roof (B11). So they
    # qualify either by being distinctly blue, or by being much darker than the
    # roof around them.
    roof_val = float(np.median(val[mask])) if mask.any() else 0.0
    structured = (texture > SOLAR_MIN_TEXTURE) & (sat < SOLAR_MAX_SAT)
    seeds = structured & (
        (((b - r) > SOLAR_MIN_BLUE) & (val < SOLAR_MAX_V))
        | ((val < SOLAR_DARK_FRACTION * roof_val) & ((b - r) > 0))
    ) & mask
    # An array is one object: the strict test fires on part of it (rows in full
    # sun read differently from rows in haze), so grow each seed through
    # neighbouring panel-like pixels instead of reporting the fragments.
    weak = (texture > SOLAR_WEAK_TEXTURE) & (sat < SOLAR_WEAK_SAT) \
        & (val < SOLAR_WEAK_DARK_FRACTION * roof_val) & ((b - r) > SOLAR_WEAK_BLUE) & mask
    solar = _grow_from_seeds(seeds, weak)
    solar = _clean_patches(solar, pixel_size_m, MIN_SOLAR_PATCH_SQM)
    green = (green_index > GREEN_MIN_INDEX) & (sat > GREEN_MIN_SAT) \
        & (hue >= GREEN_HUE[0]) & (hue <= GREEN_HUE[1]) & (texture > GREEN_MIN_TEXTURE)
    tiled = (hue >= TILE_HUE[0]) & (hue <= TILE_HUE[1]) & (sat > TILE_MIN_SAT)
    glass = (val > GLASS_MIN_V) & (sat < GLASS_MAX_SAT)
    metal = (sat < METAL_MAX_SAT) & (texture < METAL_MAX_TEXTURE)

    for name, test in (("gravel_flat", np.ones_like(solar)), ("metal", metal),
                       ("glass", glass), ("tiled", tiled), ("green", green),
                       ("solar", solar), ("shadow", shadow)):
        labels[test & mask] = MATERIALS.index(name)

    # Shares are of the surface we could actually judge, not of the whole roof.
    judged = mask & (labels != MATERIALS.index("shadow"))
    total = int(judged.sum())
    shares = {}
    if total:
        for i, name in enumerate(MATERIALS):
            if name in NON_MATERIAL:
                continue
            share = float(((labels == i) & judged).sum()) / total
            if share >= MIN_MATERIAL_SHARE:
                shares[name] = round(share, 3)
    shares = dict(sorted(shares.items(), key=lambda kv: -kv[1]))
    shadow_share = float((labels[mask] == MATERIALS.index("shadow")).sum()) / max(1, int(mask.sum()))
    return labels, shares, round(shadow_share, 3)


def _grow_from_seeds(seeds, permitted):
    """Keeps every connected region of `permitted` that contains a seed pixel."""
    if not seeds.any():
        return seeds
    n, lab = cv2.connectedComponents(permitted.astype(np.uint8), 8)
    hit = set(np.unique(lab[seeds])) - {0}
    # Union with the seeds: a seed pixel that the relaxed test happens to
    # exclude is still a detection, so growing must only ever add.
    return (np.isin(lab, list(hit)) | seeds) if hit else seeds


def _clean_patches(binary, pixel_size_m, min_area_sqm):
    """Drops speckle and keeps only patches larger than `min_area_sqm`."""
    b = binary.astype(np.uint8)
    b = cv2.morphologyEx(b, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    b = cv2.morphologyEx(b, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(b, 8)
    keep = np.zeros_like(b, bool)
    min_px = min_area_sqm / (pixel_size_m ** 2)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= min_px:
            keep |= lab == i
    return keep


def find_superstructures(ndsm, mask, pixel_size_m, min_height_m=1.0, min_area_sqm=1.5):
    """
    Rooftop objects: anything standing above the local roof surface.

    The roof surface itself may be sloped, so the reference is a heavily
    smoothed version of the roof rather than a single height.
    """
    filled = np.where(mask, ndsm, np.nan)
    smooth_sigma = max(1.0, 3.0 / pixel_size_m)
    base = _nan_blur(filled, smooth_sigma)
    above = (ndsm - base) > min_height_m
    above &= mask
    patches = _clean_patches(above, pixel_size_m, min_area_sqm)

    n, lab, stats, _ = cv2.connectedComponentsWithStats(patches.astype(np.uint8), 8)
    objects = []
    for i in range(1, n):
        sel = lab == i
        objects.append({
            "area_sqm": round(float(sel.sum()) * pixel_size_m ** 2, 1),
            "height_above_roof_m": round(float(np.nanmax((ndsm - base)[sel])), 1),
        })
    objects.sort(key=lambda o: -o["area_sqm"])
    return patches, objects


def _nan_blur(array, sigma):
    """Gaussian blur that ignores NaNs, used to get a local roof baseline."""
    valid = np.isfinite(array).astype(np.float32)
    filled = np.where(np.isfinite(array), array, 0).astype(np.float32)
    num = cv2.GaussianBlur(filled, (0, 0), sigma)
    den = cv2.GaussianBlur(valid, (0, 0), sigma)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 1e-6, num / den, np.nan)
