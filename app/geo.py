"""Geometry: 20 m UTM grid, area, area mask, raster -> polygons."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from affine import Affine
from pyproj import CRS, Geod, Transformer
from rasterio import features
from shapely.geometry import mapping, shape
from shapely.geometry.base import BaseGeometry
import shapely

_GEOD = Geod(ellps="WGS84")


def geodesic_area_km2(geom_wgs84: BaseGeometry) -> float:
    area, _ = _GEOD.geometry_area_perimeter(geom_wgs84)
    return abs(area) / 1e6


def utm_crs_for(lon: float, lat: float) -> CRS:
    zone = int(math.floor((lon + 180) / 6)) + 1
    return CRS.from_epsg((32600 if lat >= 0 else 32700) + zone)


@dataclass
class Grid:
    crs: CRS
    transform: Affine
    width: int
    height: int

    @property
    def shape(self) -> tuple[int, int]:
        return (self.height, self.width)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        left, top = self.transform.c, self.transform.f
        res = self.transform.a
        return (left, top - self.height * res, left + self.width * res, top)


def make_grid(geom_wgs84: BaseGeometry, pixel_m: float) -> tuple[Grid, BaseGeometry]:
    """Grid in the UTM zone of the area centroid, aligned to pixel_m. Returns the grid and the geometry in UTM."""
    c = geom_wgs84.centroid
    crs = utm_crs_for(c.x, c.y)
    to_utm = Transformer.from_crs(4326, crs, always_xy=True).transform
    g = shapely.transform(geom_wgs84, lambda x, y: to_utm(x, y), interleaved=False)
    minx, miny, maxx, maxy = g.bounds
    minx = math.floor(minx / pixel_m) * pixel_m - pixel_m
    miny = math.floor(miny / pixel_m) * pixel_m - pixel_m
    maxx = math.ceil(maxx / pixel_m) * pixel_m + pixel_m
    maxy = math.ceil(maxy / pixel_m) * pixel_m + pixel_m
    width = int(round((maxx - minx) / pixel_m))
    height = int(round((maxy - miny) / pixel_m))
    return Grid(crs, Affine(pixel_m, 0, minx, 0, -pixel_m, maxy), width, height), g


def aoi_mask(grid: Grid, geom_utm: BaseGeometry) -> np.ndarray:
    """True inside the area (pixel centre inside the polygon)."""
    return features.geometry_mask([mapping(geom_utm)], out_shape=grid.shape, transform=grid.transform, invert=True)


def vectorize(
    classes: np.ndarray,
    grid: Grid,
    geom_utm: BaseGeometry,
    min_area_m2: float,
    simplify_m: float,
):
    """Class mask -> list of (class_value, polygon_utm, pixel_mask). 8-connectivity, area filter, simplification."""
    out = []
    for geom, val in features.shapes(classes, mask=classes > 0, transform=grid.transform, connectivity=8):
        poly = shape(geom)
        if poly.area < min_area_m2:
            continue
        simp = poly.simplify(simplify_m, preserve_topology=True).intersection(geom_utm)
        # Split multipolygons into parts: clients only receive simple Polygons.
        parts = getattr(simp, "geoms", [simp])
        for part in parts:
            if part.geom_type != "Polygon" or part.area < min_area_m2:
                continue
            pix = features.geometry_mask([mapping(part)], out_shape=grid.shape, transform=grid.transform, invert=True)
            pix &= classes == int(val)
            if not pix.any():
                continue
            out.append((int(val), part, pix))
    return out


def to_wgs84(geom: BaseGeometry, crs: CRS) -> BaseGeometry:
    tr = Transformer.from_crs(crs, 4326, always_xy=True).transform  # always_xy => (lon, lat)
    return shapely.transform(geom, lambda x, y: tr(x, y), interleaved=False)


def round_coords(geom_json: dict, ndigits: int = 6) -> dict:
    def r(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            return [round(float(v), ndigits) for v in c]
        return [r(x) for x in c]

    return {**geom_json, "coordinates": r(geom_json["coordinates"])}
