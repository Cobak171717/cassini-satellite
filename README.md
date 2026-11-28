# CASSINI: change detection on Sentinel-2 imagery

The service takes an area (a GeoJSON polygon) and two periods, "before" and "after". It fetches free Sentinel-2 L2A imagery, finds **possible burn scars** and **vegetation loss**, and returns polygons as GeoJSON (WGS84, `[lon, lat]`), plus three images: "before", "after" and the change mask.

The API format for the teammate is in **[API.md](API.md)**.

## Quick start (Windows)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env        # optional: defaults are used without .env
.venv\Scripts\python run.py   # ← the single start command
```
Then open http://127.0.0.1:8000/docs (Swagger) or http://127.0.0.1:8000/api/demo.

Tests: `.venv\Scripts\python -m pytest -q`
Regenerate the demo (needs internet): `.venv\Scripts\python -m scripts.make_demo`

## How it works (in plain words)

1. **Scene search.** STAC catalogue `https://earth-search.aws.element84.com/v1`, collection `sentinel-2-c1-l2a`, no keys needed. Scenes with tile cloud cover ≥ 80% are dropped right away.
2. **Read only a window.** The imagery is stored as COG (Cloud-Optimized GeoTIFF). GDAL reads only the blocks over the area, directly onto a common 20 m grid (UTM zone of the area centroid). 10 m bands are averaged to 20 m, SCL uses nearest neighbour. If the area spans several tiles, tiles of the same date are mosaicked.
3. **Pick the clearest dates over the area itself.** For each candidate date only the SCL layer is read first (cheap), and the share of clear pixels *inside the polygon* is computed. Whole-tile cloud cover is not the main criterion. The best date is taken, and gaps (clouds) are filled with pixels from the next dates. The result is a per-pixel composite of at most 4 dates.
4. **Mask.** A pixel is usable if its SCL class is 2, 4, 5 or 7. Clouds (8, 9, 10), shadows (3), snow (11), water (6) and nodata/defective (0, 1) are excluded. A pixel is analysed only if it is clear **in both** periods. Class 2 ("dark areas") is deliberately *kept*: fresh burn scars are very dark and SCL often puts them in that class.
5. **Indices.** NDVI = (NIR−Red)/(NIR+Red), NBR = (NIR−SWIR2)/(NIR+SWIR2) (B08, B04, B12). dNBR = NBR_before − NBR_after, dNDVI = NDVI_before − NDVI_after.
6. **Classes** (thresholds in `.env`):
   - `possible_burn`: dNBR > 0.27 **and** NDVI_before > 0.3 (there was vegetation before);
   - `vegetation_loss`: NDVI dropped by more than 0.25, but it is not a burn.
7. **Polygons.** The mask is vectorised (8-connectivity). Objects smaller than 0.5 ha are dropped, outlines are simplified with a 10 m tolerance and clipped to the area. Multipolygons are split into separate Polygons.
8. **Quality check.** If fewer than 60% of pixels are usable, the response gets `status: "insufficient_data"`, **not** "no changes".
9. The result is saved to `results/{id}.geojson`, images to `results/{id}/*.png`.

### ⚠️ About `vegetation_loss`
An NDVI drop on a field is **most often a harvest**, mowing or ploughing, not a fire or a disaster. The service says so in the `note` of every such object and in the result's `notes`. Do not call it a fire in the UI. Even `possible_burn` is only a satellite indicator, not a confirmed fire.

### About scale/offset (verified live, not guessed)
earth-search has two Sentinel-2 L2A collections. I read the same point of the same scene (2023-08-05, tile 35TMF) from both:

| collection | raw DN (median) | metadata |
|---|---|---|
| `sentinel-2-l2a` (old) | ~468 | scale 0.0001, offset −0.1, **but** `earthsearch:boa_offset_applied: true`: the offset is already subtracted |
| `sentinel-2-c1-l2a` | ~1468 | scale 0.0001, offset −0.1 (also written in the COG itself) |

Applying the offset from the metadata of the old collection would subtract it a second time. So the service uses `sentinel-2-c1-l2a`: `reflectance = DN × 0.0001 − 0.1`, applied once, DN = 0 → nodata. The values are taken from each asset's `raster:bands`. Assets: `red` (B04, 10 m), `green`, `blue`, `nir` (B08, 10 m), `swir22` (B12, 20 m), `scl` (20 m).

## Validation on a real fire (Dadia forest, Evros, Greece, 2023)

This is **a forest, not a field**. The example is only a check that the algorithm finds a real burn scar.

- bbox `26.00,41.05,26.10,41.12` (~65 km²), before: 2023-07-15..2023-08-18, after: 2023-09-01..2023-09-25.
- Selected dates: **before 2023-07-19**, **after 2023-09-14** (both 100% clear over the area).
- Found: `possible_burn` ≈ **5640 ha** (15 objects, the main one 5588 ha, mean dNBR 0.69), `vegetation_loss` ≈ 2.4 ha.
- The PNGs show it: "before" is green forest, "after" is almost entirely brown and burnt except the north-west corner. The mask matches: the north-west corner, roads and clearings are not marked. The August 2023 Evros fire burned > 90,000 ha with Dadia at its centre, so 87% of the bbox is plausible. The area did not need to be moved.
- The result is saved in `examples/demo.geojson` (+ `examples/demo/*.png`) and served by `GET /api/demo` without internet.

Also checked: a cloudy "after" period 2023-09-04..2023-09-07 gives 9.7% usable pixels → `insufficient_data`.

**Not verified:** behaviour on farm fields (thresholds were not calibrated for harvests), an area across several tiles (the mosaicking code exists but was not run on a real tile boundary), long-running operation under load.

## Request examples

- PowerShell: [`examples/powershell/requests.ps1`](examples/powershell/requests.ps1)
- C# (HttpClient, .NET 8): [`examples/csharp/SatelliteClient.cs`](examples/csharp/SatelliteClient.cs)

Short PowerShell version:
```powershell
$body = @{
  area_id  = "field-1"
  geometry = @{ type = "Polygon"; coordinates = @(,@(@(26.0,41.05),@(26.1,41.05),@(26.1,41.12),@(26.0,41.12),@(26.0,41.05))) }
  before   = @{ from = "2023-07-15"; to = "2023-08-18" }
  after    = @{ from = "2023-09-01"; to = "2023-09-25" }
} | ConvertTo-Json -Depth 10
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/analyses -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 300
```

Short C# version:
```csharp
var client = new SatelliteClient("http://127.0.0.1:8000");
double[][] ring = { new[]{26.0,41.05}, new[]{26.1,41.05}, new[]{26.1,41.12}, new[]{26.0,41.12}, new[]{26.0,41.05} }; // [lon, lat]
var result = await client.AnalyzeAsync("field-1", ring, ("2023-07-15","2023-08-18"), ("2023-09-01","2023-09-25"));
Console.WriteLine($"{result.Status}: {result.Features.Count} objects");
```

## Access for the teammate over Tailscale

By default the service listens only on `127.0.0.1`, i.e. it is reachable only from this computer. **There is no authentication, so do not expose it to the public internet.**

1. Both of you install Tailscale and join the same network (tailnet).
2. Find your Tailscale IP: `tailscale ip -4` (looks like `100.x.y.z`).
3. In `.env` set `HOST=100.x.y.z`. Prefer this IP over `0.0.0.0`: the service then does not listen on Wi-Fi or other networks.
4. Allow the port **for the Tailscale network only** (PowerShell as administrator):
   ```powershell
   New-NetFirewallRule -DisplayName "CASSINI satellite API (Tailscale only)" `
     -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow `
     -RemoteAddress 100.64.0.0/10 -InterfaceAlias "Tailscale"
   ```
   Check the adapter name with `Get-NetAdapter | Where-Object InterfaceDescription -like "*Tailscale*"`. To remove the rule: `Remove-NetFirewallRule -DisplayName "CASSINI satellite API (Tailscale only)"`.
5. If React calls the service **directly from the browser**, add its origin to `CORS_ORIGINS` in `.env` (e.g. `http://100.a.b.c:5173`). If requests go through the .NET backend, CORS is not needed.
6. Restart `run.py`. The teammate opens `http://100.x.y.z:8000/docs`.

Do not use `tailscale funnel`: it exposes the service to the public internet.

## Settings (`.env`)
All parameters with descriptions are in [`.env.example`](.env.example): host/port, CORS, collection, area limit (200 km²), HTTP timeouts and retries (30 s, 3 attempts), thresholds, SCL classes.

## Layout
```
app/config.py     settings and thresholds
app/indices.py    NDVI/NBR, SCL mask, classification (no network, covered by tests)
app/geo.py        20 m grid, area, raster → polygons
app/sentinel.py   STAC search, COG window reads, tile mosaicking, retries
app/analysis.py   pipeline, composite, PNGs, saving
app/main.py       FastAPI
scripts/make_demo.py  real run for examples/demo.geojson
tests/            unit tests
```
