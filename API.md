# API for the teammate (short version)

Base URL: `http://127.0.0.1:8000` locally, `http://<tailscale-ip>:8000` over Tailscale. Swagger: `/docs`.
Responses are UTF-8 JSON. There is no authentication.

## Endpoints

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | liveness check |
| POST | `/api/analyses` | runs an analysis and returns the result **right away** (usually 30–60 s; set the client timeout to ≥ 3–5 min) |
| GET | `/api/analyses` | list of analyses (summary, newest first) |
| GET | `/api/analyses/{analysis_id}` | full result |
| GET | `/api/analyses/{analysis_id}/images/{before\|after\|mask}.png` | images |
| GET | `/api/areas/{area_id}/latest` | latest result for an area |
| GET | `/api/demo` | saved real example (Dadia, Greece), works offline |
| GET | `/api/demo/images/{before\|after\|mask}.png` | demo images |

## Request

```json
{
  "area_id": "field-1",
  "geometry": { "type": "Polygon", "coordinates": [[[26.0,41.05],[26.1,41.05],[26.1,41.12],[26.0,41.12],[26.0,41.05]]] },
  "before": { "from": "2023-07-15", "to": "2023-08-18" },
  "after":  { "from": "2023-09-01", "to": "2023-09-25" }
}
```
- Coordinates are **[lon, lat]** (longitude first), WGS84, closed ring.
- `area_id`: Latin letters, digits, `_ . -`, up to 64 characters.
- Area up to 200 km² (configurable). `before` must end before `after` starts.

## Response: GeoJSON FeatureCollection (+ extra top-level fields)

```jsonc
{
  "type": "FeatureCollection",
  "analysis_id": "20261128T135927-7a2951db",
  "area_id": "field-1",
  "status": "changes_detected",        // | "no_changes" | "insufficient_data"
  "message": "Changes detected.",
  "valid_pixel_percent": 100.0,        // share of area pixels that are clear in BOTH periods
  "before": { "from": "...", "to": "...", "dates": ["2023-07-19"],
              "scenes": [{ "date": "2023-07-19", "scene_ids": ["S2B_T35TMF_..."], "clear_percent_over_area": 100.0, "pixel_percent": 100.0 }] },
  "after":  { ...same... },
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
      "id": "<analysis_id>-1",           // -1 = largest object
      "geometry": { "type": "Polygon", "coordinates": [[[lon, lat], ...]] },
      "properties": {
        "id": "<analysis_id>-1",
        "area_id": "field-1",
        "class": "possible_burn",        // | "vegetation_loss"
        "area_ha": 5587.68,
        "mean_dndvi": 0.4494,            // NDVI_before − NDVI_after (>0 = less vegetation)
        "mean_dnbr": 0.6852,             // NBR_before − NBR_after
        "before_date": "2023-07-19",     // date of the scene most of the object's pixels came from
        "after_date": "2023-09-14",
        "pixel_count": 139845,
        "note": "human-readable explanation"
      }
    }
  ]
}
```

### How to read it
- `status = insufficient_data` → fewer than 60% usable pixels. **This is not "no changes"**, it means "cannot see" (clouds etc.). `features` is empty. Show `message` to the user.
- `status = no_changes` → enough data, no changes above the thresholds.
- `possible_burn` is a burn-scar indicator, not a confirmed fire.
- `vegetation_loss` means vegetation decreased. **On fields this is often a normal harvest / mowing / ploughing.** Do not label it as a fire in the UI.
- Images are PNGs on an EPSG:4326 grid. Leaflet: `L.imageOverlay(url, leaflet_bounds)`. MapLibre/Mapbox image source: `coordinates` = [[w,n],[e,n],[e,s],[w,s]]. Mask colours: red = burn, yellow = vegetation loss, grey = no data, transparent = no change.
- Image URLs are relative: prepend the service base URL.

## Errors
| Code | When |
|---|---|
| 400 | area above the limit, invalid polygon, periods in the wrong order, date in the future |
| 404 | no such analysis / area |
| 422 | invalid JSON (e.g. lat/lon swapped → latitude outside ±90), no scenes for a period |
| 502 | upstream STAC / S3 unavailable (after retries) |

Error body: `{"detail": "text"}` (for 422 validation errors it is a list of errors).
