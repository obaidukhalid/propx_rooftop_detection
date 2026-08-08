# Roof attribute extraction — tile 110074, Vienna

## 1. What this is

The project extracts roof information for a group of buildings in Simmering
(Vienna, 11th district), in the area around Geiselbergstraße bounded by the rail
yard to the south-west.

For each building it produces: the roof outline as a polygon, the roof area,
the roof type, the slope and orientation, what the roof surface is made of,
how much of it is covered in solar panels, and what other structures stand on
it. Every attribute carries a confidence score and a record of which source it
came from.

Eleven buildings were selected by hand (B01–B11). **Two were dropped**: the
B01/B02 site was rebuilt between 2015 and 2025, so none of the height or model
data describes the building standing there today. **Nine buildings, B03–B11,
are in the results.**

## 2. Sources

| Source | File | Origin | Vintage | Used for | Cannot provide |
|---|---|---|---|---|---|
| CityGML LOD2 city model | `input/110074/110074.gml` | Stadt Wien, tile 110074 | ~2015 | Roof outline, plan and 3D area, roof type, slope, per-face orientation, building heights | Material, solar panels, anything built after 2015 |
| Orthophoto | `input/46_3/46_3_op_2025.jpg` | Stadt Wien, tile 46/3, 0.15 m RGB | 2025 | Surface material, solar panels, checking the model still matches reality | Height, slope, anything under shadow or tree cover |
| Surface model (DOM) | `input/46_3/46_3_dom.tif` | Stadt Wien, 0.5 m | ~2015 | With the DGM, forms the nDSM | Nothing on its own — it is terrain + buildings combined |
| Terrain model (DGM) | `input/46_3/46_3_dgm.tif` | Stadt Wien, 1.0 m | ~2015 | With the DOM, forms the nDSM | Contains no buildings at all |
| **nDSM** (computed here) | DOM − DGM | derived, 0.5 m | ~2015 | Independent check on slope, area and height; rooftop structures | Material, colour, anything post-2015 |
| Building body model | `input/110074/110074_bkm.shp/.gpkg` | Stadt Wien | ~2015 | Not used — the LOD2 model supersedes it | — |
| LOD1 block model | `input/110074/110074_lod1.dxf` | Stadt Wien | ~2015 | Not used — coarser than LOD2 | — |
| Terrain TIN | `input/46_3/46_3_dgm_tin.dxf` | Stadt Wien | ~2015 | Not used — same terrain as the DGM raster | — |

The nDSM is computed rather than supplied: the DGM is resampled onto the DOM's
0.5 m grid, nodata and spikes are removed from both, and the terrain is
subtracted from the surface. All three height sources share Vienna's local
height datum, so the result is height above ground.

### What near-infrared would add

Material is the weakest result, and one missing band explains most of it. In
RGB, live planting and green-painted or patinated metal look nearly identical —
that is why B06's teal metal roof was initially read as a green roof. Near
infrared separates them outright, because vegetation reflects strongly there
and metal does not. It would also sharpen the boundary between gravel, membrane
and metal on flat roofs, and make roof-edge trees easy to exclude. Of every
missing input, NIR is the one that would move the results most.

## 3. How each objective was met

| Objective | Input used | Method |
|---|---|---|
| Roof outline | City model | The roof faces of every model unit belonging to a building are merged into one plan-view polygon. Verified against the photo by sliding the outline against image edges — the residual shift is ≤2 m everywhere. |
| Roof area | City model + nDSM | Plan area from the merged polygon. 3D area twice over: the model's own surveyed face areas, and independently from the nDSM as plan area × mean(1/cos slope). |
| Roof type | City model + nDSM | The model's `roofType` mapped to flat / pitched / hipped. "Complex" is derived here, since CityGML has no such value: a building whose units disagree on type, or which has ≥6 faces across ≥4 aspects, is complex. Confirmed against nDSM slope. |
| Slope | City model + nDSM | The model's `Dachneigung` is measured **from vertical** — a flat roof is stored as 90 — so true slope is 90 − D. Measured independently from the nDSM over the roof interior, keeping 1 m clear of the eaves where the surface drops a full building height. |
| Orientation | City model + nDSM | Per-face aspect. A gable or hipped roof has opposing faces and therefore no single orientation, so the share of roof area facing each compass sector is reported instead of a meaningless average. |
| Material | Orthophoto | Per-pixel classification inside the roof outline using hue, saturation, brightness and local texture, then reported as percentage shares. Pixels too dark to judge are labelled shadow and excluded from the shares rather than forced into a class. |
| Solar panels | Orthophoto | Panels are finely structured and never red. They qualify by being distinctly blue, or by being much darker than the roof around them. Detected seeds are then grown through neighbouring panel-like pixels so an array is reported as one object rather than fragments. |
| Other structures | nDSM | Anything standing more than 1 m above the local roof surface, where "local roof surface" is a heavily smoothed version of the roof so that sloped roofs do not register as one big bump. |

### Image legends

**`output/110074/B03.png`** — the currency check, three panels left to right:

1. **2025 orthophoto** — the building as it is today.
2. **2015 nDSM height** — height above ground, dark blue low through red high.
3. **2015 building footprint** — white where the nDSM is above 2.5 m, i.e. where a building stood in 2015.

The **red outline** on all three panels is the 2015 city model's roof outline.
Comparing panel 1 against panels 2 and 3 is what shows whether the model still
describes the building in the photo.

**`output/110074/B03_attributes.png`** — the attribute sheet, three panels left to right:

1. **Orthophoto** with the roof outline.
2. **Material classification**, tinted per pixel.
3. **Rooftop structures**.

The **yellow outline** on all three panels is the extracted roof polygon.

Colours in panel 2 (material):

| Colour | Means |
|---|---|
| Blue | Solar panels |
| Grey | Gravel / flat membrane roof |
| Pale blue-grey | Metal |
| Red-orange | Tiles |
| Green | Green roof / planting |
| White | Glass |
| Purple | Shadow — not judged, excluded from the percentages |

Colour in panel 3 (structures): **red** marks rooftop structures — chimneys,
lift housings, plant, dormers — anything standing above the roof surface.

**`output/roofs_overlay_110074.png`** — all nine roofs on the 2025 photo, each
labelled with id, type, area, slope and dominant material.

## 4. How confidence was computed

Every score is derived from a measurement, never assigned by hand. All are
capped at 0.95, because nothing here has been checked against ground truth.

| Attribute | Computed from |
|---|---|
| Outline | Share of the model outline sitting on a real 2015 building, multiplied by a penalty for how far the outline has to slide to line up with roof edges in the 2025 photo. |
| Area | Outline confidence × how closely the two independent 3D area estimates (model vs nDSM) agree. |
| Type | Whether the model's own units agree on a type, × slope confidence — since slope is what separates flat from pitched. |
| Slope | Agreement between the model's surveyed slope and the nDSM's measured slope, falling to zero credit at 15° apart. |
| Orientation | Agreement between the model's aspect and the nDSM's. Reported as *not applicable* for flat roofs and for roofs whose faces oppose each other. |
| Material | Each class weighted by how reliably it can be told apart in RGB (tiles 0.90, solar 0.70, metal 0.60, gravel 0.55, glass 0.40, green 0.35), weighted by its share of the roof, × the share of roof that was not in shadow. |
| Solar panels | For a roof with panels: how much of the detection sits in large coherent arrays rather than scattered specks. For a roof without: how cleanly the roof could be seen to rule them out. |
| Other structures | Capped at 0.60 on principle — they come from 2015 height data, so anything built since is invisible regardless of how well the detection works. |

## 5. Results

Areas in m², slope in degrees. Confidence columns in order:
outline / area / type / slope / material / solar / structures.

| id | type | plan area | 3D area | slope | orientation | surface material | solar | structures | confidence |
|---|---|---|---|---|---|---|---|---|---|
| B03 | flat | 927 | 1174 | 3° | — | gravel 53%, metal 21%, solar 21% | 17% | 2 | 0.92 / 0.82 / 0.89 / 0.82 / 0.59 / 0.84 / 0.60 |
| B04 | flat | 932 | 1091 | 3° | — | gravel 51%, metal 25%, solar 21% | 16% | 2 | 0.92 / 0.85 / 0.89 / 0.82 / 0.60 / 0.87 / 0.60 |
| B05 | complex | 1553 | 1811 | 28° | multi | metal 38%, gravel 31%, tiled 26% | 3% | 8 | 0.85 / 0.85 / 0.71 / 0.81 / 0.67 / 0.90 / 0.60 |
| B06 | complex | 1212 | 1506 | 7° | multi | metal 43%, gravel 38%, solar 10% | 6% | 2 | 0.95 / 0.86 / 0.87 / 0.79 / 0.57 / 0.40 / 0.60 |
| B07 | hipped | 928 | 1026 | 21° | SW/NE | tiled 94%, gravel 6% | 0% | 0 | 0.87 / 0.86 / 0.95 / 0.95 / 0.88 / 0.85 / 0.60 |
| B08 | hipped | 973 | 1065 | 20° | SW/NE | tiled 82%, gravel 15% | 0% | 1 | 0.67 / 0.67 / 0.95 / 0.94 / 0.85 / 0.85 / 0.60 |
| B09 | hipped | 697 | 760 | 21° | SW/NE | tiled 93%, gravel 7% | 0% | 0 | 0.87 / 0.86 / 0.95 / 0.94 / 0.88 / 0.85 / 0.60 |
| B10 | complex | 557 | 615 | 21° | multi | tiled 91%, gravel 8% | 0% | 0 | 0.85 / 0.84 / 0.93 / 0.89 / 0.87 / 0.85 / 0.60 |
| B11 | flat | 790 | 882 | 11° | — | solar 64%, gravel 26%, metal 10% | 50% | 2 | 0.89 / 0.85 / 0.56 / 0.26 / 0.65 / 0.90 / 0.60 |

Reading the low scores:

- **B11 slope 0.26, type 0.56** — the model calls it flat, the nDSM measures 11°. The roof is crowded with panels and plant, which the nDSM reads as slope. Treat its type as provisional.
- **B08 outline 0.67** — its outline needs the largest shift (~3 m) to line up with the roof edges in the photo.
- **B06 solar 0.40** — the ~6% solar reported on B06 is a false positive from dark textured patches on its metal roof. There are no panels on B06.
- **B03/B04/B06 material ~0.6** — mixed metal/gravel roofs, the classes RGB confuses most. The tiled roofs (B07–B10) score 0.85–0.88 because red tile is unmistakable.
- **All structures 0.60** — capped by the 2015 vintage of the height data.

Two further caveats: solar area on B03 and B04 is a **lower bound**, since their
dark grey panels on a bright membrane are the hardest case in RGB; and for flat
roofs the nDSM 3D area exceeds the model's because it measures parapets and
plant as slope — on those roofs the model figure is the better one.

## 6. Outputs

| Path | Contents |
|---|---|
| `output/roofs_overlay_110074.png` | All nine roofs on the 2025 orthophoto |
| `output/110074/json/Bxx.json` | One record per building, with everything above |
| `output/110074/roofs_110074.geojson` | All nine as vector polygons, EPSG:31256 |
| `output/110074/roofs_110074.json` | All nine records in one file |
| `output/110074/Bxx_attributes.png` | Per-building attribute sheet |
| `output/110074/Bxx.png` | Per-building currency check |
| `output/110074/currency.json` | Currency check measurements |

Polygons are given in EPSG:31256 (MGI / Austria GK East) and, in the
per-building JSON, also as WGS84 lon/lat.
