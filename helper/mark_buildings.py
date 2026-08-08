"""
Redraws the 11 target buildings of 46_3_op_2025_cropped.jpg in blue.

The red annotations are detected, grouped into one cluster per building, and
each cluster's convex hull is drawn in blue with its building number. This is a
verification aid only -- the hulls follow the hand-drawn marks, not the real
roof outlines.
"""

import cv2
import numpy as np
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "input" / "46_3" / "46_3_op_2025_cropped.jpg"
DST = SRC.with_name("46_3_op_2025_cropped_claude.jpg")

CLOSE_K = 25          # merges strokes of one building, keeps buildings apart
MIN_AREA = 800
MAX_Y = 2300          # below this the red hits are rail wagons, not annotations

BLUE = (255, 40, 0)   # BGR
WHITE = (255, 255, 255)

# Building number -> the detected cluster(s) it is made of, keyed by a point
# inside the cluster's bounding box. Building 1's outline survives as two
# clusters (the block outline and its detached south edge), so it lists both.
BUILDING_SEEDS = {
    1: [(1200, 1000), (1000, 1400)],   # big wedge block, 4 sides
    2: [(1120, 1150)],                 # building inside 1's courtyard
    3: [(1850, 1200)],                 # NE pair of connected buildings
    4: [(1700, 1600)],                 # S pair of connected buildings
    5: [(2600, 1050)],                 # 5-sided red-tiled block
    6: [(2800, 1300)],                 # U-shaped teal-roofed block
    7: [(2340, 1560)],                 # slab, ridge line
    8: [(2160, 1700)],                 # slab, ridge line
    9: [(2050, 1900)],                 # slab, ridge line (shorter)
    10: [(1880, 2060)],                # T-shaped roof
    11: [(3380, 1500)],                # solar-covered building
}


def detect_clusters(img):
    b, g, r = (img[:, :, i].astype(int) for i in range(3))
    red = ((r > 120) & (r - g > 60) & (r - b > 60)).astype(np.uint8)
    closed = cv2.morphologyEx(red, cv2.MORPH_CLOSE, np.ones((CLOSE_K, CLOSE_K), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(closed, 8)
    clusters = {}
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < MIN_AREA or y > MAX_Y:
            continue
        clusters[i] = (x, y, w, h)
    return labels, clusters


def main():
    img = cv2.imread(str(SRC))
    if img is None:
        raise FileNotFoundError(SRC)
    labels, clusters = detect_clusters(img)
    print(f"{len(clusters)} annotation clusters detected")

    canvas = img.copy()
    for number, seeds in sorted(BUILDING_SEEDS.items()):
        pts = []
        for sx, sy in seeds:
            hits = [(w * h, i) for i, (x, y, w, h) in clusters.items()
                    if x <= sx <= x + w and y <= sy <= y + h]
            if not hits:
                print(f"  !! building {number}: no cluster at seed {(sx, sy)}")
                continue
            # Building 2 sits inside building 1's outline, so its seed falls in
            # both bounding boxes -- the tightest cluster is the intended one.
            _, i = min(hits)
            ys, xs = np.where(labels == i)
            pts.append(np.column_stack([xs, ys]))
        if not pts:
            continue
        hull = cv2.convexHull(np.vstack(pts))
        cv2.polylines(canvas, [hull], True, BLUE, 7, cv2.LINE_AA)

        # number badge at the hull's top-left
        cx, cy = hull[:, 0, 0].min(), hull[:, 0, 1].min()
        cv2.circle(canvas, (int(cx) - 26, int(cy) - 26), 30, BLUE, -1)
        label = str(number)
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 1.1, 3)
        cv2.putText(canvas, label, (int(cx) - 26 - tw // 2, int(cy) - 26 + th // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.1, WHITE, 3, cv2.LINE_AA)
        print(f"  building {number:2}: hull {len(hull)} pts, "
              f"bbox x[{hull[:,0,0].min()},{hull[:,0,0].max()}] "
              f"y[{hull[:,0,1].min()},{hull[:,0,1].max()}]")

    cv2.imwrite(str(DST), canvas, [cv2.IMWRITE_JPEG_QUALITY, 92])
    print(f"\nwrote {DST}")


if __name__ == "__main__":
    main()
