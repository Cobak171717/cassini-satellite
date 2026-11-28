import json

import numpy as np
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import box

from app.config import Thresholds
from app.geo import aoi_mask, make_grid, to_wgs84, utm_crs_for, vectorize
from app.indices import CLASS_BURN, CLASS_VEG_LOSS, classify, dn_to_reflectance, nbr, ndvi, scl_clear_mask
from app.main import app


# ---------- indices ----------

def test_ndvi_values():
    nir = np.array([0.5, 0.3, 0.0, np.nan], dtype="float32")
    red = np.array([0.1, 0.3, 0.0, 0.1], dtype="float32")
    out = ndvi(nir, red)
    assert out[0] == pytest.approx(0.4 / 0.6)
    assert out[1] == pytest.approx(0.0)
    assert np.isnan(out[2])  # 0/0 -> NaN, not an error
    assert np.isnan(out[3])


def test_nbr_and_dnbr_sign():
    nbr_before = nbr(np.array([0.4]), np.array([0.1]))  # healthy forest
    nbr_after = nbr(np.array([0.15]), np.array([0.25]))  # burn scar
    assert nbr_before[0] == pytest.approx(0.6)
    assert (nbr_before - nbr_after)[0] > 0.27


def test_reflectance_offset_applied_once():
    dn = np.array([0, 1000, 1468, 11000], dtype="uint16")
    r = dn_to_reflectance(dn, 0.0001, -0.1, nodata=0)
    assert np.isnan(r[0])
    assert r[1] == pytest.approx(0.0, abs=1e-6)
    assert r[2] == pytest.approx(0.0468)
    assert r[3] == pytest.approx(1.0)


# ---------- cloud mask (SCL) ----------

def test_scl_mask():
    scl = np.arange(12, dtype="uint8")
    m = scl_clear_mask(scl)
    # usable: 2 (dark areas / burn scars), 4 vegetation, 5 bare soil, 7 unclassified
    assert m.tolist() == [False, False, True, False, True, True, False, True, False, False, False, False]


# ---------- classification ----------

def test_classify_burn_vs_loss():
    t = Thresholds()
    nd_b = np.array([0.7, 0.7, 0.2, 0.7, 0.7])
    nd_a = np.array([0.2, 0.3, 0.0, 0.65, 0.2])
    nb_b = np.array([0.6, 0.3, 0.6, 0.6, 0.6])
    nb_a = np.array([0.0, 0.25, 0.0, 0.55, 0.0])
    valid = np.array([True, True, True, True, False])
    cls, dndvi, dnbr = classify(nd_b, nd_a, nb_b, nb_a, valid, t)
    assert cls[0] == CLASS_BURN          # dNBR 0.6, NDVI_before 0.7
    assert cls[1] == CLASS_VEG_LOSS      # NDVI dropped by 0.4, dNBR 0.05
    assert cls[2] == 0                   # high dNBR, but no vegetation before
    assert cls[3] == 0                   # no change
    assert cls[4] == 0                   # invalid pixel (cloud)
    assert dndvi[0] == pytest.approx(0.5)


# ---------- coordinate order ----------

def test_utm_zone_and_coordinate_order():
    assert utm_crs_for(26.05, 41.08).to_epsg() == 32635
    geom = box(26.0, 41.05, 26.1, 41.12)
    grid, g_utm = make_grid(geom, 20)
    back = to_wgs84(g_utm, grid.crs)
    lon, lat = back.exterior.coords[0]
    assert 25.9 < lon < 26.2 and 41.0 < lat < 41.2  # [lon, lat], not [lat, lon]


def test_vectorize_produces_lonlat_polygons_and_filters_small():
    geom = box(26.0, 41.05, 26.02, 41.07)
    grid, g_utm = make_grid(geom, 20)
    aoi = aoi_mask(grid, g_utm)
    classes = np.zeros(grid.shape, dtype="uint8")
    classes[10:30, 10:30] = CLASS_BURN       # 20x20 pixels = 16 ha
    classes[50, 50] = CLASS_VEG_LOSS          # 1 pixel = 0.04 ha -> filtered out
    classes &= aoi.astype("uint8") * 255
    polys = vectorize(classes, grid, g_utm, 5000, 10)
    assert len(polys) == 1
    cls, poly, pix = polys[0]
    assert cls == CLASS_BURN
    assert poly.area / 10_000 == pytest.approx(16, rel=0.05)
    lon, lat = to_wgs84(poly, grid.crs).exterior.coords[0]
    assert 25.99 < lon < 26.03 and 41.04 < lat < 41.08


# ---------- API without network ----------

client = TestClient(app)


def test_health():
    assert client.get("/health").json()["status"] == "ok"


def test_area_limit_400():
    body = {"area_id": "big", "geometry": {"type": "Polygon", "coordinates": [[[20, 40], [22, 40], [22, 42], [20, 42], [20, 40]]]},
            "before": {"from": "2023-07-01", "to": "2023-07-30"}, "after": {"from": "2023-09-01", "to": "2023-09-30"}}
    r = client.post("/api/analyses", json=body)
    assert r.status_code == 400 and "limit" in r.json()["detail"]


def test_latlon_swapped_rejected_422():
    body = {"area_id": "x", "geometry": {"type": "Polygon", "coordinates": [[[41, 100], [41.1, 100], [41.1, 100.1], [41, 100]]]},
            "before": {"from": "2023-07-01", "to": "2023-07-30"}, "after": {"from": "2023-09-01", "to": "2023-09-30"}}
    assert client.post("/api/analyses", json=body).status_code == 422


def test_bad_period_order():
    body = {"area_id": "x", "geometry": {"type": "Polygon", "coordinates": [[[26, 41], [26.01, 41], [26.01, 41.01], [26, 41]]]},
            "before": {"from": "2023-09-01", "to": "2023-09-30"}, "after": {"from": "2023-07-01", "to": "2023-07-30"}}
    assert client.post("/api/analyses", json=body).status_code == 400


def test_demo_offline():
    r = client.get("/api/demo")
    assert r.status_code == 200
    d = r.json()
    assert d["type"] == "FeatureCollection" and d["features"]
    lon, lat = d["features"][0]["geometry"]["coordinates"][0][0]
    assert 25.9 < lon < 26.2 and 41.0 < lat < 41.2
    for k in ("id", "area_id", "class", "area_ha", "mean_dndvi", "mean_dnbr", "before_date", "after_date"):
        assert k in d["features"][0]["properties"]
    assert client.get("/api/demo/images/mask.png").headers["content-type"] == "image/png"


def test_upstream_failure_502(monkeypatch):
    from app import sentinel

    def boom(*a, **k):
        raise sentinel.UpstreamError("STAC search: timeout")

    monkeypatch.setattr(sentinel, "search", boom)
    body = {"area_id": "x", "geometry": {"type": "Polygon", "coordinates": [[[26, 41], [26.01, 41], [26.01, 41.01], [26, 41]]]},
            "before": {"from": "2023-07-01", "to": "2023-07-30"}, "after": {"from": "2023-09-01", "to": "2023-09-30"}}
    r = client.post("/api/analyses", json=body)
    assert r.status_code == 502 and "timeout" in r.json()["detail"]
    assert "charset=utf-8" in r.headers["content-type"]
