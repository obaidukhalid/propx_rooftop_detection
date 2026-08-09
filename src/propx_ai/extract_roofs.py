"""
Main extraction for the nine buildings B03-B11 of tile 110074.

Sources, and what each is trusted for:
  city model (LOD2, ~2015)  roof outline, roof area, roof type, slope, aspect
  nDSM = DOM - DGM (~2015)  independent check on all of the above; structures
  orthophoto (2025)         surface material, solar panels

Writes output/110074/: attribute sheets into attributes/, per-building records
into json/, plus the combined JSON/GeoJSON and roofs_overlay_110074.png.
"""

import json

import cv2
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.windows import from_bounds
from shapely.geometry import mapping
from shapely.ops import unary_union

from . import confidence as conf
from .buildings import (CITY_MODEL, DGM, DOM, EXCLUDED, ORTHO, ROOT,
                        load_markings, match_units_to_markings, model_outline,
                        significant_units)
from .citygml import load_building_units
from .ndsm import read_ndsm
from .roof_attributes import MATERIALS, classify_materials, find_superstructures

OUT_DIR = ROOT / "output" / "110074"
JSON_DIR = OUT_DIR / "json"              # one record per building
ATTR_DIR = OUT_DIR / "attributes"        # per-building attribute sheets
OVERVIEW = OUT_DIR / "roofs_overlay_110074.png"
CRS = "EPSG:31256"

# --- shape of the published record ------------------------------------------
# The pipeline computes more than it publishes. These two lists are the whole
# difference between what `process()` returns and what lands in the JSON, so the
# published shape is stated here rather than buried in `as_record()`.
#
# Dropped from `roof`: the orientation family (every one of these is null on all
# nine buildings, because no roof here has a single aspect -- a hipped roof's
# faces cancel), the derived-type explanation, and the shadow share, which is
# already published verbatim as evidence.roof_share_in_shadow.
ROOF_FIELDS_DROPPED = (
    "type_basis",
    "orientation", "orientation_basis",
    "orientation_deg_model", "orientation_deg_ndsm", "face_orientations",
    "material_shadow_share",
)
# Published confidences. `slope`, `orientation`, `solar_panels` and
# `other_structures` are still computed and still printed by the run -- they are
# simply not part of the record.
CONFIDENCE_PUBLISHED = ("outline", "area", "type", "material")

# Written last so the readable attributes are not buried under coordinate lists.
POLYGON_FIELDS = ("polygon_epsg31256", "polygon_wgs84_lonlat")

INTERIOR_BUFFER_M = 1.0    # keep the eaves out of every measurement
MAX_SLOPE_DEG = 80.0
BUILDING_H_M = 2.5
COMPLEX_MIN_FACES = 6      # a roof with this many faces and several aspects
COMPLEX_MIN_ASPECTS = 4    # ... is complex regardless of its model label
ALIGN_SEARCH_M = 5.0       # small: these slabs repeat, a wide search finds a neighbour
LARGE_ARRAY_SQM = 20.0     # a real solar array, as opposed to a speck
FLAT_PITCH_DEG = 5.0       # below this a face has no meaningful orientation

MATERIAL_COLORS = {        # BGR, for the classification sheet
    "solar": (200, 60, 20), "green": (60, 180, 60), "tiled": (40, 90, 220),
    "glass": (240, 240, 240), "metal": (200, 190, 120),
    "gravel_flat": (150, 150, 150), "shadow": (90, 0, 90), "unknown": (60, 60, 60),
}

_TO_WGS84 = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)


def polygons_of(geom):
    """A roof outline may be several detached parts; always iterate over parts."""
    return list(geom.geoms) if geom.geom_type == "MultiPolygon" else [geom]


def erode(mask, metres, pixel_size):
    k = int(round(metres / pixel_size))
    if k < 1:
        return mask
    out = cv2.erode(mask.astype(np.uint8), np.ones((2 * k + 1, 2 * k + 1), np.uint8)).astype(bool)
    return out if out.any() else mask


def read_patch(path, bounds, out_shape=None, bands=(1, 2, 3)):
    with rasterio.open(path) as src:
        window = from_bounds(*bounds, src.transform).round_lengths().round_offsets()
        window = window.intersection(rasterio.windows.Window(0, 0, src.width, src.height))
        kwargs = {"window": window}
        if out_shape:
            kwargs["out_shape"] = (len(bands),) + out_shape
        data = src.read(list(bands), **kwargs)
        transform = rasterio.windows.transform(window, src.transform)
        if out_shape:
            transform = transform * rasterio.Affine.scale(
                window.width / out_shape[1], window.height / out_shape[0])
    return np.transpose(data, (1, 2, 0)), transform


def face_orientations(units):
    """Share of roof area facing each compass sector -- what a gable or hipped
    roof has instead of one orientation."""
    buckets, total = {}, 0.0
    for unit in units:
        for surface in unit.roof_surfaces:
            if surface.orientation_deg is None or surface.orientation_deg < 0:
                continue
            name = conf.compass_name(surface.orientation_deg)
            buckets[name] = buckets.get(name, 0.0) + surface.polygon.area
            total += surface.polygon.area
    if not total:
        return {}
    return {k: round(v / total, 3)
            for k, v in sorted(buckets.items(), key=lambda kv: -kv[1])}


def roof_type_of(units):
    """
    Maps the model's roof types onto flat / pitched / hipped / complex.

    The model gives one type per building unit and has no 'complex' value, so
    complexity is derived: a building whose units disagree, or which has many
    faces pointing many different ways, is complex.
    """
    types = {u.roof_type for u in units}
    faces = sum(u.n_roof_faces for u in units)
    aspects = {round(r.orientation_deg / 45.0) for u in units for r in u.roof_surfaces
               if r.orientation_deg is not None and r.orientation_deg >= 0}
    agree = len(types - {"other"}) <= 1

    if not agree:
        return "complex", "model units disagree: " + "+".join(sorted(types)), agree
    if faces >= COMPLEX_MIN_FACES and len(aspects) >= COMPLEX_MIN_ASPECTS:
        return "complex", f"{faces} roof faces across {len(aspects)} aspects", agree
    single = (types - {"other"}).pop() if types - {"other"} else "other"
    if single == "shed":
        return "pitched", "model: shed (Pultdach)", agree
    return single, f"model: {single}", agree


def measure_from_ndsm(units, ndsm, transform, pixel_size):
    """Slope, aspect and the 3D-area factor, measured off the nDSM per roof face."""
    dy, dx = np.gradient(ndsm, pixel_size, pixel_size)
    slope = np.degrees(np.arctan(np.hypot(dx, dy)))
    aspect = np.degrees(np.arctan2(-dx, dy)) % 360.0

    pitches, factors, aspects, weights = [], [], [], []
    for unit in units:
        for surface in unit.roof_surfaces:
            if surface.polygon.area < 15:
                continue
            m = rasterize([(surface.polygon, 1)], out_shape=ndsm.shape,
                          transform=transform, dtype="uint8").astype(bool)
            interior = erode(m, INTERIOR_BUFFER_M, pixel_size)
            if interior.sum() < 8:
                continue
            face_pitch = float(np.median(slope[interior]))
            pitches.append(face_pitch)
            capped = np.radians(np.minimum(slope[interior], MAX_SLOPE_DEG))
            factors.append(float(np.mean(1.0 / np.cos(capped))))
            if face_pitch > FLAT_PITCH_DEG:
                aspects.append(conf.dominant_bearing(list(aspect[interior].ravel())))
                weights.append(surface.polygon.area)
    return {
        "pitch": float(np.median(pitches)) if pitches else None,
        "area_factor": float(np.mean(factors)) if factors else 1.0,
        "aspect": conf.dominant_bearing(aspects, weights) if aspects else None,
    }


def measure_alignment(units, bounds):
    """
    How far the model outline has to slide to sit on the roof edges visible in
    the 2025 photo -- the evidence behind the outline confidence.

    The search radius is deliberately small: these slabs repeat, and a wide
    search happily locks onto the identical building next door.
    """
    rgb, transform = read_patch(ORTHO, bounds)
    px = abs(transform.a)
    gray = cv2.GaussianBlur(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32), (0, 0), 1.5)
    grad = np.hypot(cv2.Sobel(gray, cv2.CV_32F, 1, 0, 3), cv2.Sobel(gray, cv2.CV_32F, 0, 1, 3))
    grad /= grad.max() or 1.0

    ring = np.zeros(grad.shape, np.float32)
    inv = ~transform
    for unit in units:
        for poly in polygons_of(unit.roof_outline):
            pts = np.array([inv * (x, y) for x, y in poly.exterior.coords], np.int32)
            cv2.polylines(ring, [pts], True, 1.0, 3)

    reach = int(ALIGN_SEARCH_M / px)
    best, shift = -1.0, (0.0, 0.0)
    for dy in range(-reach, reach + 1, 2):
        for dx in range(-reach, reach + 1, 2):
            score = float((grad * np.roll(np.roll(ring, dy, 0), dx, 1)).sum())
            if score > best:
                best, shift = score, (dx * px, dy * px)
    return float(np.hypot(*shift))


def solar_patch_stats(solar_mask, pixel_size):
    """Share of detected panel area sitting in patches big enough to be arrays."""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(solar_mask.astype(np.uint8), 8)
    areas = [stats[i, cv2.CC_STAT_AREA] * pixel_size ** 2 for i in range(1, n)]
    total = sum(areas)
    if not total:
        return 0.0
    return float(sum(a for a in areas if a >= LARGE_ARRAY_SQM) / total)


def unit_heights_agree(units, ndsm, transform, pixel_size):
    for unit in units:
        if not (unit.height_roof and unit.height_ground):
            continue
        m = rasterize([(unit.roof_outline, 1)], out_shape=ndsm.shape,
                      transform=transform, dtype="uint8").astype(bool)
        interior = erode(m, 1.0, pixel_size)
        if not interior.any():
            continue
        measured = float(np.median(ndsm[interior]))
        if abs(measured - (unit.height_roof - unit.height_ground)) > 3.0:
            return False
    return True


def process(bid, units):
    outline = model_outline(units)
    bounds = tuple(np.array(outline.bounds) + np.array([-6, -6, 6, 6]))

    # ---------------- geometry: model, checked against the nDSM
    ndsm, _, nd_transform, nd_px = read_ndsm(DOM, DGM, bounds)
    measured = measure_from_ndsm(units, ndsm, nd_transform, nd_px)

    model_pitches = [90.0 - r.pitch_deg for u in units for r in u.roof_surfaces
                     if r.pitch_deg is not None]
    pitch_model = float(np.median(model_pitches)) if model_pitches else None
    model_aspect = conf.dominant_bearing(
        [r.orientation_deg for u in units for r in u.roof_surfaces],
        [r.polygon.area for u in units for r in u.roof_surfaces])

    area_plan = float(outline.area)
    area_3d_model = sum(r.area_3d or 0.0 for u in units for r in u.roof_surfaces) or None
    area_3d_ndsm = area_plan * measured["area_factor"]
    rtype, rtype_reason, types_agree = roof_type_of(units)
    is_flat = rtype == "flat"

    nd_mask = rasterize([(outline, 1)], out_shape=ndsm.shape,
                        transform=nd_transform, dtype="uint8").astype(bool)
    on_building = float(np.logical_and(nd_mask, ndsm > BUILDING_H_M).sum() / max(1, nd_mask.sum()))
    shift_m = measure_alignment(units, bounds)
    heights_agree = unit_heights_agree(units, ndsm, nd_transform, nd_px)

    # ---------------- material and solar: 2025 photo
    rgb, rgb_transform = read_patch(ORTHO, bounds)
    px = abs(rgb_transform.a)
    roof_mask = rasterize([(outline, 1)], out_shape=rgb.shape[:2],
                          transform=rgb_transform, dtype="uint8").astype(bool)
    roof_interior = erode(roof_mask, INTERIOR_BUFFER_M, px)
    labels, shares, shadow_share = classify_materials(rgb, roof_interior, px)
    solar_mask = (labels == MATERIALS.index("solar")) & roof_interior
    solar_area = float(solar_mask.sum()) * px * px
    solar_share = solar_area / area_plan if area_plan else 0.0
    large_frac = solar_patch_stats(solar_mask, px)

    # ---------------- rooftop structures: 2015 nDSM
    nd_interior = erode(nd_mask, INTERIOR_BUFFER_M, nd_px)
    structures_mask, structures = find_superstructures(ndsm, nd_interior, nd_px)

    # ---------------- confidence, every score computed from the above
    c_outline = conf.outline_confidence(on_building, shift_m)
    c_slope = conf.pitch_confidence(pitch_model, measured["pitch"])
    c_orientation = conf.orientation_confidence(model_aspect, measured["aspect"], is_flat)
    scores = {
        "outline": round(c_outline, 2),
        "area": round(conf.area_confidence(c_outline, area_3d_model, area_3d_ndsm), 2),
        "type": round(conf.roof_type_confidence(types_agree, c_slope), 2),
        "slope": round(c_slope, 2),
        "orientation": round(c_orientation, 2) if c_orientation is not None else None,
        "material": round(conf.material_confidence(shares, shadow_share), 2),
        "solar_panels": round(conf.solar_confidence(solar_share, large_frac, shadow_share), 2),
        "other_structures": round(conf.structures_confidence(heights_agree), 2),
    }

    return {
        "building_id": bid,
        "outline": outline,
        "sources_used": {
            "outline_area_type_slope_orientation": "CityGML LOD2 (110074.gml, ~2015)",
            "geometry_check_and_structures": "nDSM = 46_3_dom.tif - 46_3_dgm.tif (~2015)",
            "material_and_solar_panels": "46_3_op_2025.jpg orthophoto (2025, 0.15 m)",
        },
        "roof": {
            "area_plan_m2": round(area_plan, 1),
            "area_3d_model_m2": round(area_3d_model, 1) if area_3d_model else None,
            "area_3d_ndsm_m2": round(area_3d_ndsm, 1),
            "type": rtype,
            "type_basis": rtype_reason,
            "slope_deg_model": round(pitch_model, 1) if pitch_model is not None else None,
            "slope_deg_ndsm": round(measured["pitch"], 1) if measured["pitch"] is not None else None,
            "orientation_deg_model": round(model_aspect, 1) if model_aspect is not None else None,
            "orientation_deg_ndsm": round(measured["aspect"], 1) if measured["aspect"] is not None else None,
            "orientation": None if is_flat else conf.compass_name(
                measured["aspect"] if measured["aspect"] is not None else model_aspect),
            "orientation_basis": ("flat roof - no orientation" if is_flat
                                  else "single aspect" if model_aspect is not None
                                  else "opposing faces - see face_orientations"),
            "face_orientations": face_orientations(units),
            "material": shares,
            "material_dominant": next(iter(shares), None),
            "material_shadow_share": shadow_share,
            "height_above_ground_m": round(float(np.median(
                [u.height_roof - u.height_ground for u in units
                 if u.height_roof and u.height_ground] or [0])), 1),
            "n_model_units": len(units),
            "n_roof_faces": sum(u.n_roof_faces for u in units),
        },
        "solar_panels": {
            "area_m2": round(solar_area, 1),
            "share_of_roof": round(solar_share, 3),
            "share_in_large_arrays": round(large_frac, 2),
        },
        "other_structures": {
            "count": len(structures),
            "total_area_m2": round(sum(s["area_sqm"] for s in structures), 1),
            "items": structures[:8],
            "source_vintage": "2015 nDSM; anything built since is not visible",
        },
        "evidence": {
            "model_outline_on_2015_building": round(on_building, 3),
            "outline_shift_vs_2025_photo_m": round(shift_m, 1),
            "slope_sources_agree": bool(pitch_model is not None
                                        and measured["pitch"] is not None
                                        and abs(pitch_model - measured["pitch"]) <= 8.0),
            "unit_heights_agree_with_ndsm": bool(heights_agree),
            "solar_share_in_large_arrays": round(large_frac, 2),
            "roof_share_in_shadow": shadow_share,
        },
        "confidence": scores,
        "_render": (rgb, rgb_transform, roof_interior, labels, structures_mask),
    }


def write_sheet(result, path):
    rgb, transform, mask, labels, struct_mask = result["_render"]
    photo = np.ascontiguousarray(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))

    material = photo.copy()
    for i, name in enumerate(MATERIALS):
        sel = (labels == i) & mask
        if sel.any():
            material[sel] = MATERIAL_COLORS[name]
    material = cv2.addWeighted(material, 0.65, photo, 0.35, 0)

    struct = photo.copy()
    resized = cv2.resize(struct_mask.astype(np.uint8), (photo.shape[1], photo.shape[0]),
                         interpolation=cv2.INTER_NEAREST).astype(bool)
    struct[resized] = (0, 0, 255)
    struct = cv2.addWeighted(struct, 0.6, photo, 0.4, 0)

    inv = ~transform
    rings = [np.array([inv * (x, y) for x, y in p.exterior.coords], np.int32)
             for p in polygons_of(result["outline"])]
    for canvas in (photo, material, struct):
        cv2.polylines(canvas, rings, True, (0, 255, 255), 2, cv2.LINE_AA)

    roof = result["roof"]
    titles = [
        f"{result['building_id']}  {roof['type']}  {roof['area_plan_m2']:.0f} m2 plan",
        "material: " + ", ".join(f"{k} {v:.0%}" for k, v in roof["material"].items()),
        f"structures: {result['other_structures']['count']} (2015 nDSM)",
    ]
    for canvas, title in zip((photo, material, struct), titles):
        cv2.putText(canvas, title, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(canvas, title, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)

    sheet = np.hstack([photo, material, struct])
    scale = min(1.0, 1800 / sheet.shape[1])
    if scale < 1.0:
        sheet = cv2.resize(sheet, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(path), sheet)


def write_overview(results, path):
    everything = unary_union([r["outline"] for r in results])
    minx, miny, maxx, maxy = everything.bounds
    minx, miny, maxx, maxy = minx - 25, miny - 25, maxx + 25, maxy + 25

    width = 1800
    height = int(width * (maxy - miny) / (maxx - minx))
    rgb, _ = read_patch(ORTHO, (minx, miny, maxx, maxy), out_shape=(height, width))
    img = np.ascontiguousarray(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    transform = rasterio.Affine((maxx - minx) / width, 0, minx, 0, -(maxy - miny) / height, maxy)
    inv = ~transform

    for r in results:
        rings = [np.array([inv * (x, y) for x, y in p.exterior.coords], np.int32)
                 for p in polygons_of(r["outline"])]
        overlay = img.copy()
        cv2.fillPoly(overlay, rings, (0, 255, 255))
        cv2.addWeighted(overlay, 0.18, img, 0.82, 0, img)
        cv2.polylines(img, rings, True, (0, 255, 255), 2, cv2.LINE_AA)

        centre = np.vstack(rings)
        cx, cy = centre[:, 0].mean(), centre[:, 1].mean()
        roof = r["roof"]
        lines = [f"{r['building_id']}  {roof['type']}",
                 f"{roof['area_plan_m2']:.0f} m2  {roof['slope_deg_ndsm']:.0f}deg",
                 f"{roof['material_dominant']}  conf {r['confidence']['material']:.2f}"]
        for i, line in enumerate(lines):
            pos = (int(cx) - 58, int(cy) - 14 + 17 * i)
            cv2.putText(img, line, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(img, line, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 255), 1, cv2.LINE_AA)

    cv2.imwrite(str(path), img)


def as_record(result):
    """
    The published per-building record.

    Trimmed against `process()` per ROOF_FIELDS_DROPPED / CONFIDENCE_PUBLISHED,
    with the polygons written last. The confidence dict is rebuilt rather than
    filtered in place: `result["confidence"]` is the same object the run prints
    afterwards, so mutating it here would empty the console table.
    """
    rings_xy, rings_lonlat = [], []
    for poly in polygons_of(result["outline"]):
        xy = [[round(x, 3), round(y, 3)] for x, y in poly.exterior.coords]
        rings_xy.append(xy)
        rings_lonlat.append([[round(v, 7) for v in _TO_WGS84.transform(x, y)] for x, y in xy])
    return {
        "building_id": result["building_id"],
        "source_used": result["sources_used"],
        "crs": CRS,
        "roof": {k: v for k, v in result["roof"].items()
                 if k not in ROOF_FIELDS_DROPPED},
        "solar_panels": result["solar_panels"],
        "other_structures": result["other_structures"],
        "evidence": result["evidence"],
        "confidence": {k: result["confidence"][k] for k in CONFIDENCE_PUBLISHED},
        "polygon_epsg31256": rings_xy,
        "polygon_wgs84_lonlat": rings_lonlat,
    }


def main():
    JSON_DIR.mkdir(parents=True, exist_ok=True)
    ATTR_DIR.mkdir(parents=True, exist_ok=True)
    markings = load_markings()
    assigned = match_units_to_markings(load_building_units(CITY_MODEL), markings)

    results, records = [], []
    for bid in sorted(markings):
        if bid in EXCLUDED:
            print(f"{bid}: skipped -- {EXCLUDED[bid]}")
            continue
        units = significant_units(assigned.get(bid, []))
        if not units:
            print(f"{bid}: skipped -- no model units")
            continue
        r = process(bid, units)
        results.append(r)
        record = as_record(r)
        records.append(record)
        write_sheet(r, ATTR_DIR / f"{bid}.png")
        with open(JSON_DIR / f"{bid}.json", "w") as f:
            json.dump(record, f, indent=2)
        c = r["confidence"]
        print(f"{bid}: {r['roof']['type']:8} {r['roof']['area_plan_m2']:7.0f} m2 | conf "
              f"outline {c['outline']:.2f} area {c['area']:.2f} type {c['type']:.2f} "
              f"slope {c['slope']:.2f} orient {str(c['orientation']):>4} "
              f"mat {c['material']:.2f} solar {c['solar_panels']:.2f} "
              f"struct {c['other_structures']:.2f}")

    write_overview(results, OVERVIEW)

    # Combined outputs disabled -- roofs_110074.geojson and roofs_110074.json are
    # no longer written. The per-building records in json/ carry the same data.
    # features = []
    # for record in records:
    #     # The polygons are the feature's `geometry`; repeating them in
    #     # `properties` would double the file for nothing.
    #     props = {k: v for k, v in record.items() if k not in POLYGON_FIELDS}
    #     outline = next(r["outline"] for r in results if r["building_id"] == record["building_id"])
    #     features.append({"type": "Feature", "properties": props, "geometry": mapping(outline)})
    # fc = {"type": "FeatureCollection",
    #       "crs": {"type": "name", "properties": {"name": f"urn:ogc:def:crs:{CRS.replace(':', '::')}"}},
    #       "features": features}
    # with open(OUT_DIR / "roofs_110074.geojson", "w") as f:
    #     json.dump(fc, f, indent=2)
    # with open(OUT_DIR / "roofs_110074.json", "w") as f:
    #     json.dump(records, f, indent=2)

    print(f"\n{len(results)} buildings -> {OUT_DIR}")
    print(f"per-building JSON -> {JSON_DIR}")
    print(f"attribute sheets -> {ATTR_DIR}")
    print(f"overview -> {OVERVIEW}")


if __name__ == "__main__":
    main()
