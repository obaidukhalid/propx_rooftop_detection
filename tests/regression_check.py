"""
Verifies a pipeline run against a known-good baseline.

    python tests/regression_check.py

Two things are checked:

  smoke       every artefact the run is supposed to write exists and is
              non-empty -- catches a stage that silently wrote nowhere
  regression  the per-building JSON matches tests/baseline/ field by field --
              catches a change that still produces files, but different numbers

The baseline is a copy of the committed output taken before the repackaging, so
a green run proves a refactor moved paths only and left the measurements alone.
Exits 0 on success, 1 on any failure.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).resolve().parent / "baseline"
OUT = ROOT / "output" / "110074"

ALL_IDS = [f"B{i:02d}" for i in range(1, 12)]      # B01..B11, currency panels
KEPT_IDS = [f"B{i:02d}" for i in range(3, 12)]     # B03..B11, B01/B02 excluded

# Fields that must match exactly. These are rounded on write, so any difference
# is a real behaviour change rather than floating-point drift.
EXACT = [
    ("confidence", "outline"), ("confidence", "area"), ("confidence", "type"),
    ("confidence", "slope"), ("confidence", "orientation"),
    ("confidence", "material"), ("confidence", "solar_panels"),
    ("confidence", "other_structures"),
    ("roof", "type"), ("roof", "type_basis"), ("roof", "material"),
    ("roof", "material_dominant"), ("roof", "orientation"),
    ("roof", "n_model_units"), ("roof", "n_roof_faces"),
    ("other_structures", "count"),
    ("solar_panels", "area_m2"), ("solar_panels", "share_of_roof"),
    ("solar_panels", "share_in_large_arrays"),
]

# Measured quantities, compared with a tolerance so a rasterio or numpy patch
# release does not fail the run over a last-digit difference.
APPROX = [
    ("roof", "area_plan_m2"), ("roof", "area_3d_model_m2"),
    ("roof", "area_3d_ndsm_m2"), ("roof", "slope_deg_model"),
    ("roof", "slope_deg_ndsm"), ("roof", "height_above_ground_m"),
]
TOLERANCE = 1e-6


def expected_files():
    """Every path a complete run must produce."""
    files = [OUT / "age_check" / f"{bid}.png" for bid in ALL_IDS]
    files += [OUT / "attributes" / f"{bid}.png" for bid in KEPT_IDS]
    files += [OUT / "json" / f"{bid}.json" for bid in KEPT_IDS]
    files += [
        OUT / "age_check.json",
        OUT / "roofs_110074.geojson",
        OUT / "roofs_110074.json",
        OUT / "roofs_overlay_110074.png",
    ]
    return files


def check_smoke():
    print("smoke -- expected artefacts")
    missing, empty = [], []
    for path in expected_files():
        if not path.exists():
            missing.append(path)
        elif path.stat().st_size == 0:
            empty.append(path)

    for path in missing:
        print(f"  MISSING  {path.relative_to(ROOT)}")
    for path in empty:
        print(f"  EMPTY    {path.relative_to(ROOT)}")

    total = len(expected_files())
    ok = total - len(missing) - len(empty)
    print(f"  {ok}/{total} artefacts present and non-empty")
    return not (missing or empty)


def compare(baseline, produced):
    """Field-by-field diff of one building record. Returns a list of strings."""
    problems = []
    for section, key in EXACT:
        want, got = baseline[section].get(key), produced[section].get(key)
        if want != got:
            problems.append(f"{section}.{key}: baseline {want!r} -> got {got!r}")
    for section, key in APPROX:
        want, got = baseline[section].get(key), produced[section].get(key)
        if want is None or got is None:
            if want is not got:
                problems.append(f"{section}.{key}: baseline {want!r} -> got {got!r}")
        elif abs(want - got) > TOLERANCE:
            problems.append(f"{section}.{key}: baseline {want} -> got {got} "
                            f"(diff {abs(want - got):.3g})")
    return problems


def check_regression():
    print("\nregression -- per-building JSON vs tests/baseline/")
    if not BASELINE.exists():
        print(f"  no baseline at {BASELINE.relative_to(ROOT)}")
        return False

    failures = 0
    for bid in KEPT_IDS:
        base_path, out_path = BASELINE / f"{bid}.json", OUT / "json" / f"{bid}.json"
        if not base_path.exists():
            print(f"  {bid}  SKIP  no baseline file")
            continue
        if not out_path.exists():
            print(f"  {bid}  FAIL  not produced")
            failures += 1
            continue

        problems = compare(json.loads(base_path.read_text()),
                           json.loads(out_path.read_text()))
        if problems:
            failures += 1
            print(f"  {bid}  FAIL")
            for p in problems:
                print(f"          {p}")
        else:
            print(f"  {bid}  PASS")

    print(f"  {len(KEPT_IDS) - failures}/{len(KEPT_IDS)} buildings match")
    return failures == 0


def check_age():
    """The age-check numbers feed the B01/B02 exclusion, so they are checked too."""
    print("\nregression -- age_check.json")
    base_path, out_path = BASELINE / "age_check.json", OUT / "age_check.json"
    if not base_path.exists() or not out_path.exists():
        print("  SKIP  baseline or output missing")
        return True

    baseline, produced = json.loads(base_path.read_text()), json.loads(out_path.read_text())
    failures = 0
    for bid in sorted(baseline):
        if baseline[bid] != produced.get(bid):
            print(f"  {bid}  FAIL  {baseline[bid]} -> {produced.get(bid)}")
            failures += 1
    print(f"  {len(baseline) - failures}/{len(baseline)} entries match")
    return failures == 0


def main() -> int:
    results = [check_smoke(), check_regression(), check_age()]
    print()
    if all(results):
        print("OK -- output matches the baseline")
        return 0
    print("FAILED -- see above")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
