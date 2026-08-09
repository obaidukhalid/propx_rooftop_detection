# propx.ai — roof attribute extraction

Extracts per-building roof information for Stadt Wien tile **110074**
(Simmering, Vienna 11th district).

Eleven buildings are marked by hand (B01–B11). Two are dropped: the B01/B02 site
was re-developed between 2015 and 2025. **Nine buildings, B03–B11, reach the results.**
---

## Requirements

**Python 3.12 or newer.**

**Disk: roughly 750 MB** — about 400 MB for the virtual environment, about
350 MB for the input data once the DOM is unpacked.

**Python packages.** Five direct dependencies, declared in `pyproject.toml` and
pinned in `uv.lock`:
- `numpy` `>=2.4.4`
- `opencv-python` `>=5.0.0.93`
- `rasterio` `>=1.5.0`
- `shapely` `>=2.1.2`
- `pyproj` `>=3.7.2`

## Install and run

### With uv (recommended)

`uv` resolves from `uv.lock`, so you get the exact versions this was verified
against, and it will fetch a suitable Python for you if 3.12 is not installed.

Install uv, if you do not have it:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```bash
uv sync          # creates .venv and installs the locked dependency set
uv run propx-ai  # unpacks the DOM, then runs both stages
```

### With pip

You do need Python 3.12+ already installed.

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .

propx-ai                           # same entry point
```

`pip` resolves fresh, so you may get newer numpy/rasterio than the pinned set. That is expected and supported, the pipeline was verified to produce identical results under both conditions.

### The run
The first run unpacks `input/46_3_dom.zip` (200 MB) and takes a few seconds
longer; subsequent runs skip it. A full run takes **about 20 seconds** and
rewrites everything under `output/`. 
To confirm it reproduced the known-good result:

```bash
uv run python tests/regression_check.py    # or: python tests/regression_check.py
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
├── age_check/Bxx.png     11 files (B01–B11)
├── attributes/Bxx.png     9 files (B03–B11)
├── json/Bxx.json          9 files (B03–B11)
├── age_check.json
├── roofs_110074.json
├── roofs_110074.geojson
└── roofs_overlay_110074.png
```

| Path | Contents |
|---|---|
| `age_check/Bxx.png` | **Age check**, 3 panels: 2025 photo / 2015 nDSM height / 2015 building footprint, each with the model outline in red. Written for all 11, including the excluded B01–B02 |
| `age_check.json` | The measurements behind those panels |
| `attributes/Bxx.png` | **Attribute sheet**, 3 panels: orthophoto / material classification / rooftop structures, each with the roof polygon in yellow |
| `json/Bxx.json` | One complete record per building — geometry, attributes, evidence, confidence, caveats |
| `roofs_overlay_110074.png` | All nine roofs on the 2025 orthophoto, labelled with id, type, area, slope and dominant material |

Material colours in the attribute sheet: blue = solar, light blue = gravel,
orange = tiles, green = vegetation, red = rooftop structures.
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

Every score is derived from a measurement in`[0, 1]` but are **not probabilities**, they rank how much weight an attribute deserves. All are capped at `MAX_SCORE = 0.95`, because nothing here has been validated against ground truth.
---

## Development

Run either stage on its own:

```bash
uv run python -m propx_ai.check_currency
uv run python -m propx_ai.extract_roofs
```

### Testing

[`tests/regression_check.py`](tests/regression_check.py) does two things:

- **smoke** — all 33 expected artefacts exist and are non-empty
- **regression** — every per-building JSON is compared field-by-field against
  `tests/baseline/`, a snapshot of known-good output.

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
```
