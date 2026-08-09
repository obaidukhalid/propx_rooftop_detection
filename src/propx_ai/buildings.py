"""
Ties our 11 marked buildings to the Vienna LOD2 city model, and checks whether
each one's model still describes the building visible in the 2025 orthophoto.

The city model and the DOM/DGM are both from ~2015; the orthophoto is 2025. So
the model and the nDSM agreeing proves nothing about currency -- they can agree
with each other and both describe a demolished building. Currency is judged by
comparing the model outline against the 2025 photo.
"""

import collections
import json
from pathlib import Path

from shapely.geometry import shape
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]

MARKINGS = ROOT / "data" / "buildings_11_markings.geojson"
CITY_MODEL = ROOT / "input" / "110074.gml"
ORTHO = ROOT / "input" / "46_3_op_2025.jpg"
DOM = ROOT / "input" / "46_3_dom.tif"
DGM = ROOT / "input" / "46_3_dgm.tif"
DOM_ZIP = ROOT / "input" / "46_3_dom.zip"

MIN_UNIT_AREA = 25.0     # model units below this are slivers, not roofs
UNIT_OVERLAP = 0.30      # unit is inside a marking
MARK_OVERLAP = 0.50      # marking (a drawn line) lies on a unit

# Buildings whose 2015 data does not describe the building standing in the 2025
# orthophoto. The site was redeveloped: the 2015 model and the 2015 nDSM agree
# with each other on narrow strip blocks, while the 2025 photo shows one large
# perimeter block with a planted courtyard. Nothing in the 2015 data describes
# the current roofs, so these are excluded (see output/110074/age_check/).
EXCLUDED = {
    "B01": "redeveloped after 2015 - 2015 data describes the demolished blocks",
    "B02": "redeveloped after 2015 - 2015 data describes the demolished blocks",
}


def load_markings(path=MARKINGS):
    with open(path) as f:
        fc = json.load(f)
    return {feat["properties"]["building_id"]: shape(feat["geometry"])
            for feat in fc["features"]}


def match_units_to_markings(units, markings):
    """
    Assigns each model unit to at most one marking.

    Two different marking styles have to work: area markings (a box or an
    outline drawn around the building) and line markings (a stroke drawn along
    a roof ridge). An area rule alone misses the lines, so a unit matches if
    either it lies mostly inside the marking or the marking lies mostly on it.
    Nested markings -- B02 sits inside B01's outline -- are resolved by giving
    the unit to the smallest marking that claims it.
    """
    assigned = collections.defaultdict(list)
    for unit in units:
        outline = unit.roof_outline
        if outline is None:
            continue
        claims = []
        for bid, mark in markings.items():
            if not outline.intersects(mark):
                continue
            overlap = outline.intersection(mark).area
            if overlap / outline.area > UNIT_OVERLAP or overlap / mark.area > MARK_OVERLAP:
                claims.append((mark.area, bid))
        if claims:
            assigned[min(claims)[1]].append(unit)
    return assigned


def model_outline(units):
    """Merged plan-view roof outline of a set of model units."""
    parts = [u.roof_outline for u in units if u.roof_outline is not None]
    return unary_union(parts) if parts else None


def significant_units(units):
    return [u for u in units if u.roof_outline is not None
            and u.roof_outline.area >= MIN_UNIT_AREA]
