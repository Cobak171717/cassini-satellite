# Примеры запросов к сервису (Windows PowerShell 5.1 и PowerShell 7).
# Запуск: powershell -ExecutionPolicy Bypass -File examples\powershell\requests.ps1
$base = "http://127.0.0.1:8000"

# 1. Жив ли сервис
Invoke-RestMethod "$base/health"

# 2. Демо без интернета
$demo = Invoke-RestMethod "$base/api/demo"
"demo: status=$($demo.status), объектов=$($demo.features.Count)"

# 3. Новый анализ (координаты [lon, lat]!)
$body = @{
  area_id  = "dadia-test"
  geometry = @{ type = "Polygon"; coordinates = @(,@(@(26.0,41.05),@(26.1,41.05),@(26.1,41.12),@(26.0,41.12),@(26.0,41.05))) }
  before   = @{ from = "2023-07-15"; to = "2023-08-18" }
  after    = @{ from = "2023-09-01"; to = "2023-09-25" }
} | ConvertTo-Json -Depth 10
$r = Invoke-RestMethod -Method Post -Uri "$base/api/analyses" `
      -ContentType "application/json; charset=utf-8" `
      -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 300
"analysis_id=$($r.analysis_id) status=$($r.status) valid=$($r.valid_pixel_percent)%"
$r.features | ForEach-Object { $_.properties } | Select-Object class, area_ha, mean_dnbr, before_date, after_date | Format-Table

# 4. Сохранить GeoJSON и картинки
$r | ConvertTo-Json -Depth 20 | Out-File -Encoding utf8 result.geojson
foreach ($n in "before","after","mask") { Invoke-WebRequest "$base$($r.images.$n.url)" -OutFile "$n.png" -UseBasicParsing }

# 5. Список, по id, последний по области
Invoke-RestMethod "$base/api/analyses" | Format-Table analysis_id, area_id, status, created_at
Invoke-RestMethod "$base/api/analyses/$($r.analysis_id)" | Select-Object analysis_id, status
Invoke-RestMethod "$base/api/areas/dadia-test/latest" | Select-Object analysis_id, status
