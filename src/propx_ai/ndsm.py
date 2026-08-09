"""
Normalised Digital Surface Model: nDSM = DOM - DGM.

DOM (surface, 0.5 m) and DGM (terrain, 1.0 m) are both absolute elevations in
Vienna's local height datum, so subtracting them gives height above ground.
The DGM is resampled onto the DOM grid; the DOM's grid is the output grid.
"""

import numpy as np
import rasterio
from rasterio.enums import Resampling

# Plausible elevation range; outside this a value is a nodata sentinel or a
# laser/matching spike, both of which would poison the subtraction.
ELEV_MIN_M = -50.0
ELEV_MAX_M = 400.0


def _clean(array, nodata):
    """Replaces nodata and spikes with the patch median."""
    array = array.astype(np.float64)
    bad = ~np.isfinite(array)
    if nodata is not None:
        bad |= np.isclose(array, nodata)
    bad |= (array < ELEV_MIN_M) | (array > ELEV_MAX_M)
    if bad.any():
        good = ~bad
        array[bad] = np.median(array[good]) if good.any() else 0.0
    return array


def read_ndsm(dom_path, dgm_path, bounds, pad_m=0.0):
    """
    Builds the nDSM for a world-coordinate box.

    Returns (ndsm, dom, transform, pixel_size). The grid is the DOM's own grid,
    snapped to whole pixels so nothing is resampled on the surface side.
    """
    minx, miny, maxx, maxy = bounds
    minx, miny, maxx, maxy = minx - pad_m, miny - pad_m, maxx + pad_m, maxy + pad_m

    with rasterio.open(dom_path) as dom_src:
        window = rasterio.windows.from_bounds(minx, miny, maxx, maxy, dom_src.transform)
        window = window.round_lengths().round_offsets()
        window = window.intersection(
            rasterio.windows.Window(0, 0, dom_src.width, dom_src.height))
        dom = _clean(dom_src.read(1, window=window), dom_src.nodata)
        transform = rasterio.windows.transform(window, dom_src.transform)
        pixel_size = abs(dom_src.transform.a)
        exact_bounds = rasterio.windows.bounds(window, dom_src.transform)

    out_h, out_w = dom.shape
    with rasterio.open(dgm_path) as dgm_src:
        dgm_window = rasterio.windows.from_bounds(*exact_bounds, dgm_src.transform)
        dgm = dgm_src.read(
            1, window=dgm_window, out_shape=(out_h, out_w),
            resampling=Resampling.bilinear, boundless=True,
            fill_value=dgm_src.nodata if dgm_src.nodata is not None else -9999.0,
        )
        dgm = _clean(dgm, dgm_src.nodata)

    return dom - dgm, dom, transform, pixel_size
