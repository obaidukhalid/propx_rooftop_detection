"""
Step 0: is each building's 2015 model still what the 2025 orthophoto shows?

Writes output/110074/age_check/<id>.png -- three panels per building: the 2025
photo, the 2015 nDSM, and the 2015 building footprint, all with the model
outline on top. Also writes output/110074/age_check.json with the numbers.

The automated number is model-vs-2015-nDSM agreement, which catches a model
that was always wrong. It cannot catch a building that was replaced after 2015,
because the model and the nDSM are the same vintage -- that is what the panels
are for, and the verdict below is set from reading them.
"""

import json

import cv2
import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.windows import from_bounds

from .buildings import (CITY_MODEL, DGM, DOM, ORTHO, ROOT, load_markings,
                        match_units_to_markings, model_outline, significant_units)
from .citygml import load_building_units
from .ndsm import read_ndsm

OUT_DIR = ROOT / "output" / "110074"
PANEL_DIR = OUT_DIR / "age_check"          # per-building three-panel sheets
RESULTS_JSON = OUT_DIR / "age_check.json"  # the measurements behind them
PAD_M = 12.0
BUILDING_H_M = 2.5        # nDSM above this counts as "a building is here"
HEIGHT_TOL_M = 3.0        # model vs nDSM height agreement


def analyse(units, ndsm, transform, pixel_size):
    """Footprint and height agreement between the model and the 2015 nDSM."""
    outline = model_outline(units)
    model_mask = rasterize([(outline, 1)], out_shape=ndsm.shape,
                           transform=transform, dtype="uint8").astype(bool)
    ndsm_mask = ndsm > BUILDING_H_M

    inter = np.logical_and(model_mask, ndsm_mask).sum()
    union = np.logical_or(model_mask, ndsm_mask).sum()
    iou = float(inter / union) if union else 0.0
    covered = float(inter / model_mask.sum()) if model_mask.sum() else 0.0

    heights = []
    for unit in units:
        if unit.height_roof is None or unit.height_ground is None:
            continue
        m = rasterize([(unit.roof_outline, 1)], out_shape=ndsm.shape,
                      transform=transform, dtype="uint8").astype(bool)
        k = max(1, int(round(1.0 / pixel_size)))
        interior = cv2.erode(m.astype(np.uint8), np.ones((2 * k + 1, 2 * k + 1), np.uint8)).astype(bool)
        if not interior.any():
            interior = m
        if not interior.any():
            continue
        heights.append(float(np.median(ndsm[interior])) - (unit.height_roof - unit.height_ground))

    worst = max(heights, key=abs) if heights else 0.0
    agree = sum(1 for d in heights if abs(d) <= HEIGHT_TOL_M)
    return {
        "model_area_sqm": round(outline.area, 1),
        "footprint_iou_2015": round(iou, 3),
        "model_on_2015_building_pct": round(covered * 100, 1),
        "units": len(units),
        "units_height_agree": agree,
        "worst_height_diff_m": round(worst, 1),
    }


def panels(units, bounds, ndsm, transform):
    h, w = ndsm.shape
    with rasterio.open(ORTHO) as src:
        rgb = src.read([1, 2, 3], window=from_bounds(*bounds, src.transform),
                       out_shape=(3, h, w))
    photo = np.ascontiguousarray(cv2.cvtColor(np.transpose(rgb, (1, 2, 0)), cv2.COLOR_RGB2BGR))
    height = cv2.applyColorMap(np.clip(ndsm * 10, 0, 255).astype(np.uint8), cv2.COLORMAP_TURBO)
    footprint = cv2.cvtColor(((ndsm > BUILDING_H_M) * 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)

    inv = ~transform
    for canvas, title in ((photo, "2025 orthophoto"),
                          (height, "2015 nDSM height"),
                          (footprint, "2015 building footprint")):
        for unit in units:
            pts = np.array([inv * (x, y) for x, y in unit.roof_outline.exterior.coords], np.int32)
            cv2.polylines(canvas, [pts], True, (0, 0, 255), 2, cv2.LINE_AA)
        cv2.putText(canvas, title, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(canvas, title, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    return np.hstack([photo, height, footprint])


def main():
    PANEL_DIR.mkdir(parents=True, exist_ok=True)
    markings = load_markings()
    units_all = load_building_units(CITY_MODEL)
    assigned = match_units_to_markings(units_all, markings)

    results = {}
    print(f"{'id':5}{'units':>6}{'area':>8}{'IoU':>7}{'on-bldg':>9}{'h-agree':>9}{'worst':>7}")
    for bid in sorted(markings):
        units = significant_units(assigned.get(bid, []))
        if not units:
            print(f"{bid:5}  no model units")
            results[bid] = {"units": 0}
            continue
        outline = model_outline(units)
        bounds = tuple(np.array(outline.bounds) + np.array([-PAD_M, -PAD_M, PAD_M, PAD_M]))
        ndsm, _, transform, pixel_size = read_ndsm(DOM, DGM, bounds)
        stats = analyse(units, ndsm, transform, pixel_size)
        results[bid] = stats

        sheet = panels(units, bounds, ndsm, transform)
        scale = max(1.0, 900 / sheet.shape[1])
        sheet = cv2.resize(sheet, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        cv2.imwrite(str(PANEL_DIR / f"{bid}.png"), sheet)

        print(f"{bid:5}{stats['units']:>6}{stats['model_area_sqm']:>8.0f}"
              f"{stats['footprint_iou_2015']:>7.2f}{stats['model_on_2015_building_pct']:>8.0f}%"
              f"{stats['units_height_agree']:>6}/{stats['units']:<2}{stats['worst_height_diff_m']:>+7.1f}")

    with open(RESULTS_JSON, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\npanels -> {PANEL_DIR}")
    print(f"measurements -> {RESULTS_JSON}")


if __name__ == "__main__":
    main()
