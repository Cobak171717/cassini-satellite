"""Конвейер анализа изменений между двумя периодами."""
from __future__ import annotations

import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image
from rasterio.enums import Resampling
from rasterio.warp import calculate_default_transform, reproject
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry

from . import sentinel
from .config import settings
from .geo import Grid, aoi_mask, make_grid, round_coords, to_wgs84, vectorize
from .indices import CLASS_BURN, CLASS_NAMES, CLASS_VEG_LOSS, classify, nbr, ndvi, scl_clear_mask

log = logging.getLogger(__name__)

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

NOTE_BURN = (
    "Возможная гарь: резкий рост dNBR на месте, где раньше была растительность. "
    "Это спутниковый признак, а не подтверждённый пожар."
)
NOTE_VEG_LOSS = (
    "Потеря растительности (падение NDVI). Это может быть обычная уборка урожая, покос, "
    "вспашка или вырубка — не считать пожаром без дополнительной проверки."
)


class AnalysisInputError(ValueError):
    """Ошибка во входных данных (API -> 400)."""


@dataclass
class PeriodComposite:
    bands: dict[str, np.ndarray]   # отражение по каналам, NaN где нет данных
    valid: np.ndarray              # пригодный пиксель (по SCL и каналам)
    date_idx: np.ndarray           # индекс даты в used (-1 = нет)
    used: list[dict]               # [{date, scene_ids, pixel_percent}]
    display: dict[str, np.ndarray]  # RGB для картинки (с подложкой из лучшей сцены)


def _build_period(date_from: str, date_to: str, bbox: list[float], grid: Grid, aoi: np.ndarray) -> PeriodComposite:
    acqs = sentinel.search(bbox, date_from, date_to)[: settings.max_candidate_dates]
    if not acqs:
        raise sentinel.NoScenesError(f"Нет сцен Sentinel-2 за период {date_from}..{date_to}")

    # 1) Читаем только SCL (дёшево) и считаем долю чистых пикселей ИМЕННО над областью.
    with ThreadPoolExecutor(max_workers=6) as ex:
        scls = list(ex.map(lambda a: sentinel.read_scl(a, grid), acqs))
    n_aoi = max(int(aoi.sum()), 1)
    clear = [scl_clear_mask(s) & aoi for s in scls]
    order = sorted(range(len(acqs)), key=lambda i: -int(clear[i].sum()))
    log.info("Период %s..%s: чистота над областью %s", date_from, date_to,
             [(acqs[i].date, round(100 * clear[i].sum() / n_aoi, 1)) for i in order])

    # 2) Попиксельный композит: лучшая дата, затем дозаполнение следующими.
    bands = {b: np.full(grid.shape, np.nan, dtype="float32") for b in sentinel.REFLECTANCE_BANDS}
    filled = np.zeros(grid.shape, dtype=bool)
    date_idx = np.full(grid.shape, -1, dtype="int16")
    used: list[dict] = []
    display = None
    for i in order:
        if len(used) >= settings.max_composite_dates:
            break
        new = clear[i] & ~filled
        if not new.any():
            continue
        refl = sentinel.read_reflectance(acqs[i], grid)
        if display is None:
            display = {b: refl[b].copy() for b in ("red", "green", "blue")}
        ok = np.all([np.isfinite(refl[b]) for b in sentinel.REFLECTANCE_BANDS], axis=0)
        take = new & ok
        for b in sentinel.REFLECTANCE_BANDS:
            bands[b][take] = refl[b][take]
        date_idx[take] = len(used)
        filled |= take
        used.append({
            "date": acqs[i].date,
            "scene_ids": acqs[i].scene_ids,
            "clear_percent_over_area": round(float(100 * clear[i].sum() / n_aoi), 2),
            "pixel_percent": round(float(100 * take.sum() / n_aoi), 2),
        })
        if 100 * filled.sum() / n_aoi >= settings.composite_target_percent:
            break

    if display is None:  # всё в облаках: покажем хотя бы лучшую сцену
        refl = sentinel.read_reflectance(acqs[order[0]], grid, bands=("red", "green", "blue"))
        display = refl
    else:  # там, где композит пустой, — подложка из лучшей сцены
        for b in ("red", "green", "blue"):
            hole = ~filled
            display[b] = np.where(hole, display[b], bands[b])
    return PeriodComposite(bands, filled, date_idx, used, display)


# ---------- картинки ----------

def _to_wgs84_raster(arrs: list[np.ndarray], grid: Grid, resampling: Resampling, fill):
    w, s, e, n = grid.bounds
    dst_t, dw, dh = calculate_default_transform(grid.crs, "EPSG:4326", grid.width, grid.height, w, s, e, n)
    outs = []
    for a in arrs:
        dst = np.full((dh, dw), fill, dtype=a.dtype)
        reproject(a, dst, src_transform=grid.transform, src_crs=grid.crs, dst_transform=dst_t,
                  dst_crs="EPSG:4326", resampling=resampling, src_nodata=fill, dst_nodata=fill)
        outs.append(dst)
    bounds = [dst_t.c, dst_t.f + dh * dst_t.e, dst_t.c + dw * dst_t.a, dst_t.f]  # [west, south, east, north]
    return outs, bounds


def _rgb_png(display: dict[str, np.ndarray], grid: Grid, path: Path) -> list[float]:
    rgb = [np.nan_to_num(display[b], nan=0.0).astype("float32") for b in ("red", "green", "blue")]
    (r, g, b), bounds = _to_wgs84_raster(rgb, grid, Resampling.bilinear, np.float32(0))
    img = np.stack([r, g, b], axis=-1)
    img = np.clip(img / 0.25, 0, 1) ** (1 / 1.4)
    Image.fromarray((img * 255).astype("uint8"), "RGB").save(path, optimize=True)
    return bounds


def _mask_png(classes: np.ndarray, valid: np.ndarray, aoi: np.ndarray, grid: Grid, path: Path) -> list[float]:
    code = np.zeros(grid.shape, dtype="uint8")       # 0 = прозрачно
    code[aoi & ~valid] = 3                            # нет данных
    code[classes == CLASS_VEG_LOSS] = 2
    code[classes == CLASS_BURN] = 1
    (c,), bounds = _to_wgs84_raster([code], grid, Resampling.nearest, np.uint8(0))
    palette = np.array([[0, 0, 0, 0], [230, 30, 30, 220], [255, 200, 0, 200], [128, 128, 128, 110]], dtype="uint8")
    Image.fromarray(palette[c], "RGBA").save(path, optimize=True)
    return bounds


# ---------- основной вызов ----------

def new_analysis_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]


def run_analysis(area_id: str, geom_wgs84: BaseGeometry, before: tuple[str, str], after: tuple[str, str],
                 analysis_id: str | None = None, out_dir: Path | None = None) -> dict:
    t = settings.thresholds
    analysis_id = analysis_id or new_analysis_id()
    out_dir = out_dir or settings.results_dir
    grid, geom_utm = make_grid(geom_wgs84, settings.pixel_size_m)
    aoi = aoi_mask(grid, geom_utm)
    bbox = list(geom_wgs84.bounds)

    pb = _build_period(*before, bbox, grid, aoi)
    pa = _build_period(*after, bbox, grid, aoi)

    nd_b, nd_a = ndvi(pb.bands["nir"], pb.bands["red"]), ndvi(pa.bands["nir"], pa.bands["red"])
    nb_b, nb_a = nbr(pb.bands["nir"], pb.bands["swir22"]), nbr(pa.bands["nir"], pa.bands["swir22"])
    valid = pb.valid & pa.valid & aoi
    n_aoi = int(aoi.sum())
    valid_pct = round(float(100.0 * valid.sum() / max(n_aoi, 1)), 2)

    classes, dndvi, dnbr = classify(nd_b, nd_a, nb_b, nb_a, valid, t)

    features = []
    status = "insufficient_data"
    message = (f"Пригодных пикселей {valid_pct}% < {t.min_valid_percent}% (облака/тени/снег/вода/нет данных). "
               "Результат ненадёжен, изменения не вычислялись. Попробуйте расширить периоды.")
    if valid_pct >= t.min_valid_percent:
        for cls, poly_utm, pix in vectorize(classes, grid, geom_utm, t.min_area_ha * 10_000, t.simplify_tolerance_m):
            m = pix & valid
            fid = ""
            bd = pb.used[int(np.bincount(pb.date_idx[m][pb.date_idx[m] >= 0]).argmax())]["date"]
            ad = pa.used[int(np.bincount(pa.date_idx[m][pa.date_idx[m] >= 0]).argmax())]["date"]
            geom = round_coords(mapping(to_wgs84(poly_utm, grid.crs)))
            features.append({
                "type": "Feature",
                "id": fid,
                "geometry": geom,
                "properties": {
                    "id": fid,
                    "area_id": area_id,
                    "class": CLASS_NAMES[cls],
                    "area_ha": round(poly_utm.area / 10_000, 2),
                    "mean_dndvi": round(float(np.nanmean(dndvi[m])), 4),
                    "mean_dnbr": round(float(np.nanmean(dnbr[m])), 4),
                    "before_date": bd,
                    "after_date": ad,
                    "pixel_count": int(m.sum()),
                    "note": NOTE_BURN if cls == CLASS_BURN else NOTE_VEG_LOSS,
                },
            })
        features.sort(key=lambda f: -f["properties"]["area_ha"])
        for n, f in enumerate(features, start=1):  # нумерация после сортировки: -1 = самый большой
            f["id"] = f["properties"]["id"] = f"{analysis_id}-{n}"
        status = "changes_detected" if features else "no_changes"
        message = ("Найдены изменения." if features else
                   "Достаточно данных, изменений выше порогов не найдено.")

    summary = {}
    for name in CLASS_NAMES.values():
        fs = [f for f in features if f["properties"]["class"] == name]
        summary[name] = {"count": len(fs), "area_ha": round(sum(f["properties"]["area_ha"] for f in fs), 2)}

    # картинки
    img_dir = out_dir / analysis_id
    img_dir.mkdir(parents=True, exist_ok=True)
    bounds = _rgb_png(pb.display, grid, img_dir / "before.png")
    _rgb_png(pa.display, grid, img_dir / "after.png")
    _mask_png(classes, valid, aoi, grid, img_dir / "mask.png")
    w, s, e, n = [round(v, 7) for v in bounds]
    images = {
        name: {
            "url": f"/api/analyses/{analysis_id}/images/{name}.png",
            "bounds": [w, s, e, n],
            "leaflet_bounds": [[s, w], [n, e]],
            "crs": "EPSG:4326",
        }
        for name in ("before", "after", "mask")
    }

    result = {
        "type": "FeatureCollection",
        "analysis_id": analysis_id,
        "area_id": area_id,
        "status": status,
        "message": message,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "valid_pixel_percent": valid_pct,
        "area_km2": round(geom_utm.area / 1e6, 3),
        "before": {"from": before[0], "to": before[1], "dates": [u["date"] for u in pb.used], "scenes": pb.used},
        "after": {"from": after[0], "to": after[1], "dates": [u["date"] for u in pa.used], "scenes": pa.used},
        "thresholds": t.as_dict(),
        "summary": summary,
        "source": {
            "stac_url": settings.stac_url,
            "collection": settings.collection,
            "pixel_size_m": settings.pixel_size_m,
            "processing_crs": grid.crs.to_string(),
            "reflectance": "DN * 0.0001 - 0.1 (scale/offset из STAC raster:bands, применён один раз)",
        },
        "definitions": {
            "dndvi": "NDVI_before - NDVI_after (положительное = растительности стало меньше)",
            "dnbr": "NBR_before - NBR_after, NBR = (NIR-SWIR2)/(NIR+SWIR2)",
            "coordinates": "WGS84 (EPSG:4326), порядок [lon, lat]",
        },
        "notes": [NOTE_VEG_LOSS],
        "images": images,
        "geometry_input": round_coords(mapping(geom_wgs84)),
        "features": features,
    }
    save_result(result, out_dir)
    return result


def save_result(result: dict, out_dir: Path | None = None) -> Path:
    out_dir = out_dir or settings.results_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{result['analysis_id']}.geojson"
    p.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def load_result(analysis_id: str) -> dict | None:
    if not ID_RE.match(analysis_id):
        return None
    p = settings.results_dir / f"{analysis_id}.geojson"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def list_results() -> list[dict]:
    out = []
    if not settings.results_dir.exists():
        return out
    for p in settings.results_dir.glob("*.geojson"):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        out.append({k: r.get(k) for k in ("analysis_id", "area_id", "status", "created_at", "valid_pixel_percent", "summary")}
                   | {"before_dates": r.get("before", {}).get("dates"), "after_dates": r.get("after", {}).get("dates")})
    out.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return out
