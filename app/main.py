"""HTTP API сервиса поиска изменений по снимкам Sentinel-2."""
from __future__ import annotations

import json
import logging
from datetime import date
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from shapely.geometry import shape
from shapely.validation import explain_validity

from . import analysis
from .config import settings
from .geo import geodesic_area_km2
from .sentinel import NoScenesError, UpstreamError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

class UTF8JSONResponse(JSONResponse):
    # PowerShell 5.1 без charset читает JSON как Latin-1 -> кракозябры.
    media_type = "application/json; charset=utf-8"


app = FastAPI(
    default_response_class=UTF8JSONResponse,
    title="CASSINI Satellite Change Detection",
    version="0.1.0",
    description=(
        "Находит изменения (возможные гари, потерю растительности) между двумя периодами по снимкам "
        "Sentinel-2 L2A и отдаёт GeoJSON (WGS84, [lon, lat]). vegetation_loss может быть обычной уборкой урожая."
    ),
)
@app.exception_handler(StarletteHTTPException)
async def _http_exc(_: Request, exc: StarletteHTTPException):
    return UTF8JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def _validation_exc(_: Request, exc: RequestValidationError):
    return UTF8JSONResponse({"detail": jsonable_encoder(exc.errors())}, status_code=422)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class Period(BaseModel):
    from_: date = Field(alias="from", examples=["2023-07-15"])
    to: date = Field(examples=["2023-08-18"])

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def _order(self):
        if self.from_ > self.to:
            raise ValueError("'from' должен быть не позже 'to'")
        return self


class PolygonGeometry(BaseModel):
    type: Literal["Polygon"]
    coordinates: list[list[list[float]]]

    @field_validator("coordinates")
    @classmethod
    def _coords(cls, v):
        if not v or len(v[0]) < 4:
            raise ValueError("Полигон должен иметь минимум 4 точки (замкнутое кольцо)")
        for ring in v:
            for pt in ring:
                if len(pt) < 2:
                    raise ValueError("Каждая точка — [lon, lat]")
                lon, lat = pt[0], pt[1]
                if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                    raise ValueError(f"Точка {pt} вне диапазона. Порядок координат: [lon, lat]")
        return v


class AnalysisRequest(BaseModel):
    area_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$", examples=["field-1"])
    geometry: PolygonGeometry
    before: Period
    after: Period

    model_config = {
        "json_schema_extra": {
            "examples": [{
                "area_id": "dadia-test",
                "geometry": {"type": "Polygon", "coordinates": [[[26.0, 41.05], [26.1, 41.05], [26.1, 41.12], [26.0, 41.12], [26.0, 41.05]]]},
                "before": {"from": "2023-07-15", "to": "2023-08-18"},
                "after": {"from": "2023-09-01", "to": "2023-09-25"},
            }]
        }
    }


@app.get("/health")
def health():
    return {"status": "ok", "collection": settings.collection, "stac_url": settings.stac_url,
            "max_area_km2": settings.max_area_km2}


@app.post("/api/analyses")
def create_analysis(req: AnalysisRequest):
    geom = shape(req.geometry.model_dump())
    if not geom.is_valid:
        raise HTTPException(400, f"Некорректный полигон: {explain_validity(geom)}")
    area = geodesic_area_km2(geom)
    if area > settings.max_area_km2:
        raise HTTPException(400, f"Площадь {area:.1f} км² больше лимита {settings.max_area_km2} км²")
    if area <= 0:
        raise HTTPException(400, "Нулевая площадь полигона")
    if req.before.to >= req.after.from_:
        raise HTTPException(400, "Период 'before' должен закончиться раньше начала 'after'")
    if req.after.to > date.today():
        raise HTTPException(400, "Период 'after' заканчивается в будущем")
    try:
        return analysis.run_analysis(
            req.area_id, geom,
            (req.before.from_.isoformat(), req.before.to.isoformat()),
            (req.after.from_.isoformat(), req.after.to.isoformat()),
        )
    except NoScenesError as e:
        raise HTTPException(422, str(e)) from e
    except UpstreamError as e:
        raise HTTPException(502, f"Внешний источник данных недоступен: {e}") from e


@app.get("/api/analyses")
def list_analyses():
    return analysis.list_results()


@app.get("/api/analyses/{analysis_id}")
def get_analysis(analysis_id: str):
    r = analysis.load_result(analysis_id)
    if r is None:
        raise HTTPException(404, "Анализ не найден")
    return r


@app.get("/api/analyses/{analysis_id}/images/{name}.png")
def get_image(analysis_id: str, name: Literal["before", "after", "mask"]):
    if not analysis.ID_RE.match(analysis_id):
        raise HTTPException(404, "Не найдено")
    p = settings.results_dir / analysis_id / f"{name}.png"
    if not p.exists():
        raise HTTPException(404, "Картинка не найдена")
    return FileResponse(p, media_type="image/png")


@app.get("/api/areas/{area_id}/latest")
def latest_for_area(area_id: str):
    for item in analysis.list_results():
        if item["area_id"] == area_id:
            return analysis.load_result(item["analysis_id"])
    raise HTTPException(404, f"Для area_id '{area_id}' анализов нет")


DEMO_FILE = settings.examples_dir / "demo.geojson"
DEMO_IMG_DIR = settings.examples_dir / "demo"


@app.get("/api/demo")
def demo():
    """Сохранённый реальный результат (Дадия, Эврос, пожар 2023). Работает без интернета."""
    if not DEMO_FILE.exists():
        raise HTTPException(404, "examples/demo.geojson отсутствует")
    return json.loads(DEMO_FILE.read_text(encoding="utf-8"))


@app.get("/api/demo/images/{name}.png")
def demo_image(name: Literal["before", "after", "mask"]):
    p = DEMO_IMG_DIR / f"{name}.png"
    if not p.exists():
        raise HTTPException(404, "Картинка не найдена")
    return FileResponse(p, media_type="image/png")
