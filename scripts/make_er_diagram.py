#!/usr/bin/env python3
"""Draw docs/img/er_diagram.png (entity-relationship diagram) with matplotlib."""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

OUT = Path(__file__).resolve().parents[1] / "docs" / "img" / "er_diagram.png"

TABLES = {
    "brands":      (0.5, 9.2, ["PK brand_id", "name (UQ)", "country"]),
    "products":    (4.3, 9.2, ["PK product_id", "FK brand_id", "sku (UQ)", "name", "colorway",
                               "retail_price  CHECK > 0", "release_date"]),
    "drops":       (8.4, 9.2, ["PK drop_id", "FK product_id", "drop_price", "starts_at",
                               "ends_at  CHECK > starts_at", "max_per_user", "status  CHECK in (...)"]),
    "sizes":       (12.6, 9.2, ["PK size_id", "us_size (UQ)"]),
    "inventory":   (12.6, 5.6, ["PK,FK drop_id", "PK,FK size_id", "initial_stock", "stock  CHECK >= 0",
                               "version", "CHECK stock <= initial"]),
    "users":       (0.5, 5.4, ["PK user_id", "username (UQ)", "email (UQ)", "created_at", "is_verified"]),
    "orders":      (4.3, 5.4, ["PK order_id", "FK user_id", "FK drop_id", "status  CHECK in (...)",
                               "created_at", "UQ (order_id, drop_id)"]),
    "order_items": (8.4, 5.0, ["PK,FK order_id", "PK size_id", "FK (order_id, drop_id)",
                               "FK (drop_id, size_id)", "quantity  CHECK > 0", "unit_price"]),
    "payments":    (4.3, 1.9, ["PK payment_id", "FK order_id (UQ)", "amount", "status",
                               "idempotency_key (UQ)", "created_at"]),
    "audit_log":   (12.6, 1.9, ["PK log_id", "event_type", "entity", "entity_id", "details (JSONB)",
                               "created_at"]),
}
W, LH, HH = 3.2, 0.32, 0.45

# (from, to, label_from, label_to)  "from" is the "one" side
RELS = [
    ("brands", "products", "1", "N"),
    ("products", "drops", "1", "N"),
    ("drops", "inventory", "1", "N"),
    ("sizes", "inventory", "1", "N"),
    ("users", "orders", "1", "N"),
    ("drops", "orders", "1", "N"),
    ("orders", "order_items", "1", "N"),
    ("inventory", "order_items", "1", "N"),
    ("orders", "payments", "1", "1"),
]


def box_geom(name):
    x, ytop, cols = TABLES[name]
    h = HH + LH * len(cols) + 0.1
    return x, ytop - h, W, h


def anchor(a, b):
    ax, ay, aw, ah = box_geom(a)
    bx, by, bw, bh = box_geom(b)
    acx, acy, bcx, bcy = ax + aw / 2, ay + ah / 2, bx + bw / 2, by + bh / 2
    if abs(acx - bcx) > abs(acy - bcy) * 1.2:
        p1 = (ax + aw, acy) if bcx > acx else (ax, acy)
        p2 = (bx, bcy) if bcx > acx else (bx + bw, bcy)
    else:
        p1 = (acx, ay) if bcy < acy else (acx, ay + ah)
        p2 = (bcx, by + bh) if bcy < acy else (bcx, by)
    return p1, p2


def main():
    fig, ax = plt.subplots(figsize=(16.5, 10))
    ax.set_xlim(0, 16.3); ax.set_ylim(-1.0, 9.6); ax.axis("off")
    for a, b, la, lb in RELS:
        (x1, y1), (x2, y2) = anchor(a, b)
        ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                    arrowprops=dict(arrowstyle="-", color="#666666", lw=1.4,
                                    connectionstyle="arc3,rad=0.0"), zorder=1)
        ax.text(x1 + (x2 - x1) * 0.1, y1 + (y2 - y1) * 0.1 + 0.12, la, fontsize=11, color="#191919",
                fontweight="bold", ha="center", zorder=3)
        ax.text(x1 + (x2 - x1) * 0.9, y1 + (y2 - y1) * 0.9 + 0.12, lb, fontsize=11, color="#191919",
                fontweight="bold", ha="center", zorder=3)
    for name, (x, ytop, cols) in TABLES.items():
        bx, by, bw, bh = box_geom(name)
        ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0,rounding_size=0.08",
                                    fc="white", ec="#191919", lw=1.3, zorder=2))
        ax.add_patch(FancyBboxPatch((bx, ytop - HH), bw, HH, boxstyle="round,pad=0,rounding_size=0.08",
                                    fc="#257de0", ec="#191919", lw=1.3, zorder=2))
        ax.text(bx + bw / 2, ytop - HH / 2, name, ha="center", va="center", color="white",
                fontsize=12, fontweight="bold", zorder=3)
        for i, c in enumerate(cols):
            weight = "bold" if c.startswith("PK") else "normal"
            color = "#257de0" if "FK" in c else "#191919"
            ax.text(bx + 0.12, ytop - HH - LH * (i + 0.75), c, fontsize=9.2, color=color,
                    fontweight=weight, zorder=3, family="DejaVu Sans")
    ax.text(0.5, -0.8, "PK = primary key (bold)   FK = foreign key (blue)   UQ = unique   "
                       "1 / N = cardinality", fontsize=10, color="#666666")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT, dpi=150, bbox_inches="tight", facecolor="white")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
