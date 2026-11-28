"""Service settings. Everything is read from environment variables / the .env file."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


def _i(name: str, default: int) -> int:
    return int(os.getenv(name, default))


def _list(name: str, default: str) -> list[str]:
    raw = os.getenv(name, default)
    return [x.strip() for x in raw.split(",") if x.strip()]


@dataclass(frozen=True)
class Thresholds:
    # dNBR above this threshold + vegetation before the event => possible_burn
    dnbr_burn: float = _f("THRESHOLD_DNBR_BURN", 0.27)
    # NDVI "before" above this threshold => the pixel was vegetated
    ndvi_before_vegetated: float = _f("THRESHOLD_NDVI_BEFORE_VEGETATED", 0.3)
    # NDVI drop (NDVI_before - NDVI_after) above this => vegetation_loss
    dndvi_loss: float = _f("THRESHOLD_DNDVI_LOSS", 0.25)
    # minimum polygon area, ha
    min_area_ha: float = _f("MIN_OBJECT_AREA_HA", 0.5)
    # share of usable pixels below which the analysis is considered unreliable, %
    min_valid_percent: float = _f("MIN_VALID_PIXEL_PERCENT", 60.0)
    # geometry simplification tolerance, metres
    simplify_tolerance_m: float = _f("SIMPLIFY_TOLERANCE_M", 10.0)

    def as_dict(self) -> dict:
        return {
            "dnbr_burn": self.dnbr_burn,
            "ndvi_before_vegetated": self.ndvi_before_vegetated,
            "dndvi_loss": self.dndvi_loss,
            "min_area_ha": self.min_area_ha,
            "min_valid_pixel_percent": self.min_valid_percent,
            "simplify_tolerance_m": self.simplify_tolerance_m,
        }


@dataclass(frozen=True)
class Settings:
    host: str = os.getenv("HOST", "127.0.0.1")
    port: int = _i("PORT", 8000)
    cors_origins: list[str] = field(default_factory=lambda: _list("CORS_ORIGINS", "http://localhost:5173,http://localhost:3000"))

    stac_url: str = os.getenv("STAC_URL", "https://earth-search.aws.element84.com/v1")
    # Verified live: in sentinel-2-c1-l2a raw DNs still include +1000, and the STAC scale/offset
    # (0.0001 / -0.1) must be applied exactly once. In the older sentinel-2-l2a the offset is
    # already subtracted from the DNs although the metadata says otherwise -> not used.
    collection: str = os.getenv("STAC_COLLECTION", "sentinel-2-c1-l2a")
    pixel_size_m: float = _f("PIXEL_SIZE_M", 20.0)
    max_area_km2: float = _f("MAX_AREA_KM2", 200.0)
    max_tile_cloud_cover: float = _f("MAX_TILE_CLOUD_COVER", 80.0)
    max_candidate_dates: int = _i("MAX_CANDIDATE_DATES", 8)
    max_composite_dates: int = _i("MAX_COMPOSITE_DATES", 4)
    composite_target_percent: float = _f("COMPOSITE_TARGET_PERCENT", 99.0)

    http_timeout_s: int = _i("HTTP_TIMEOUT_S", 30)
    http_retries: int = _i("HTTP_RETRIES", 3)

    results_dir: Path = BASE_DIR / os.getenv("RESULTS_DIR", "results")  # relative path -> from project root
    examples_dir: Path = BASE_DIR / "examples"

    thresholds: Thresholds = field(default_factory=Thresholds)


settings = Settings()

# SCL classes (Sentinel-2 Scene Classification):
# 0 nodata, 1 saturated/defective, 2 dark area / topographic shadow, 3 cloud shadow,
# 4 vegetation, 5 not vegetated, 6 water, 7 unclassified, 8 cloud medium prob,
# 9 cloud high prob, 10 thin cirrus, 11 snow/ice.
# Class 2 is NOT excluded: fresh burn scars are very dark and are often classified as it.
SCL_VALID_CLASSES = tuple(int(x) for x in _list("SCL_VALID_CLASSES", "2,4,5,7"))
