"""
Roof extraction from Stadt Wien orthophoto + height model (tile 35_4).

Pipeline per building:
  1. crop matching RGB / height patches by world coordinates
  2. SAM 2 point prompt -> roof mask
  3. slope + 2D/3D area from the height model
  4. mask -> geospatial polygon
  5. write GeoJSON + PNG overlays into output/

NOTE ON THE HEIGHT MODEL
------------------------
Use the DOM (Digitales Oberflächenmodell = surface incl. buildings), not the
DGM (Digitales Geländemodell = bare earth). The DGM has no buildings in it at
all, so every slope / pitch / 3D area derived from it is meaningless -- the
pipeline guards against that via `height_model_relief_m` and
`geometry_confidence`, which collapse to ~0 on a terrain model.

input/35_4_dom.tif is a 0.5 m *normalised* height model (metres above ground,
median ~16.6 m over this tile), so heights are storey heights, not sea level.
Gradients are unaffected by that offset.
"""

import json
from pathlib import Path

import cv2
import numpy as np
import rasterio
import torch
from rasterio.enums import Resampling
from rasterio.features import shapes
from rasterio.windows import Window
from shapely.geometry import Polygon, mapping, shape
from shapely.ops import unary_union
from sam2.build_sam import build_sam2
from sam2.sam2_image_predictor import SAM2ImagePredictor

# ==========================================
# 0. CONFIGURATION
# ==========================================
ROOT = Path(__file__).resolve().parents[1]

RGB_PATH = ROOT / "input" / "35_4_op_2025.jpg"      # 0.15 m orthophoto (2025)
HEIGHT_PATH = ROOT / "input" / "35_4_dom.tif"       # 0.5 m surface model (see note above)
OUTPUT_DIR = ROOT / "output"

SAM2_CHECKPOINT = ROOT / "checkpoints" / "sam2.1_hiera_large.pt"
SAM2_MODEL_CFG = "configs/sam2.1/sam2.1_hiera_l.yaml"

# Tile CRS: MGI / Austria GK East (Nord-5Mio). The JPG carries only a world
# file (.jgw) so rasterio reports crs=None for it -- state it explicitly.
CRS = "EPSG:31256"

WINDOW_M = 60.0          # analysis window edge length in metres
SIMPLIFY_TOL_M = 0.25    # polygon generalisation tolerance
MIN_PART_AREA_SQM = 8.0  # drop mask specks below this when building the polygon

# Plausibility envelope for a single roof, used to pick among SAM's candidates.
MIN_ROOF_SQM = 40.0
MAX_ROOF_SQM = 1800.0

# Plausible normalised-height range; anything outside is a nodata sentinel or a
# laser/matching spike (this DOM holds a few, from -168 m to +250 m).
HEIGHT_MIN_M = -5.0
HEIGHT_MAX_M = 150.0
# Wall pixels at roof edges reach ~90 deg, where 1/cos(slope) diverges.
MAX_SLOPE_DEG = 80.0
# The mask outline runs along the eaves, where the DOM drops a full building
# height. Height statistics are taken from the mask eroded by this much.
ROOF_INTERIOR_BUFFER_M = 2.0
MAX_BORDER_FRAC = 0.30   # mask covering more of the window border than this has
                         # leaked into the surrounding block

# Target buildings, (easting, northing) in EPSG:31256. A group of 10 roofs in
# the 8th district block bounded by Alser Strasse / Lange Gasse, picked for
# roof-type and material variety (tiled pitched, metal, flat gravel, green).
BUILDINGS = [
    ("B01", (4232.0, 341972.0)),
    ("B02", (4297.0, 341947.0)),
    ("B03", (4310.0, 341958.0)),
    ("B04", (4340.0, 341972.0)),
    ("B05", (4300.0, 341893.0)),
    ("B06", (4245.0, 341887.0)),
    ("B07", (4346.0, 341854.0)),
    ("B08", (4304.0, 341850.0)),
    ("B09", (4352.0, 341874.0)),
    ("B10", (4214.0, 341861.0)),
]


# ==========================================
# 1. INITIALIZE SAM 2 MODEL
# ==========================================
def load_predictor():
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Loading SAM 2 on {device}...")
    if not SAM2_CHECKPOINT.exists():
        raise FileNotFoundError(
            f"SAM 2 checkpoint missing: {SAM2_CHECKPOINT}\n"
            "Download with:\n  curl -L -o checkpoints/sam2.1_hiera_large.pt "
            "https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_large.pt"
        )
    sam2_model = build_sam2(SAM2_MODEL_CFG, str(SAM2_CHECKPOINT), device=device)
    return SAM2ImagePredictor(sam2_model)


# ==========================================
# 2. HELPER: CROP MATCHING RGB & HEIGHT PATCHES
# ==========================================
def crop_building_patch(rgb_src, height_src, target_coords, window_m=WINDOW_M):
    """
    Crops a matching patch from the RGB ortho and the height raster.

    The two rasters have different pixel sizes (0.15 m vs 1.0 m), so the crop is
    defined in *world* coordinates and the height patch is resampled onto the
    RGB pixel grid. Using the same pixel Window on both rasters would sample
    completely different ground areas.

    target_coords: (x, y) in the tile CRS (EPSG:31256)
    """
    target_x, target_y = target_coords

    # World coordinates (metres) -> pixel indices; index() returns (row, col).
    row, col = rgb_src.index(target_x, target_y)

    res_x = abs(rgb_src.transform.a)
    res_y = abs(rgb_src.transform.e)
    win_px = int(round(window_m / res_x))
    half = win_px // 2

    window = Window(col - half, row - half, win_px, win_px)
    # Clip to the raster so we never read outside the tile.
    window = window.intersection(Window(0, 0, rgb_src.width, rgb_src.height))
    if window.width < 10 or window.height < 10:
        raise ValueError(f"Target {target_coords} falls outside tile {RGB_PATH.name}")

    rgb_crop = rgb_src.read([1, 2, 3], window=window)
    rgb_crop = np.transpose(rgb_crop, (1, 2, 0))  # -> HWC
    out_h, out_w = rgb_crop.shape[:2]

    # Exact world bounds of the RGB crop, used to pull the matching height patch.
    crop_bounds = rasterio.windows.bounds(window, rgb_src.transform)
    crop_transform = rasterio.windows.transform(window, rgb_src.transform)

    height_window = rasterio.windows.from_bounds(*crop_bounds, height_src.transform)
    height_crop = height_src.read(
        1,
        window=height_window,
        out_shape=(out_h, out_w),
        resampling=Resampling.bilinear,
        boundless=True,
        fill_value=height_src.nodata if height_src.nodata is not None else -9999.0,
    ).astype(np.float64)

    # The height raster carries a nodata sentinel (-9999) plus sparse spikes;
    # both would produce fake near-vertical gradients. Replace with the patch
    # median so slopes stay finite.
    invalid = ~np.isfinite(height_crop)
    if height_src.nodata is not None:
        invalid |= np.isclose(height_crop, height_src.nodata)
    invalid |= (height_crop < HEIGHT_MIN_M) | (height_crop > HEIGHT_MAX_M)
    if invalid.any():
        height_crop[invalid] = np.median(height_crop[~invalid]) if (~invalid).any() else 0.0

    return rgb_crop, height_crop, crop_transform, (res_x, res_y)


# ==========================================
# 3. HELPER: CALCULATE SLOPE & 3D AREA
# ==========================================
def erode_mask(mask, buffer_m, pixel_size_m):
    """Shrinks a boolean mask inwards by `buffer_m` metres."""
    k = int(round(buffer_m / pixel_size_m))
    if k < 1:
        return mask
    kernel = np.ones((2 * k + 1, 2 * k + 1), np.uint8)
    return cv2.erode(mask.astype(np.uint8), kernel).astype(bool)


def analyze_roof_geometry(height_crop, mask, pixel_res):
    """
    Computes slope angle (pitch) and true 3D surface area for pixels in the mask.
    `height_crop` must be on the same pixel grid as `mask`.
    """
    res_x, res_y = pixel_res

    # Elevation gradients along Y (rows) and X (cols), spacing in metres.
    dz_dy, dz_dx = np.gradient(height_crop, res_y, res_x)

    # theta = arctan(sqrt(dz_dx^2 + dz_dy^2))
    slope_rad = np.arctan(np.hypot(dz_dx, dz_dy))
    slope_deg = np.degrees(slope_rad)

    # The mask boundary follows the eaves, where the DOM falls a whole building
    # height (~25 m here). Those wall pixels read as ~90 deg slope and swamp
    # every statistic -- B01 measures 36 deg over the raw mask and 7 deg over
    # its interior. Take height statistics from the eroded mask only.
    interior = erode_mask(mask, ROOF_INTERIOR_BUFFER_M, res_x)
    if not interior.any():
        interior = mask  # roof too narrow to erode; fall back to the raw mask

    valid_slopes_deg = slope_deg[interior]
    valid_slopes_rad = slope_rad[interior]
    roof_heights = height_crop[interior]

    pixel_area_2d = res_x * res_y
    area_2d = float(np.sum(mask) * pixel_area_2d)
    # True 3D area = 2D area * mean(1 / cos(slope)). Taking the correction
    # factor from the interior and applying it to the full footprint keeps the
    # eaves out of it; the slope is capped because 1/cos diverges at 90 deg.
    capped = np.minimum(valid_slopes_rad, np.radians(MAX_SLOPE_DEG))
    area_3d = float(area_2d * np.mean(1.0 / np.cos(capped))) if capped.size else area_2d

    mean_pitch = float(np.mean(valid_slopes_deg)) if valid_slopes_deg.size else 0.0
    max_pitch = float(np.max(valid_slopes_deg)) if valid_slopes_deg.size else 0.0

    # Vertical extent of the height model across the roof interior. A real DOM
    # shows metres of relief (ridge to eaves, dormers, plant); a bare-earth DGM
    # shows almost none. Used as the height-model sanity check.
    relief = float(np.ptp(roof_heights)) if roof_heights.size else 0.0

    if mean_pitch < 5.0:
        roof_type = "flat"
    elif mean_pitch < 20.0:
        roof_type = "low_pitch / shed"
    else:
        roof_type = "pitched / gable / hipped"

    # Height model carries no building signal -> slope/3D area are unusable.
    geometry_confidence = 0.75 if relief >= 1.5 else 0.05

    return {
        "area_2d_sqm": round(area_2d, 2),
        "area_3d_sqm": round(area_3d, 2),
        "mean_pitch_deg": round(mean_pitch, 2),
        "max_pitch_deg": round(max_pitch, 2),
        "height_model_relief_m": round(relief, 2),
        "roof_type": roof_type,
        "geometry_confidence": geometry_confidence,
    }


# ==========================================
# 4. HELPER: PICK THE ROOF-LEVEL MASK
# ==========================================
def select_roof_mask(masks, scores, pixel_res):
    """
    Picks the roof-level mask out of SAM 2's three candidates.

    SAM 2 returns three *nested* proposals (sub-part / part / whole object) and
    its predicted-IoU score ranks confidence, NOT object completeness -- taking
    argmax(scores) systematically returns rooftop fixtures instead of roofs.
    Measured on this tile: B05's correct 760 m2 roof scored 0.03 while an 11 m2
    rooftop unit on the same roof scored 0.75; same failure on B01/B08/B09.

    Rule: among candidates that look like a single roof (plausible area, not
    leaking across the window border into the neighbouring block) take the
    largest. Falls back to argmax(scores) if none qualify.

    Returns (index, diagnostics per candidate).
    """
    res_x, res_y = pixel_res
    pixel_area = res_x * res_y
    diagnostics = []

    for i, m in enumerate(masks):
        m = m.astype(bool)
        area = float(m.sum() * pixel_area)
        border = np.concatenate([m[0, :], m[-1, :], m[:, 0], m[:, -1]])
        border_frac = float(border.mean())
        eligible = (
            MIN_ROOF_SQM <= area <= MAX_ROOF_SQM and border_frac <= MAX_BORDER_FRAC
        )
        diagnostics.append({
            "index": i,
            "sam_score": round(float(scores[i]), 3),
            "area_sqm": round(area, 1),
            "border_frac": round(border_frac, 3),
            "eligible": eligible,
        })

    eligible = [d for d in diagnostics if d["eligible"]]
    if eligible:
        best = max(eligible, key=lambda d: d["area_sqm"])["index"]
    else:
        best = int(np.argmax(scores))
    return best, diagnostics


# ==========================================
# 5. HELPER: MASK -> GEOSPATIAL POLYGON
# ==========================================
def mask_to_polygon(roof_mask, crop_transform):
    """
    Vectorises the roof mask into a single georeferenced polygon.

    rasterio.features.shapes yields one geometry per connected component;
    they have to be merged with unary_union -- Polygon(list_of_polygons) is
    not a valid construction.
    """
    mask_uint8 = roof_mask.astype(np.uint8)
    parts = [
        shape(geom)
        for geom, val in shapes(mask_uint8, mask=roof_mask, transform=crop_transform)
        if val == 1
    ]
    parts = [p for p in parts if p.area >= MIN_PART_AREA_SQM]
    if not parts:
        return None

    merged = unary_union(parts)
    # Keep the largest component as the roof outline.
    if merged.geom_type == "MultiPolygon":
        merged = max(merged.geoms, key=lambda p: p.area)
    if not isinstance(merged, Polygon):
        return None

    # The raw mask outline is a pixel staircase; generalise it to a usable outline.
    simplified = merged.simplify(SIMPLIFY_TOL_M, preserve_topology=True)
    return simplified if not simplified.is_empty else merged


# ==========================================
# 6. MAIN EXTRACTION PIPELINE
# ==========================================
def process_building(predictor, rgb_src, height_src, building_id, target_coords):
    print(f"\nProcessing {building_id} at {target_coords}")

    # Step 1: matching RGB and height patches
    rgb_crop, height_crop, crop_transform, (res_x, res_y) = crop_building_patch(
        rgb_src, height_src, target_coords
    )

    # Step 2: SAM 2 roof mask from a point prompt at the crop centre
    predictor.set_image(rgb_crop)
    center_pt = np.array([[rgb_crop.shape[1] // 2, rgb_crop.shape[0] // 2]])
    point_labels = np.array([1])  # 1 = foreground

    masks, scores, _ = predictor.predict(
        point_coords=center_pt,
        point_labels=point_labels,
        multimask_output=True,
    )

    best_idx, mask_diagnostics = select_roof_mask(masks, scores, (res_x, res_y))
    roof_mask = masks[best_idx].astype(bool)
    mask_confidence = float(scores[best_idx])

    # Step 3: slope and 3D surface area
    metrics = analyze_roof_geometry(height_crop, roof_mask, (res_x, res_y))

    # Step 4: mask -> vector polygon
    polygon = mask_to_polygon(roof_mask, crop_transform)

    print("--- ROOF EXTRACTION RESULTS ---")
    print(f"Mask candidates:    {mask_diagnostics} -> #{best_idx}")
    print(f"Mask confidence:    {mask_confidence:.3f} (SAM 2 predicted IoU)")
    print(f"2D Surface Area:    {metrics['area_2d_sqm']} m²")
    print(f"3D Surface Area:    {metrics['area_3d_sqm']} m²")
    print(f"Mean Pitch/Slope:   {metrics['mean_pitch_deg']}°")
    print(f"Classified Type:    {metrics['roof_type']}")
    print(f"Height relief:      {metrics['height_model_relief_m']} m "
          f"(geometry confidence {metrics['geometry_confidence']})")
    if polygon is not None:
        print(f"Geospatial Polygon: {polygon.geom_type} with "
              f"{len(polygon.exterior.coords)} vertices, {polygon.area:.1f} m²")
    else:
        print("Geospatial Polygon: none")

    return {
        "building_id": building_id,
        "seed_coords": list(target_coords),
        "mask_confidence": round(mask_confidence, 3),
        "mask_candidates": mask_diagnostics,
        "selected_candidate": best_idx,
        "metrics": metrics,
        "polygon": polygon,
        "mask": roof_mask,
        "rgb_crop": rgb_crop,
        "crop_transform": crop_transform,
    }


# ==========================================
# 7. VISUAL OUTPUT
# ==========================================
def draw_polygon(canvas, polygon, transform, color, thickness=2, fill_alpha=0.0):
    """Draws a world-coordinate polygon onto an image using its affine transform."""
    inv = ~transform
    pts = np.array([inv * (x, y) for x, y in polygon.exterior.coords], dtype=np.int32)
    if fill_alpha > 0:
        overlay = canvas.copy()
        cv2.fillPoly(overlay, [pts], color)
        cv2.addWeighted(overlay, fill_alpha, canvas, 1 - fill_alpha, 0, canvas)
    cv2.polylines(canvas, [pts], isClosed=True, color=color, thickness=thickness)
    return pts


def write_building_overlay(result, path):
    """Per-building crop with the extracted outline and its attributes."""
    img = cv2.cvtColor(result["rgb_crop"], cv2.COLOR_RGB2BGR)
    img = np.ascontiguousarray(img)
    if result["polygon"] is not None:
        draw_polygon(img, result["polygon"], result["crop_transform"],
                     (0, 255, 255), thickness=2, fill_alpha=0.20)
    h, w = img.shape[:2]
    cv2.drawMarker(img, (w // 2, h // 2), (0, 0, 255), cv2.MARKER_CROSS, 18, 2)

    m = result["metrics"]
    lines = [
        f"{result['building_id']}  SAM IoU {result['mask_confidence']:.2f}",
        f"area 2D {m['area_2d_sqm']:.0f} m2 | 3D {m['area_3d_sqm']:.0f} m2",
        f"pitch {m['mean_pitch_deg']:.1f} deg -> {m['roof_type']}",
        f"relief {m['height_model_relief_m']:.1f} m (geom conf {m['geometry_confidence']})",
    ]
    cv2.rectangle(img, (0, 0), (w, 18 + 20 * len(lines)), (0, 0, 0), -1)
    for i, line in enumerate(lines):
        cv2.putText(img, line, (8, 20 + 20 * i), cv2.FONT_HERSHEY_SIMPLEX,
                    0.45, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.imwrite(str(path), img)


def write_context_overlay(rgb_src, results, path, scale=0.5, pad_m=40.0):
    """
    All roofs drawn on one orthophoto extract, plus a matching world file so the
    PNG can be dropped straight onto the tile in QGIS.
    """
    polys = [r["polygon"] for r in results if r["polygon"] is not None]
    if not polys:
        return
    minx = min(p.bounds[0] for p in polys) - pad_m
    miny = min(p.bounds[1] for p in polys) - pad_m
    maxx = max(p.bounds[2] for p in polys) + pad_m
    maxy = max(p.bounds[3] for p in polys) + pad_m

    window = rasterio.windows.from_bounds(minx, miny, maxx, maxy, rgb_src.transform)
    window = window.round_lengths().round_offsets()
    window = window.intersection(Window(0, 0, rgb_src.width, rgb_src.height))

    out_h = int(window.height * scale)
    out_w = int(window.width * scale)
    rgb = rgb_src.read([1, 2, 3], window=window, out_shape=(3, out_h, out_w))
    img = np.ascontiguousarray(cv2.cvtColor(np.transpose(rgb, (1, 2, 0)), cv2.COLOR_RGB2BGR))

    transform = rasterio.windows.transform(window, rgb_src.transform) * rasterio.Affine.scale(
        window.width / out_w, window.height / out_h
    )

    for r in results:
        if r["polygon"] is None:
            continue
        pts = draw_polygon(img, r["polygon"], transform, (0, 255, 255), thickness=2, fill_alpha=0.15)
        cx, cy = pts[:, 0].mean(), pts[:, 1].mean()
        label = f"{r['building_id']} {r['metrics']['area_2d_sqm']:.0f}m2"
        cv2.putText(img, label, (int(cx) - 40, int(cy)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.5, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(img, label, (int(cx) - 40, int(cy)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.5, (0, 255, 255), 1, cv2.LINE_AA)

    cv2.imwrite(str(path), img)
    # World file (.pgw) so the overlay is georeferenced.
    with open(path.with_suffix(".pgw"), "w") as f:
        f.write(f"{transform.a}\n{transform.d}\n{transform.b}\n{transform.e}\n"
                f"{transform.c + transform.a / 2}\n{transform.f + transform.e / 2}\n")


def write_geojson(results, path):
    features = []
    for r in results:
        if r["polygon"] is None:
            continue
        props = {
            "building_id": r["building_id"],
            "mask_confidence": r["mask_confidence"],
            "polygon_area_sqm": round(r["polygon"].area, 2),
            "n_vertices": len(r["polygon"].exterior.coords),
            **r["metrics"],
        }
        features.append({"type": "Feature", "properties": props,
                         "geometry": mapping(r["polygon"])})
    fc = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": f"urn:ogc:def:crs:{CRS.replace(':', '::')}"}},
        "features": features,
    }
    with open(path, "w") as f:
        json.dump(fc, f, indent=2)


# ==========================================
# EXECUTION
# ==========================================
def main():
    OUTPUT_DIR.mkdir(exist_ok=True)
    buildings_dir = OUTPUT_DIR / "buildings"
    buildings_dir.mkdir(exist_ok=True)

    predictor = load_predictor()

    results = []
    with rasterio.open(RGB_PATH) as rgb_src, rasterio.open(HEIGHT_PATH) as height_src:
        for building_id, coords in BUILDINGS:
            try:
                r = process_building(predictor, rgb_src, height_src, building_id, coords)
            except Exception as exc:  # keep the batch going
                print(f"  !! {building_id} failed: {exc}")
                continue
            write_building_overlay(r, buildings_dir / f"{building_id}.png")
            results.append(r)

        write_context_overlay(rgb_src, results, OUTPUT_DIR / "roofs_overlay.png")

    write_geojson(results, OUTPUT_DIR / "roofs.geojson")
    with open(OUTPUT_DIR / "roofs.json", "w") as f:
        json.dump(
            [{k: v for k, v in r.items()
              if k not in ("polygon", "mask", "rgb_crop", "crop_transform")}
             for r in results],
            f, indent=2,
        )

    print(f"\n=== {len(results)}/{len(BUILDINGS)} buildings written to {OUTPUT_DIR} ===")


if __name__ == "__main__":
    main()
