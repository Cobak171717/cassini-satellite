"""Real run on the Dadia forest fire (Evros, Greece, 2023), saved to examples/.

Run: .venv/Scripts/python -m scripts.make_demo  [bbox lon_min,lat_min,lon_max,lat_max]
Requires internet. The result is real Sentinel-2 data, not a mock.
"""
import json
import shutil
import sys
import time

from shapely.geometry import box

from app.analysis import run_analysis
from app.config import settings

BBOX = [float(x) for x in (sys.argv[1].split(",") if len(sys.argv) > 1 else "26.00,41.05,26.10,41.12".split(","))]

t0 = time.time()
res = run_analysis("dadia-evros-2023", box(*BBOX), ("2023-07-15", "2023-08-18"), ("2023-09-01", "2023-09-25"))
print(f"done in {time.time() - t0:.1f} s: status={res['status']} valid={res['valid_pixel_percent']}% "
      f"before={res['before']['dates']} after={res['after']['dates']}")
print("summary:", json.dumps(res["summary"], ensure_ascii=False))
for f in res["features"][:8]:
    print("  ", {k: f["properties"][k] for k in ("class", "area_ha", "mean_dndvi", "mean_dnbr", "before_date", "after_date")})

aid = res["analysis_id"]
demo = dict(res)
demo["demo"] = True
demo["demo_note"] = ("Saved result of a real run (Sentinel-2 L2A, Dadia/Evros fire, August 2023). "
                     "This is a validation example on a forest, not on a field.")
demo["images"] = {k: {**v, "url": f"/api/demo/images/{k}.png"} for k, v in res["images"].items()}
settings.examples_dir.mkdir(exist_ok=True)
(settings.examples_dir / "demo.geojson").write_text(json.dumps(demo, ensure_ascii=False, indent=1), encoding="utf-8")
dst = settings.examples_dir / "demo"
dst.mkdir(exist_ok=True)
for n in ("before", "after", "mask"):
    shutil.copy(settings.results_dir / aid / f"{n}.png", dst / f"{n}.png")
print("saved to examples/demo.geojson and examples/demo/*.png, analysis_id =", aid)
