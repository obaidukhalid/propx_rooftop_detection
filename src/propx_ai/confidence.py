"""
Confidence scores.

Every score is derived from something measured, never assigned by hand. The
general shape is: how well do two independent sources agree, and how much of
the evidence was usable. Each function documents its own formula.

Scores are in [0, 1] and are not probabilities -- they rank how much weight a
given attribute deserves, and they are deliberately capped below 1.0 because
nothing here has been validated against ground truth.
"""

import numpy as np

# How reliably each surface class can be told apart in RGB alone. Red tiles are
# unmistakable; a green roof cannot be separated from green-painted metal
# without a near-infrared band, so it is heavily discounted. gravel_flat is the
# fallback class, so it earns less credit than a positively identified one.
MATERIAL_RELIABILITY = {
    "tiled": 0.90,
    "solar": 0.70,
    "metal": 0.60,
    "gravel_flat": 0.55,
    "glass": 0.40,
    "green": 0.35,
    "unknown": 0.20,
}

MAX_SCORE = 0.95           # nothing is validated against ground truth
STRUCTURES_STALE_CAP = 0.6  # structures come from 2015 height data


def _clip(value, low=0.05, high=MAX_SCORE):
    return float(np.clip(value, low, high))


def outline_confidence(on_building_fraction, alignment_shift_m):
    """
    outline = (share of the model outline sitting on a real building)
              x (penalty for drifting off the roof edges in the 2025 photo)

    The shift is measured by sliding the outline against image edges; beyond
    about 6 m the outline is no longer describing the roof we can see.
    """
    align = np.clip(1.0 - alignment_shift_m / 6.0, 0.5, 1.0)
    return _clip(on_building_fraction * align)


def area_confidence(outline_conf, area_model, area_ndsm):
    """
    area = outline confidence x agreement between the two area estimates

    The model's surveyed 3D area and the nDSM-derived one are independent, so
    how closely they track each other says how trustworthy the figure is.
    """
    if not area_model or not area_ndsm:
        return _clip(outline_conf * 0.7)
    ratio = min(area_model, area_ndsm) / max(area_model, area_ndsm)
    return _clip(outline_conf * (0.5 + 0.5 * ratio))


def pitch_confidence(pitch_model, pitch_ndsm):
    """
    pitch = agreement between the model's surveyed pitch and the nDSM's
    measured pitch, falling off linearly and reaching zero credit at 15 deg.
    """
    if pitch_model is None or pitch_ndsm is None:
        return 0.3
    return _clip(1.0 - abs(pitch_model - pitch_ndsm) / 15.0, 0.15)


def roof_type_confidence(model_types_agree, pitch_conf):
    """
    type = (do the model's own units agree on a type) x pitch confidence

    Pitch is what distinguishes flat from pitched, so a type claim is only as
    good as the pitch evidence behind it. Units disagreeing is not an error --
    it is how 'complex' is detected -- but it does make the label less crisp.
    """
    base = 1.0 if model_types_agree else 0.8
    return _clip(base * (0.4 + 0.6 * pitch_conf))


def orientation_confidence(model_aspect, ndsm_aspect, is_flat):
    """
    orientation = agreement between the model's stated aspect and the aspect
    measured off the nDSM, as a circular difference. A flat roof has no
    meaningful orientation, so it is reported as not applicable.
    """
    if is_flat:
        return None
    if model_aspect is None or ndsm_aspect is None:
        # A gable or hipped roof has opposing faces and therefore no single
        # aspect. That is a property of the roof, not a failure to measure, so
        # report it as not applicable rather than as low confidence.
        return None
    diff = abs((model_aspect - ndsm_aspect + 180.0) % 360.0 - 180.0)
    return _clip(1.0 - diff / 90.0, 0.15)


def material_confidence(shares, shadow_share):
    """
    material = (reliability of the classes actually found, weighted by how much
    of the roof each covers) x (share of the roof that was judgeable at all)

    A roof that is 94% red tile scores high because tile is separable in RGB.
    A roof split between metal, gravel and green scores low, because those are
    exactly the classes RGB confuses.
    """
    if not shares:
        return 0.1
    total = sum(shares.values()) or 1.0
    weighted = sum(share * MATERIAL_RELIABILITY.get(name, 0.3)
                   for name, share in shares.items()) / total
    return _clip(weighted * (1.0 - shadow_share))


def solar_confidence(solar_share, large_patch_fraction, shadow_share):
    """
    solar = for a roof with panels, how much of the detection sits in large
    coherent arrays rather than scattered specks; for a roof without, how
    cleanly we could see the roof to rule them out.
    """
    if solar_share < 0.02:
        return _clip(0.85 * (1.0 - shadow_share))
    return _clip((0.40 + 0.50 * large_patch_fraction) * (1.0 - shadow_share))


def structures_confidence(height_sources_agree):
    """
    structures = capped low on principle: they are read from the 2015 height
    model, so anything built since is invisible to them regardless of how well
    the detection works on the data we have.
    """
    return _clip(STRUCTURES_STALE_CAP * (1.0 if height_sources_agree else 0.6))


def circular_mean_deg(angles, weights=None):
    """
    Mean of compass bearings, which cannot be averaged arithmetically.

    Angle and weight are filtered as pairs -- dropping the flat-roof sentinel
    (-1) from the angles while slicing the weights separately would pair every
    remaining angle with the wrong face area.
    """
    if weights is None:
        weights = [1.0] * len(angles)
    pairs = [(a, w) for a, w in zip(angles, weights) if a is not None and a >= 0]
    if not pairs:
        return None
    rad = np.radians([a for a, _ in pairs])
    w = np.asarray([w for _, w in pairs], dtype=float)
    sin, cos = (w * np.sin(rad)).sum(), (w * np.cos(rad)).sum()
    mean = float(np.degrees(np.arctan2(sin, cos)) % 360.0)
    # Resultant length: 1 when every face points the same way, ~0 when they
    # oppose each other. A hipped roof's four faces cancel, so its "mean"
    # bearing is noise -- callers use this to refuse to report one.
    resultant = float(np.hypot(sin, cos) / max(w.sum(), 1e-9))
    return mean, resultant


ORIENTATION_MIN_RESULTANT = 0.5   # below this the roof has no single aspect


def dominant_bearing(angles, weights=None):
    """The roof's single aspect, or None when its faces point opposite ways."""
    result = circular_mean_deg(angles, weights)
    if result is None:
        return None
    mean, resultant = result
    return mean if resultant >= ORIENTATION_MIN_RESULTANT else None


def compass_name(bearing):
    if bearing is None:
        return None
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return names[int((bearing + 22.5) % 360 // 45)]
