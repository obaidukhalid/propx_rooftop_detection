# propx.ai — roof attribute extraction

Extracts per-building roof information for Stadt Wien tile **110074**
(Simmering, Vienna 11th district — the area around Geiselbergstraße, bounded by
the rail yard to the south-west).

For each building the pipeline produces the roof outline as a polygon, its plan
and 3D area, roof type, slope and orientation, what the surface is made of, how
much of it carries solar panels, and what other structures stand on it. **Every
attribute carries a confidence score and a record of which source it came
from.**

Eleven buildings are marked by hand (B01–B11). Two are dropped: the B01/B02 site
was redeveloped between 2015 and 2025, so none of the 2015-vintage height or
model data describes the building standing there today. **Nine buildings,
B03–B11, reach the results.**

For the full methodology and a discussion of the results, see
[report.md](report.md).

---

## Quickstart

```bash
uv sync          # installs numpy, opencv, pyproj, rasterio, shapely
uv run propx-ai  # unpacks the DOM, then runs both stages
```

The first run unpacks `input/46_3_dom.zip` (200 MB) and takes a few seconds
longer; subsequent runs skip it. A full run takes **about 20 seconds** and
rewrites everything under `output/`.

To confirm the run reproduced the known-good result:

```bash
uv run python tests/regression_check.py
```

---

## Inputs

All inputs are supplied by Stadt Wien and live in `input/`. Coordinates are
**EPSG:31256** (MGI / Austria GK East); heights are in Vienna's local datum.

| File | What it is | Vintage | Resolution | Used for |
|---|---|---|---|---|
| `110074.gml` | CityGML LOD2 city model, tile 110074 | **2016-09-29** (`creationDate`) | — | Roof outline, plan and 3D area, roof type, slope, per-face orientation, heights |
| `46_3_op_2025.jpg` | RGB orthophoto, tile 46/3 | **2025** | 0.15 m | Surface material, solar panels, checking the model still matches reality |
| `46_3_op_2025.jgw` | World file for the above | — | — | **Required.** The JPEG carries no internal georeferencing |
| `46_3_dom.zip` → `46_3_dom.tif` | Surface model (DOM), terrain + buildings | ~2015 | 0.5 m | With the DGM, forms the nDSM |
| `46_3_dgm.tif` | Terrain model (DGM), bare earth | ~2015 | 1.0 m | With the DOM, forms the nDSM |
| `../data/buildings_11_markings.geojson` | Hand-drawn markings for B01–B11 | — | — | Selects and groups model units into buildings |

The **nDSM** (height above ground) is not supplied — it is computed as
`DOM − DGM` in [`ndsm.py`](src/propx_ai/ndsm.py): the DGM is resampled onto the
DOM's 0.5 m grid, nodata and spikes are removed from both, and the terrain is
subtracted from the surface.

> **Note on vintages.** The city model and both height models are ~2015–2016;
> only the orthophoto is 2025. The model and the nDSM agreeing therefore proves
> nothing about currency — they can agree with each other and both describe a
> demolished building. That is what stage 1 exists to catch.

---

## Outputs

Everything is written under `output/`, overwritten on each run.

| Path | Contents |
|---|---|
```
output/110074/
├── age_check/Bxx.png            11 files (B01–B11)
├── attributes/Bxx_attributes.png 9 files (B03–B11)
├── json/Bxx.json                 9 files (B03–B11)
├── age_check.json
├── roofs_110074.json
├── roofs_110074.geojson
└── roofs_overlay_110074.png
```

| Path | Contents |
|---|---|
| `age_check/Bxx.png` | **Age check**, 3 panels: 2025 photo / 2015 nDSM height / 2015 building footprint, each with the model outline in red. Written for all 11, including the excluded B01–B02 |
| `age_check.json` | The measurements behind those panels |
| `attributes/Bxx_attributes.png` | **Attribute sheet**, 3 panels: orthophoto / material classification / rooftop structures, each with the roof polygon in yellow |
| `json/Bxx.json` | One complete record per building — geometry, attributes, evidence, confidence, caveats |
| `roofs_110074.json` | All nine records in one file |
| `roofs_110074.geojson` | All nine as vector polygons, EPSG:31256 |
| `roofs_overlay_110074.png` | All nine roofs on the 2025 orthophoto, labelled with id, type, area, slope and dominant material |

Polygons are given in EPSG:31256 and, in the per-building JSON, also as WGS84
lon/lat.

Material colours in the attribute sheet: blue = solar, grey = gravel/membrane,
pale blue-grey = metal, red-orange = tiles, green = green roof, white = glass,
purple = shadow (not judged, excluded from the percentages). Red in the third
panel marks rooftop structures.

---

## How it runs

Two stages, in order. `propx-ai` runs both.

**Stage 1 — age check** ([`check_currency.py`](src/propx_ai/check_currency.py))
compares each building's model footprint against the 2015 nDSM and renders the
three-panel sheets into `age_check/`. Its purpose is to establish whether the
2016 model still describes the building in the 2025 photo. The automated number
catches a model that was always wrong; a building *replaced* after 2015 can only
be caught by reading the panels, which is how B01/B02 were excluded (see
`EXCLUDED` in [`buildings.py`](src/propx_ai/buildings.py)).

**Stage 2 — attribute extraction** ([`extract_roofs.py`](src/propx_ai/extract_roofs.py))
produces the actual results: geometry from the city model checked against the
nDSM, material and solar from the 2025 photo, rooftop structures from the nDSM.

### Modules

| Module | Responsibility |
|---|---|
| [`cli.py`](src/propx_ai/cli.py) | Entry point: unpacks the DOM, validates inputs, runs both stages |
| [`buildings.py`](src/propx_ai/buildings.py) | Input paths, marking→unit matching, outline merging, `EXCLUDED` |
| [`citygml.py`](src/propx_ai/citygml.py) | CityGML LOD2 reader → `BuildingUnit` / `RoofSurface` records |
| [`ndsm.py`](src/propx_ai/ndsm.py) | `nDSM = DOM − DGM` for a world-coordinate window |
| [`roof_attributes.py`](src/propx_ai/roof_attributes.py) | Material classification, solar detection, rooftop structures |
| [`confidence.py`](src/propx_ai/confidence.py) | All confidence scores, plus circular-mean helpers for bearings |
| [`check_currency.py`](src/propx_ai/check_currency.py) | Stage 1 — age check |
| [`extract_roofs.py`](src/propx_ai/extract_roofs.py) | Stage 2 |

---

## Confidence

Every score is derived from a measurement, never assigned by hand. Scores are in
`[0, 1]` but are **not probabilities** — they rank how much weight an attribute
deserves. All are capped at `MAX_SCORE = 0.95`, because nothing here has been
validated against ground truth.

| Attribute | Formula |
|---|---|
| **Outline** | `on_building × clip(1 − shift_m/6, 0.5, 1)` — share of the outline sitting on a real 2015 building, penalised by how far it must slide to line up with roof edges in the 2025 photo |
| **Area** | `outline_conf × (0.5 + 0.5 × ratio)` where `ratio = min/max` of the model's surveyed 3D area and the nDSM-derived one |
| **Type** | `base × (0.4 + 0.6 × slope_conf)`, `base = 1.0` if the model's units agree on a type else `0.8` — slope is what separates flat from pitched |
| **Slope** | `1 − |pitch_model − pitch_ndsm| / 15`, floored at 0.15 — zero credit at 15° apart |
| **Orientation** | `1 − circular_diff / 90`, or `null` for flat roofs and roofs whose faces oppose each other (a property of the roof, not a measurement failure) |
| **Material** | `Σ(share × reliability) / Σ(share) × (1 − shadow_share)`, with reliability `tiled 0.90, solar 0.70, metal 0.60, gravel 0.55, glass 0.40, green 0.35` |
| **Solar** | With panels: `(0.40 + 0.50 × large_array_fraction) × (1 − shadow)`. Without: `0.85 × (1 − shadow)` |
| **Structures** | `0.60` flat (`STRUCTURES_STALE_CAP`) — read from 2015 height data, so anything built since is invisible regardless of detection quality |

Two scores inherit from others: **area** depends on **outline**, and **type**
depends on **slope**. A low area score is often an outline problem, not an area
problem.

Each building's `evidence` block in its JSON carries the raw measurements the
scores were computed from, so any score can be re-derived by hand.

---

## Known limitations

- **No near-infrared band.** In RGB, live planting and green-painted or
  patinated metal are nearly identical — B06's teal metal roof was initially
  read as a green roof. NIR separates them outright. Of every missing input,
  this is the one that would improve results most.
- **Rooftop structures are capped at 0.60** by the 2015 vintage of the height
  data, regardless of how well detection works.
- **Solar area is a lower bound** on B03/B04: dark grey panels on a bright
  membrane are the hardest case in RGB.
- **Flat-roof 3D area from the nDSM exceeds the model's**, because parapets and
  plant register as slope. On flat roofs the model figure is the better one.
- **Thresholds in `roof_attributes.py` are calibrated on this tile's
  illumination.** They are absolute 8-bit values and would need per-tile
  normalisation before running across many orthophotos.
- **Scores are not validated against ground truth**, hence the 0.95 cap.

---

## Development

Run either stage on its own:

```bash
uv run python -m propx_ai.check_currency
uv run python -m propx_ai.extract_roofs
```

(Use `python -m`, not `python src/propx_ai/extract_roofs.py` — the modules use
relative imports.)

### Testing

[`tests/regression_check.py`](tests/regression_check.py) does two things:

- **smoke** — all 33 expected artefacts exist and are non-empty
- **regression** — every per-building JSON is compared field-by-field against
  `tests/baseline/`, a snapshot of known-good output. Confidences, roof type,
  material shares and counts must match exactly; measured areas and slopes are
  compared with a `1e-6` tolerance so a library patch release does not fail the
  run

```bash
uv run propx-ai && uv run python tests/regression_check.py
```

Exits non-zero on any mismatch. If you change the method deliberately, refresh
the baseline with `cp output/110074/json/B*.json output/110074/age_check.json tests/baseline/`
and review the diff before committing.

### Layout

```
input/                   source data (DOM shipped zipped)
data/                    hand-drawn building markings
src/propx_ai/            the package
tests/                   regression check + baseline snapshot
output/110074/           generated, overwritten each run
    age_check/           stage 1 panels
    attributes/          stage 2 attribute sheets
    json/                per-building records
report.md                methodology and results write-up
```
