# API для тиммейта (кратко)

База: `http://127.0.0.1:8000` локально, `http://<tailscale-ip>:8000` по Tailscale. Swagger: `/docs`.
Ответы — JSON в UTF-8. Авторизации нет.

## Эндпоинты

| Метод | Путь | Что делает |
|---|---|---|
| GET | `/health` | проверка, что сервис жив |
| POST | `/api/analyses` | запускает анализ и **сразу** возвращает результат (обычно 30–60 с; ставь таймаут клиента ≥ 3–5 мин) |
| GET | `/api/analyses` | список анализов (кратко, новые первыми) |
| GET | `/api/analyses/{analysis_id}` | полный результат |
| GET | `/api/analyses/{analysis_id}/images/{before\|after\|mask}.png` | картинки |
| GET | `/api/areas/{area_id}/latest` | последний результат по области |
| GET | `/api/demo` | сохранённый реальный пример (Дадия, Греция), работает без интернета |
| GET | `/api/demo/images/{before\|after\|mask}.png` | картинки демо |

## Запрос

```json
{
  "area_id": "field-1",
  "geometry": { "type": "Polygon", "coordinates": [[[26.0,41.05],[26.1,41.05],[26.1,41.12],[26.0,41.12],[26.0,41.05]]] },
  "before": { "from": "2023-07-15", "to": "2023-08-18" },
  "after":  { "from": "2023-09-01", "to": "2023-09-25" }
}
```
- Координаты **[lon, lat]** (сначала долгота), WGS84, кольцо замкнуто.
- `area_id`: латиница, цифры, `_ . -`, до 64 символов.
- Площадь до 200 км² (настраивается). `before` должен закончиться раньше начала `after`.

## Ответ — GeoJSON FeatureCollection (+ доп. поля на верхнем уровне)

```jsonc
{
  "type": "FeatureCollection",
  "analysis_id": "20261128T135927-7a2951db",
  "area_id": "field-1",
  "status": "changes_detected",        // | "no_changes" | "insufficient_data"
  "message": "Найдены изменения.",
  "valid_pixel_percent": 100.0,        // доля пикселей области, чистых в ОБОИХ периодах
  "before": { "from": "...", "to": "...", "dates": ["2023-07-19"],
              "scenes": [{ "date": "2023-07-19", "scene_ids": ["S2B_T35TMF_..."], "clear_percent_over_area": 100.0, "pixel_percent": 100.0 }] },
  "after":  { ...то же... },
  "thresholds": { "dnbr_burn": 0.27, "ndvi_before_vegetated": 0.3, "dndvi_loss": 0.25, "min_area_ha": 0.5, ... },
  "summary": { "possible_burn": { "count": 15, "area_ha": 5640.18 }, "vegetation_loss": { "count": 3, "area_ha": 2.4 } },
  "images": {
    "before": { "url": "/api/analyses/<id>/images/before.png",
                "bounds": [west, south, east, north],
                "leaflet_bounds": [[south, west], [north, east]], "crs": "EPSG:4326" },
    "after": {...}, "mask": {...}
  },
  "features": [
    {
      "type": "Feature",
      "id": "<analysis_id>-1",           // -1 = самый большой объект
      "geometry": { "type": "Polygon", "coordinates": [[[lon, lat], ...]] },
      "properties": {
        "id": "<analysis_id>-1",
        "area_id": "field-1",
        "class": "possible_burn",        // | "vegetation_loss"
        "area_ha": 5587.68,
        "mean_dndvi": 0.4494,            // NDVI_до − NDVI_после (>0 = растительности стало меньше)
        "mean_dnbr": 0.6852,             // NBR_до − NBR_после
        "before_date": "2023-07-19",     // дата снимка, из которого взята большая часть пикселей объекта
        "after_date": "2023-09-14",
        "pixel_count": 139845,
        "note": "текст-пояснение на русском"
      }
    }
  ]
}
```

### Как понимать
- `status = insufficient_data` → пригодных пикселей < 60%. **Это не «изменений нет»**, это «не видно» (облака и т. п.). `features` будет пустым. Покажи пользователю `message`.
- `status = no_changes` → данных хватило, изменений выше порогов нет.
- `possible_burn` — признак гари (а не подтверждённый пожар).
- `vegetation_loss` — растительности стало меньше. **На полях это часто обычная уборка урожая / покос / вспашка.** Не подписывай это в UI как пожар.
- Картинки: PNG в сетке EPSG:4326. Для Leaflet: `L.imageOverlay(url, leaflet_bounds)`. Для MapLibre/Mapbox image source: `coordinates` = [[w,n],[e,n],[e,s],[w,s]]. Маска: красный — гарь, жёлтый — потеря растительности, серый — нет данных, прозрачный — без изменений.
- URL картинок относительные — добавь базовый адрес сервиса.

## Ошибки
| Код | Когда |
|---|---|
| 400 | площадь больше лимита, кривой полигон, периоды в неправильном порядке, дата в будущем |
| 404 | нет такого анализа / области |
| 422 | неверный JSON (например, перепутаны lat/lon → широта вне ±90), нет сцен за период |
| 502 | внешний STAC / S3 недоступен (после повторов) |

Тело ошибки: `{"detail": "текст на русском"}` (для 422 от валидации — список ошибок).
