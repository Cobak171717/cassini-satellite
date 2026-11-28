// Пример клиента для .NET 8+ (System.Net.Http.Json, System.Text.Json).
// Использование:
//   var client = new SatelliteClient("http://127.0.0.1:8000");
//   var fc = await client.AnalyzeAsync("field-1", ring, ("2023-07-15","2023-08-18"), ("2023-09-01","2023-09-25"));
//   foreach (var f in fc.Features) Console.WriteLine($"{f.Properties.Class} {f.Properties.AreaHa} га");

using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Serialization;

public sealed class SatelliteClient
{
    private readonly HttpClient _http;

    public SatelliteClient(string baseUrl)
    {
        // Анализ идёт синхронно и занимает ~30–60 с, поэтому таймаут большой.
        _http = new HttpClient { BaseAddress = new Uri(baseUrl), Timeout = TimeSpan.FromMinutes(5) };
    }

    /// <param name="ring">Замкнутое кольцо полигона, каждая точка [lon, lat] (сначала долгота!).</param>
    public async Task<AnalysisResult> AnalyzeAsync(string areaId, double[][] ring,
        (string From, string To) before, (string From, string To) after, CancellationToken ct = default)
    {
        var request = new AnalysisRequest(
            areaId,
            new PolygonGeometry("Polygon", new[] { ring }),
            new Period(before.From, before.To),
            new Period(after.From, after.To));

        using var resp = await _http.PostAsJsonAsync("/api/analyses", request, ct);
        if (!resp.IsSuccessStatusCode)
        {
            // 400 = неверный запрос (площадь, даты), 422 = неверный JSON / нет сцен, 502 = упал внешний STAC/S3
            var body = await resp.Content.ReadAsStringAsync(ct);
            throw new HttpRequestException($"Satellite API {(int)resp.StatusCode}: {body}");
        }
        return (await resp.Content.ReadFromJsonAsync<AnalysisResult>(cancellationToken: ct))!;
    }

    public Task<AnalysisResult?> GetDemoAsync(CancellationToken ct = default) =>
        _http.GetFromJsonAsync<AnalysisResult>("/api/demo", ct);

    public Task<AnalysisResult?> GetLatestAsync(string areaId, CancellationToken ct = default) =>
        _http.GetFromJsonAsync<AnalysisResult>($"/api/areas/{Uri.EscapeDataString(areaId)}/latest", ct);
}

// ---- запрос ----
public record AnalysisRequest(
    [property: JsonPropertyName("area_id")] string AreaId,
    [property: JsonPropertyName("geometry")] PolygonGeometry Geometry,
    [property: JsonPropertyName("before")] Period Before,
    [property: JsonPropertyName("after")] Period After);

public record PolygonGeometry(
    [property: JsonPropertyName("type")] string Type,
    [property: JsonPropertyName("coordinates")] double[][][] Coordinates);

public record Period(
    [property: JsonPropertyName("from")] string From,
    [property: JsonPropertyName("to")] string To);

// ---- ответ (только основные поля) ----
public record AnalysisResult(
    [property: JsonPropertyName("analysis_id")] string AnalysisId,
    [property: JsonPropertyName("area_id")] string AreaId,
    [property: JsonPropertyName("status")] string Status,          // changes_detected | no_changes | insufficient_data
    [property: JsonPropertyName("message")] string Message,
    [property: JsonPropertyName("valid_pixel_percent")] double ValidPixelPercent,
    [property: JsonPropertyName("images")] Dictionary<string, ImageInfo> Images,
    [property: JsonPropertyName("features")] List<ChangeFeature> Features);

public record ImageInfo(
    [property: JsonPropertyName("url")] string Url,
    [property: JsonPropertyName("bounds")] double[] Bounds);          // [west, south, east, north]

public record ChangeFeature(
    [property: JsonPropertyName("id")] string Id,
    [property: JsonPropertyName("geometry")] JsonElement Geometry,    // GeoJSON Polygon, [lon, lat]
    [property: JsonPropertyName("properties")] ChangeProperties Properties);

public record ChangeProperties(
    [property: JsonPropertyName("id")] string Id,
    [property: JsonPropertyName("area_id")] string AreaId,
    [property: JsonPropertyName("class")] string Class,              // possible_burn | vegetation_loss
    [property: JsonPropertyName("area_ha")] double AreaHa,
    [property: JsonPropertyName("mean_dndvi")] double MeanDndvi,
    [property: JsonPropertyName("mean_dnbr")] double MeanDnbr,
    [property: JsonPropertyName("before_date")] string BeforeDate,
    [property: JsonPropertyName("after_date")] string AfterDate);
