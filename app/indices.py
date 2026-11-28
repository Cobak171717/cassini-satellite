"""Чистая математика без сети: индексы, маски SCL, классификация. Покрыто юнит-тестами."""
from __future__ import annotations

import numpy as np

from .config import SCL_VALID_CLASSES, Thresholds

CLASS_NONE = 0
CLASS_BURN = 1
CLASS_VEG_LOSS = 2
CLASS_NAMES = {CLASS_BURN: "possible_burn", CLASS_VEG_LOSS: "vegetation_loss"}


def dn_to_reflectance(dn: np.ndarray, scale: float, offset: float, nodata: int = 0) -> np.ndarray:
    """DN -> отражение. offset применяется один раз; nodata -> NaN."""
    out = dn.astype("float32") * np.float32(scale) + np.float32(offset)
    out[dn == nodata] = np.nan
    return out


def normalized_difference(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """(a - b) / (a + b); при нулевом знаменателе или NaN -> NaN."""
    a = a.astype("float32")
    b = b.astype("float32")
    denom = a + b
    with np.errstate(divide="ignore", invalid="ignore"):
        out = (a - b) / denom
    out[~np.isfinite(out) | (denom == 0)] = np.nan
    return out


def ndvi(nir: np.ndarray, red: np.ndarray) -> np.ndarray:
    return normalized_difference(nir, red)


def nbr(nir: np.ndarray, swir2: np.ndarray) -> np.ndarray:
    return normalized_difference(nir, swir2)


def scl_clear_mask(scl: np.ndarray, valid_classes=SCL_VALID_CLASSES) -> np.ndarray:
    """True там, где пиксель пригоден (не nodata, не облако, не тень, не снег, не вода)."""
    return np.isin(scl, np.asarray(valid_classes, dtype=scl.dtype))


def classify(
    ndvi_before: np.ndarray,
    ndvi_after: np.ndarray,
    nbr_before: np.ndarray,
    nbr_after: np.ndarray,
    valid: np.ndarray,
    t: Thresholds,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Возвращает (classes uint8, dndvi, dnbr). dndvi = NDVI_до - NDVI_после (>0 = потеря)."""
    dnbr = nbr_before - nbr_after
    dndvi = ndvi_before - ndvi_after
    ok = valid & np.isfinite(dnbr) & np.isfinite(dndvi)
    burn = ok & (dnbr > t.dnbr_burn) & (ndvi_before > t.ndvi_before_vegetated)
    loss = ok & (dndvi > t.dndvi_loss) & ~burn
    classes = np.zeros(valid.shape, dtype="uint8")
    classes[burn] = CLASS_BURN
    classes[loss] = CLASS_VEG_LOSS
    return classes, dndvi, dnbr
