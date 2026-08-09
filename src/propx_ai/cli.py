"""
One-command runner for the whole extraction.

    uv run propx-ai

Does three things, in order:

  1. unpacks input/46_3_dom.zip if the surface model is not already there
  2. checks every input file is present, and says which one is missing if not
  3. runs the two stages -- age check, then attribute extraction

The DOM is shipped zipped because the raw raster is 200 MB. Unpacking is
skipped once it exists, so only the first run pays for it.
"""

import sys
import time
import zipfile

from .buildings import CITY_MODEL, DGM, DOM, DOM_ZIP, MARKINGS, ORTHO, ROOT

# Inputs the pipeline cannot start without, and what each one is for.
REQUIRED = [
    (CITY_MODEL, "CityGML LOD2 city model"),
    (ORTHO, "2025 orthophoto"),
    (DOM, "surface model (DOM)"),
    (DGM, "terrain model (DGM)"),
    (MARKINGS, "building markings"),
]


def _rel(path):
    """Paths are printed relative to the repo so the output stays readable."""
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


def unpack_dom():
    """Extracts the DOM raster from its zip, unless it is already unpacked."""
    if DOM.exists():
        print(f"  surface model present, skipping unzip ({_rel(DOM)})")
        return
    if not DOM_ZIP.exists():
        raise FileNotFoundError(
            f"neither {_rel(DOM)} nor {_rel(DOM_ZIP)} exists -- "
            "the surface model is missing from this checkout")

    print(f"  unpacking {_rel(DOM_ZIP)} (200 MB, first run only) ...")
    start = time.time()
    with zipfile.ZipFile(DOM_ZIP) as archive:
        archive.extractall(DOM.parent)
    if not DOM.exists():
        raise FileNotFoundError(
            f"{_rel(DOM_ZIP)} did not contain {DOM.name}; "
            f"it holds {zipfile.ZipFile(DOM_ZIP).namelist()}")
    print(f"  unpacked in {time.time() - start:.0f}s")


def check_inputs():
    """Fails early, naming the missing file, rather than deep inside a parser."""
    missing = [(p, what) for p, what in REQUIRED if not p.exists()]
    if missing:
        lines = "\n".join(f"    {_rel(p)}  ({what})" for p, what in missing)
        raise FileNotFoundError(f"missing input files:\n{lines}")
    print(f"  all {len(REQUIRED)} inputs present")
    check_ortho_georeferenced()


def check_ortho_georeferenced():
    """
    The orthophoto is a plain JPEG -- its georeferencing lives entirely in the
    sidecar .jgw world file. Without it rasterio hands back an identity
    transform and every window read fails with "Bounds and transform are
    inconsistent", which says nothing about the real cause. Check it here.
    """
    import rasterio

    with rasterio.open(ORTHO) as src:
        transform = src.transform
    if transform.is_identity:
        world_file = ORTHO.with_suffix(".jgw")
        raise FileNotFoundError(
            f"{_rel(ORTHO)} has no georeferencing -- expected the world file "
            f"{_rel(world_file)}"
            + ("" if world_file.exists() else " (missing)")
            + ".\n    Without it the orthophoto cannot be aligned to the city model.")
    print(f"  orthophoto georeferenced ({transform.a:.4f} m/px)")


def main() -> int:
    # Imported here, not at module scope: both stages pull in rasterio and cv2,
    # which is slow enough to notice when the run is going to fail on a missing
    # file anyway.
    from . import check_currency, extract_roofs

    started = time.time()
    try:
        print("[1/3] inputs")
        unpack_dom()
        check_inputs()

        print("\n[2/3] age check -- does the 2016 model still describe the 2025 photo?")
        check_currency.main()

        print("\n[3/3] roof attribute extraction")
        extract_roofs.main()
    except (FileNotFoundError, OSError) as exc:
        sys.stdout.flush()   # keep the error below the progress it belongs to
        print(f"\nfailed: {exc}", file=sys.stderr)
        return 1

    print(f"\ndone in {time.time() - started:.0f}s -> {_rel(ROOT / 'output')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
