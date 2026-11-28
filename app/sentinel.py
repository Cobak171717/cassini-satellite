"""STAC scene search and reading COG windows straight onto the target grid."""
from __future__ import annotations

import logging
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT

from .config import settings
from .geo import Grid
from .indices import dn_to_reflectance

log = logging.getLogger(__name__)

# GDAL settings for reading COGs over HTTP: only the needed blocks, timeouts and retries.
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif,.TIF")
os.environ.setdefault("AWS_NO_SIGN_REQUEST", "YES")
os.environ.setdefault("GDAL_HTTP_TIMEOUT", str(settings.http_timeout_s))
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", str(settings.http_retries))
os.environ.setdefault("GDAL_HTTP_RETRY_DELAY", "1")
os.environ.setdefault("GDAL_HTTP_MULTIRANGE", "YES")
os.environ.setdefault("GDAL_HTTP_MERGE_CONSECUTIVE_RANGES", "YES")

REFLECTANCE_BANDS = ("red", "green", "blue", "nir", "swir22")


class UpstreamError(Exception):
    """Upstream data source error (STAC / S3). The API turns it into 502."""


class NoScenesError(Exception):
    """No suitable scene for the period (API -> 422)."""


@dataclass
class Acquisition:
    """One acquisition date: one or more tiles that get mosaicked together."""
    date: str
    items: list = field(default_factory=list)

    @property
    def scene_ids(self) -> list[str]:
        return [it.id for it in self.items]


def _retry(fn, what: str):
    last = None
    for attempt in range(1, settings.http_retries + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("%s: attempt %d/%d failed: %s", what, attempt, settings.http_retries, e)
            time.sleep(min(2 ** attempt, 8))
    raise UpstreamError(f"{what}: {last}")


def search(bbox: list[float], date_from: str, date_to: str) -> list[Acquisition]:
    """Searches scenes and groups them by date (+platform). Sorted by tile cloud cover."""
    from pystac_client import Client
    from pystac_client.stac_api_io import StacApiIO

    def _do():
        io = StacApiIO(timeout=settings.http_timeout_s, max_retries=settings.http_retries)
        client = Client.open(settings.stac_url, stac_io=io)
        return list(
            client.search(
                collections=[settings.collection],
                bbox=bbox,
                datetime=f"{date_from}T00:00:00Z/{date_to}T23:59:59Z",
                query={"eo:cloud_cover": {"lt": settings.max_tile_cloud_cover}},
                max_items=200,
            ).items()
        )

    items = _retry(_do, "STAC search")
    groups: dict[tuple, Acquisition] = defaultdict(lambda: Acquisition(date=""))
    for it in items:
        d = it.datetime.date().isoformat()
        key = (d, it.properties.get("platform", ""))
        groups[key].date = d
        groups[key].items.append(it)
    acqs = list(groups.values())
    acqs.sort(key=lambda a: np.mean([it.properties.get("eo:cloud_cover", 100) for it in a.items]))
    return acqs


def _asset_scaling(item, key: str) -> tuple[float, float, int]:
    a = item.assets[key].to_dict()
    rb = (a.get("raster:bands") or [{}])[0]
    return float(rb.get("scale", 1.0)), float(rb.get("offset", 0.0)), int(rb.get("nodata", 0))


def _read_one(href: str, grid: Grid, resampling: Resampling, nodata: int) -> np.ndarray:
    def _do():
        with rasterio.open(href) as src:
            with WarpedVRT(
                src,
                crs=grid.crs,
                transform=grid.transform,
                width=grid.width,
                height=grid.height,
                resampling=resampling,
                src_nodata=nodata,
                nodata=nodata,
            ) as vrt:
                return vrt.read(1)

    return _retry(_do, f"read {href.rsplit('/', 1)[-1]}")


def read_scl(acq: Acquisition, grid: Grid) -> np.ndarray:
    """SCL on the grid; tiles of the same date are mosaicked (first non-nodata value wins)."""
    out = np.zeros(grid.shape, dtype="uint8")
    for it in acq.items:
        arr = _read_one(it.assets["scl"].href, grid, Resampling.nearest, 0)
        fill = (out == 0) & (arr != 0)
        out[fill] = arr[fill]
    return out


def read_reflectance(acq: Acquisition, grid: Grid, bands=REFLECTANCE_BANDS) -> dict[str, np.ndarray]:
    """Reflectance (float32, NaN = nodata) for the requested bands on the grid, with tile mosaicking."""
    jobs = [(b, it) for b in bands for it in acq.items]

    def job(arg):
        b, it = arg
        scale, offset, nodata = _asset_scaling(it, b)
        dn = _read_one(it.assets[b].href, grid, Resampling.average, nodata)
        return b, dn_to_reflectance(dn, scale, offset, nodata)

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(job, jobs))
    out = {b: np.full(grid.shape, np.nan, dtype="float32") for b in bands}
    for b, arr in results:
        fill = np.isnan(out[b]) & ~np.isnan(arr)
        out[b][fill] = arr[fill]
    return out
