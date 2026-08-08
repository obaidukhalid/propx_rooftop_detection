"""
Reader for the Vienna CityGML LOD2 model (input/110074/110074.gml).

Extracts one record per building unit (a bldg:Building, or a bldg:BuildingPart
when the building is split into parts), carrying its roof surfaces, roof type
and the survey attributes attached to them.
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from shapely.geometry import Polygon
from shapely.ops import unary_union

BLDG = "{http://www.opengis.net/citygml/building/1.0}"
GML = "{http://www.opengis.net/gml}"
GEN = "{http://www.opengis.net/citygml/generics/1.0}"

# CityGML roof types used by Vienna -> the vocabulary asked for in the task.
ROOF_TYPE_MAP = {
    "FLACHDACH": "flat",
    "PULTDACH": "shed",
    "SATTELDACH": "pitched",
    "WALMDACH": "hipped",
    "TURMDACH": "tower",
    "Sonstiges": "other",
}


@dataclass
class RoofSurface:
    """One planar roof face of a building unit."""
    polygon: Polygon          # footprint of the face, 2D
    z_min: float
    z_max: float
    pitch_deg: float | None   # Dachneigung
    orientation_deg: float | None  # Dachorientierung
    area_3d: float | None     # Flaeche, the surveyed face area


@dataclass
class BuildingUnit:
    gml_id: str
    name: str | None
    roof_type: str            # mapped vocabulary
    roof_type_raw: str
    measured_height: float | None
    height_roof: float | None      # HoeheDach
    height_ground: float | None    # HoeheGrund
    height_eave: float | None      # NiedrigsteTraufeDesGebaeudes
    roof_surfaces: list[RoofSurface] = field(default_factory=list)
    ground_polygon: Polygon | None = None

    @property
    def roof_outline(self) -> Polygon | None:
        """Union of the roof faces -- the roof outline in plan view."""
        polys = [r.polygon for r in self.roof_surfaces if r.polygon.is_valid]
        if not polys:
            return None
        merged = unary_union(polys)
        if merged.geom_type == "MultiPolygon":
            merged = max(merged.geoms, key=lambda p: p.area)
        return merged if merged.geom_type == "Polygon" else None

    @property
    def n_roof_faces(self) -> int:
        return len(self.roof_surfaces)


def _rings(element):
    """Yields (2D ring, z values) for every gml:LinearRing under `element`."""
    for ring in element.iter(GML + "LinearRing"):
        pos = ring.find(GML + "posList")
        if pos is None or not pos.text:
            continue
        v = [float(x) for x in pos.text.split()]
        xy = list(zip(v[0::3], v[1::3]))
        z = v[2::3]
        if len(xy) >= 4:
            yield xy, z


def _polygon_of(element):
    """Largest planar polygon under `element`, plus its z range."""
    best, zs = None, []
    for xy, z in _rings(element):
        try:
            p = Polygon(xy)
        except Exception:
            continue
        if not p.is_valid:
            p = p.buffer(0)
        if p.is_empty or p.geom_type != "Polygon":
            continue
        if best is None or p.area > best.area:
            best, zs = p, z
    return best, zs


def _string_attrs(element):
    """gen:stringAttribute children of `element` only (not of its descendants)."""
    out = {}
    for a in element.findall(GEN + "stringAttribute"):
        v = a.find(GEN + "value")
        if v is not None and v.text is not None:
            out[a.get("name")] = v.text
    return out


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_unit(element) -> BuildingUnit | None:
    rt = element.find(BLDG + "roofType")
    if rt is None:
        return None
    attrs = _string_attrs(element)
    name_el = element.find(GML + "name")
    mh = element.find(BLDG + "measuredHeight")

    unit = BuildingUnit(
        gml_id=element.get(GML + "id", ""),
        name=name_el.text if name_el is not None else None,
        roof_type=ROOF_TYPE_MAP.get(rt.text, "other"),
        roof_type_raw=rt.text,
        measured_height=_as_float(mh.text) if mh is not None else None,
        height_roof=_as_float(attrs.get("HoeheDach")),
        height_ground=_as_float(attrs.get("HoeheGrund")),
        height_eave=_as_float(attrs.get("NiedrigsteTraufeDesGebaeudes")),
    )

    for bb in element.findall(BLDG + "boundedBy"):
        for roof in bb.findall(BLDG + "RoofSurface"):
            poly, zs = _polygon_of(roof)
            if poly is None:
                continue
            ra = _string_attrs(roof)
            unit.roof_surfaces.append(RoofSurface(
                polygon=poly,
                z_min=min(zs) if zs else float("nan"),
                z_max=max(zs) if zs else float("nan"),
                pitch_deg=_as_float(ra.get("Dachneigung")),
                orientation_deg=_as_float(ra.get("Dachorientierung")),
                area_3d=_as_float(ra.get("Flaeche")),
            ))
        for ground in bb.findall(BLDG + "GroundSurface"):
            poly, _ = _polygon_of(ground)
            if poly is not None and (unit.ground_polygon is None
                                     or poly.area > unit.ground_polygon.area):
                unit.ground_polygon = poly
    return unit if unit.roof_surfaces else None


def load_building_units(gml_path) -> list[BuildingUnit]:
    """Every building unit in the CityGML file that carries roof surfaces."""
    root = ET.parse(str(gml_path)).getroot()
    units = []
    for tag in (BLDG + "Building", BLDG + "BuildingPart"):
        for el in root.iter(tag):
            unit = _parse_unit(el)
            if unit is not None:
                units.append(unit)
    return units
