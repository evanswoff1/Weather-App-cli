from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter

try:
    from urllib3.util.retry import Retry
except Exception:
    Retry = None

WEATHERAPI_BASE = "https://api.weatherapi.com/v1"
CURRENT_URL = f"{WEATHERAPI_BASE}/current.json"
FORECAST_URL = f"{WEATHERAPI_BASE}/forecast.json"
SEARCH_URL = f"{WEATHERAPI_BASE}/search.json"

@dataclass(frozen=True)
class WeatherNow:
    city_display: str
    country: str
    temp_f: float
    temp_c: float
    feelslike_f: float
    feelslike_c: float
    condition: str
    wind_mph: float
    wind_kph: float
    wind_dir: str
    humidity: int
    last_updated: str

@dataclass(frozen=True)
class ForecastDay:
    date: str
    condition: str
    max_f: float
    min_f: float
    max_c: float
    min_c: float
    daily_chance_of_rain: Optional[int]
    totalprecip_in: Optional[float]
    totalprecip_mm: Optional[float]

@dataclass(frozen=True)
class ForecastResult:
    city_display: str
    country: str
    days: int
    forecast_days: List[ForecastDay]

# -------------------------
# Caching (memory TTL)
# -------------------------
_MEM_CURRENT: Dict[Tuple[str, float], Tuple[float, WeatherNow]] = {}
_MEM_FORECAST: Dict[Tuple[str, int, float], Tuple[float, ForecastResult]] = {}

def _normalize_city_query(q: str) -> str:
    return " ".join(q.strip().split()).lower()

def _require_api_key() -> str:
    key = os.getenv("WEATHERAPI_KEY")
    if not key:
        raise RuntimeError("WEATHERAPI_KEY environment variable not set. On Windows PowerShell: setx WEATHERAPI_KEY \"your_key\" then reopen terminal.")
    return key

def _make_session(retry_total: int = 1) -> requests.Session:
    s = requests.Session()
    
    if Retry is None:
        return s
    
    retry = Retry(total = retry_total, connect = retry_total, read = retry_total, status = retry_total, backoff_factor = 0.5, status_forcelist = (500, 502, 503, 504), allowed_methods = frozenset(["GET"]), raise_on_status = False)
    
    adapter = HTTPAdapter(max_retries = retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s

def _maybe_enable_disk_cache(cache_mode: str, cache_ttl_s: int) -> None:
    if cache_mode != "disk":
        return
    
    try:
        import requests_cache
    except Exception as e:
        raise RuntimeError("Disk cache requested but requests-cache is not installed. \n" "Install it with:\n" "  pip install requests-cache") from e
    
    requests_cache.install_cache(cache_name = "weatherapi_cache", backend = "sqlite", expire_after = cache_ttl_s, allowable_methods = ("GET",))

def _supports_unicode(stream) -> bool:
    enc = getattr(stream, "encoding", None) or ""
    return "utf" in enc.lower()

def _use_color(color_mode: str) -> bool:
    color_mode = color_mode.lower()
    if color_mode == "never":
        return False
    if color_mode == "always":
        return True
    return bool(sys.stdout.isatty())

def _colorize(text: str, color_code: str, enable: bool) -> str:
    if not enable:
        return text
    return f"\033[{color_code}m{text}\033[0m"

def _temp_color_code_f(temp_f: float) -> str:
    if temp_f <= 32:
        return "36"
    if temp_f >= 85:
        return "31"
    return "0"

def _temp_color_code_c(temp_c: float) -> str:
    if temp_c <= 0:
        return "36"
    if temp_c >= 29:
        return "31"
    return "0"

def _request_json(url: str, params: Dict[str, Any], *, timeout_s: float, session: requests.Session) -> Tuple[int, Any]:
    try:
        r = session.get(url, params = params, timeout = timeout_s)
    except requests.exceptions.Timeout as e:
        raise RuntimeError(f"Network timeout after {timeout_s}s. Try a larger --timeout value.") from e
    except requests.exceptions.ConnectionError as e:
        raise RuntimeError("Network connection error. Check your internet connection and try again.") from e
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"Request error: {e}") from e
    
    status = r.status_code
    
    if r.status_code == 401:
        raise RuntimeError("WeatherAPI rejected your key (401). Check WEATHERAPI_KEY.")
    if r.status_code == 429:
        raise RuntimeError("Rate limited by WeatherAPI (429). Try again in a bit.")
    
    try:
        data = r.json()
    except ValueError:
        if status >= 400:
            raise RuntimeError(f"WeatherAPI request failed ({r.status_code}) and returned non-JSON response.")
        raise RuntimeError("WeatherAPI returned non-JSON response.")
    return status, data

def _search_suggestions(city_query: str, *, timeout_s: float, session: requests.Session) -> List[str]:
    api_key = _require_api_key()
    status, data = _request_json(SEARCH_URL, {"key": api_key, "q": city_query}, timeout_s = timeout_s, session = session)
    if status >= 400 or not isinstance(data, list):
        return []
    
    suggestions: List[str] = []
    for item in data[:5]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        region = str(item.get("region", "")).strip()
        country = str(item.get("country", "")).strip()
        label = ", ".join([p for p in [name, region, country] if p])
        if label:
            suggestions.append(label)
    return suggestions

def _hint_with_suggestions(city_query: str, suggestions: List[str]) -> str:
    base = (
            "Location not found or ambiguous. Try formats like:\n"
            " - \"Boston, MA\"\n"
            " - \"Springfield, IL\"\n"
            " - \"London, UK\"\n"
            " - \"Paris, FR\""
            )
    if not suggestions:
        return base
    sug_lines = "\n".join([f"  - {s}" for s in suggestions])
    return f"{base}\n\nDid you mean:\n{sug_lines}"

def _parse_current(data: Any) -> WeatherNow:
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected response from WeatherAPI (not a JSON object).")
    
    try:
        loc = data["location"]
        cur = data["current"]
        
        if not isinstance(loc, dict) or not isinstance(cur, dict):
            raise TypeError("location/current not objects")
        
        name = str(loc.get("name", "")).strip()
        region = str(loc.get("region", "")).strip()
        country = str(loc.get("country", "")).strip()
        
        condition_obj = cur.get("condition", {})
        condition = str(condition_obj.get("text", "")).strip()
        
        city_display = f"{name}, {region}".strip(", ")
        
        return WeatherNow(city_display = city_display or name or "Unknown location", country = country, temp_f = float(cur["temp_f"]), temp_c = float(cur["temp_c"]), feelslike_f = float(cur["feelslike_f"]), feelslike_c = float(cur["feelslike_c"]), condition = condition or "Unknown", wind_mph = float(cur.get("wind_mph", 0.0)), wind_kph = float(cur.get("wind_kph", 0.0)), wind_dir = str(cur.get("wind_dir", "")).strip(), humidity = int(cur.get("humidity", 0)), last_updated = str(cur.get("last_updated", "")).strip())
    except (KeyError, TypeError, ValueError) as e:
        keys = sorted(list(data.keys()))[:10] if isinstance(data, dict) else []
        raise RuntimeError(f"Unexpected response format from WeatherAPI. Top-level keys: {keys}") from e

def _parse_forecast(data: Any, days: int) -> ForecastResult:
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected response from WeatherAPI (not a JSON object).")
    
    try:
        loc = data["location"]
        fc = data["forecast"]
        if not isinstance(loc, dict) or not isinstance(fc, dict):
            raise TypeError("location/forecast not objects")
        
        name = str(loc.get("name", "")).strip()
        region = str(loc.get("region", "")).strip()
        country = str(loc.get("country", "")).strip()
        city_display = f"{name}, {region}".strip(", ")
        
        fc_days = fc["forecastday"]
        if not isinstance(fc_days, list):
            raise TypeError("forecastday not list")
        
        out_days: List[ForecastDay] = []
        for item in fc_days[:days]:
            if not isinstance(item, dict):
                continue
            date = str(item.get("date", "")).strip()
            day = item.get("day", {})
            if not isinstance(day, dict):
                continue
            
            cond_obj = day.get("condition", {})
            condition = str(cond_obj.get("text", "")).strip() if isinstance(cond_obj, dict) else "Unknown"
            
            max_f = float(day.get("maxtemp_f", 0.0))
            min_f = float(day.get("mintemp_f", 0.0))
            max_c = float(day.get("maxtemp_c", 0.0))
            min_c = float(day.get("mintemp_c", 0.0))
            
            chance_rain = day.get("daily_chance_of_rain")
            if chance_rain is None:
                chance_val = None
            else:
                try:
                    chance_val = int(chance_rain)
                except Exception:
                    chance_val = None
            
            precip_in = day.get("totalprecip_in")
            precip_mm = day.get("totalprecip_mm")
            try:
                precip_in_f = float(precip_in) if precip_in is not None else None
            except Exception:
                precip_in_f = None
            try:
                precip_mm_f = float(precip_mm) if precip_mm is not None else None
            except Exception:
                precip_mm_f = None
            
            out_days.append(ForecastDay(date = date, condition = condition or "Unknown", max_f = max_f, min_f = min_f, max_c = max_c, min_c = min_c, daily_chance_of_rain = chance_val, totalprecip_in = precip_in_f, totalprecip_mm = precip_mm_f))
        
        if not out_days:
            raise RuntimeError("Forecast response did not contain any forecast days.")
        
        return ForecastResult(city_display = city_display or name or "Unknown location", country = country, days = min(days, len(out_days)), forecast_days = out_days)
    
    except (KeyError, TypeError, ValueError) as e:
        keys = sorted(list(data.keys()))[:10] if isinstance(data, dict) else []
        raise RuntimeError("Unexpected forecast response format from WeatherAPI. Top-level keys: {keys}") from e

def fetch_current(city_query: str, *, cache_mode: str = "memory", timeout_s: float = 8.0, cache_ttl_s: int = 60, session: Optional[requests.Session] = None) -> WeatherNow:
    _require_api_key()
    
    if cache_mode == "off":
        cache_ttl_s = 0
    
    if cache_mode == "memory" and cache_ttl_s > 0:
        ck = (_normalize_city_query(city_query), float(timeout_s))
        cached = _MEM_CURRENT.get(ck)
        if cached:
            expires, value = cached
            if time.time() < expires:
                return value
            _MEM_CURRENT.pop(ck, None)
    
    s = session or _make_session(retry_total = 1)
    api_key = _require_api_key()
    status, data = _request_json(CURRENT_URL, {"key": api_key, "q": city_query}, timeout_s = timeout_s, session = s)
    
    if status in (400, 404):
        msg = ""
        if isinstance(data, dict):
            msg = str(data.get("error", {}).get("message", "")).strip()
        suggestions = _search_suggestions(city_query, timeout_s = timeout_s, session = s)
        raise RuntimeError((msg + "\n" if msg else "") + _hint_with_suggestions(city_query, suggestions))
    
    if status >= 400:
        raise RuntimeError(f"WeatherAPI request failed ({status}).")
    
    w = _parse_current(data)
    
    if cache_mode == "memory" and cache_ttl_s > 0:
        ck = (_normalize_city_query(city_query), float(timeout_s))
        _MEM_CURRENT[ck] = (time.time() + cache_ttl_s, w)
    
    return w

def fetch_forecast(city_query: str, *, days: int = 7, cache_mode: str = "memory", timeout_s: float = 8.0, cache_ttl_s: int = 180, session: Optional[requests.Session] = None) -> ForecastResult:
    _require_api_key()
    
    if days < 1:
        raise RuntimeError("--days must be >= 1")
    if days > 10:
        raise RuntimeError("--days must be <= 10 (WeatherAPI forecast endpoint supports up to 10 days on many plans).")
    
    if cache_mode == "off":
        cache_ttl_s = 0
    
    if cache_mode == "memory" and cache_ttl_s > 0:
        ck = (_normalize_city_query(city_query), int(days), float(timeout_s))
        cached = _MEM_FORECAST.get(ck)
        if cached:
            expires, value = cached
            if time.time() < expires:
                return value
            _MEM_FORECAST.pop(ck, None)
    
    s = session or _make_session(retry_total = 1)
    api_key = _require_api_key()
    status, data = _request_json(FORECAST_URL, {"key": api_key, "q": city_query, "days": days}, timeout_s = timeout_s, session = s)
    
    if status in (400, 404):
        msg = ""
        if isinstance(data, dict):
            msg = str(data.get("error", {}).get("message", "")).strip()
        suggestions = _search_suggestions(city_query, timeout_s = timeout_s, session = s)
        raise RuntimeError((msg + "\n" if msg else "") + _hint_with_suggestions(city_query, suggestions))
    
    if status >= 400:
        raise RuntimeError(f"WeatherAPI request failed ({status}).")
    
    fr = _parse_forecast(data, days)
    
    if cache_mode == "memory" and cache_ttl_s > 0:
        ck = (_normalize_city_query(city_query), int(days), float(timeout_s))
        _MEM_FORECAST[ck] = (time.time() + cache_ttl_s, fr)
    
    return fr

def format_current(w: WeatherNow, units: str, *, simple: bool = False, color_mode: str = "auto") -> str:
    units = units.lower()
    use_unicode = _supports_unicode(sys.stdout)
    use_color = _use_color(color_mode)
    
    if units == "c":
        temp_val = w.temp_c
        feels_val = w.feelslike_c
        temp = f"{temp_val:.1f}°C"
        feels = f"{feels_val:.1f}°C"
        wind = f"{w.wind_kph:.0f} kph {w.wind_dir}".strip()
        code = _temp_color_code_c(temp_val)
    else:
        temp_val = w.temp_f
        feels_val = w.feelslike_f
        temp = f"{temp_val:.1f}°F"
        feels = f"{feels_val:.1f}°F"
        wind = f"{w.wind_mph:.0f} mph {w.wind_dir}".strip()
        code = _temp_color_code_f(temp_val)
    
    temp = _colorize(temp, code, enable = use_color and code != "0")
    
    place = f"{w.city_display}{', ' + w.country if w.country else ''}".strip()
    
    if simple:
        return f"{place}: {temp}"
    
    if _supports_unicode(sys.stdout):
        sep1, sep2 = " — ", " • "
    else:
        sep1, sep2 = " - ", " | "
    
    line1 = f"{place}{sep1}{temp} (feels {feels}){sep2}{w.condition}"
    line2 = f"Wind: {wind}{sep2}Humidity: {w.humidity}%"
    if w.last_updated:
        line2 += f"{sep2}Updated: {w.last_updated}"
    return f"{line1}\n{line2}"

def format_forecast(fr: ForecastResult, units: str, *, color_mode: str = "auto") -> str:
    units = units.lower()
    use_unicode = _supports_unicode(sys.stdout)
    use_color = _use_color(color_mode)
    
    place = f"{fr.city_display}{', ' + fr.country if fr.country else ''}".strip()
    header = f"{place} - {fr.days}-day forecast"
    
    rows: List[str] = []
    for d in fr.forecast_days:
        dow = ""
        try:
            dow = datetime.strptime(d.date, "%Y-%m-%d").strftime("%a")
        except Exception:
            dow = "Day"
        
        if units == "c":
            hi = d.max_c
            lo = d.min_c
            hi_s = f"{hi:.0f}°C"
            lo_s = f"{lo:.0f}°C"
            code = _temp_color_code_c(hi)
        
        else:
            hi = d.max_f
            lo = d.min_f
            hi_s = f"{hi:.0f}°F"
            lo_s = f"{lo:.0f}°F"
            code = _temp_color_code_f(hi)
        
        hi_s = _colorize(hi_s, code, enable = use_color and code != "0")
        
        rain = ""
        if d.daily_chance_of_rain is not None:
            rain = f"{d.daily_chance_of_rain:>3d}%"
        else:
            rain = "  - "
        
        if use_unicode:
            row = f"{dow} {d.date}  {hi_s}/{lo_s}  {d.condition}  rain:{rain}"
        else:
            row = f"{dow} {d.date}  {hi_s}/{lo_s}  {d.condition}  rain:{rain}"
        rows.append(row)
    
    return header + "\n" + "\n".join(rows)

def current_to_json(w: WeatherNow, units: str) -> str:
    d = asdict(w)
    units = units.lower()
    d["units_selected"] = units
    d["temp_selected"] = w.temp_c if units == "c" else w.temp_f
    d["feelslike_selected"] = w.feelslike_c if units == "c" else w.feelslike_f
    return json.dumps(d, ensure_ascii = False)

def forecast_to_json(fr: ForecastResult, units: str) -> str:
    d = asdict(fr)
    d["units_selected"] = units.lower()
    return json.dumps(d, ensure_ascii = False)

def _get_field_value_current(w: WeatherNow, field: str, units: str) -> str:
    field = field.strip().lower()
    units = units.lower()
    
    if field == "temp":
        return f"{w.temp_c:.1f}" if units == "c" else f"{w.temp_f:.1f}"
    if field == "feelslike":
        return f"{w.feelslike_c:.1f}" if units == "c" else f"{w.feelslike_f}"
    if field == "condition":
        return w.condition
    if field == "humidity":
        return str(w.humidity)
    if field == "wind":
        return f"{w.wind_kph:.0f} {w.wind_dir}".strip() if units == "c" else f"{w.wind_mph:.0f} {w.wind_dir}".strip()
    if hasattr(w, field):
        return str(getattr(w, field))
    
    raise RuntimeError(f"Unknown field: {field}. Try: temp, feelslike, condition, humkidity, wind, last_updated, city_display, country.")

def _render_template(fmt: str, w: WeatherNow, units: str) -> str:
    replacements = {"temp": _get_field_value_current(w, "temp", units), "feelslike": _get_field_value_current(w, "feelslike", units), "condition": w.condition, "humidity": str(w.humidity), "wind": _get_field_value_current(w, "wind", units), "city": w.city_display, "country": w.country, "updated": w.last_updated, "unit": "C" if units.lower() == "c" else "F"}
    out = fmt
    for k, v in replacements.items():
        out = out.replace("{" + k + "}", v)
    return out

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description = "Weather CLI (WeatherAPI): current by default, optional forecast mode.")
    parser.add_argument("city", help = "City name")
    parser.add_argument("--units", choices = ["f", "c"], default = "f", help = "Temperature units (default: f).")
    parser.add_argument("--timeout", type = float, default = 8.0, help = "HTTP timeout in seconds (default: 8.0)")
    
    # Output modes
    parser.add_argument("--quiet", action = "store_true", help = "Print only the temperature value (no labels).")
    parser.add_argument("--json", action = "store_true", help = "Print JSON output (useful for piping into other tools).")
    parser.add_argument("--simple", action = "store_true", help = "One-line human output (place + temp only).")
    
    # Scriptability
    parser.add_argument("--field", type = str, default = None, help = "Print a single field (current mode only).")
    parser.add_argument("--format", type = str, default = None, help = "Template output (current mode only). Example: --format '{city}: {temp}°{unit} {condition}'")
    
    # Forecast option
    parser.add_argument("--forecast", action = "store_true", help = "Show forecast instead of current weather.")
    parser.add_argument("--days", type = int, default = 7, help = "Forecast days (1-10). Used with --forecast. Default: 7.")
    
    # Watch mode
    parser.add_argument("--watch", type = int, default = 0, help = "Refresh every N seconds (0 disables).")
    
    # Cache controls
    parser.add_argument("--cache", choices = ["off", "memory", "disk"], default = "memory", help = "Cache mode: off, memory (per run), or disk (persists across runs). Default: memory")
    parser.add_argument("--cache-ttl", type = int, default = 60, help = "Cache TTL in seconds (default: 60).")
    
    # Color
    parser.add_argument("--color", choices = ["auto", "always", "never"], default = "auto", help = "Colorize temperatures (default: auto).")
    
    args = parser.parse_args(argv)
    
    exclusive = [bool(args.quiet), bool(args.json), bool(args.field), bool(args.format)]
    if sum(exclusive) > 1:
        print("Error: --quiet, --json, --field, and --format are mutually exclusive.", file = sys.stderr)
        return 2
    
    if args.forecast and (args.quiet or args.simple or args.field or args.format):
        print("Error: In --forecast mode, use default output or --json (quiet/simple/field/format are current-only).", file = sys.stderr)
        return 2
    
    if args.cache == "disk":
        try:
            _maybe_enable_disk_cache("disk", max(0, int(args.cache_ttl)))
        except Exception as e:
            print(f"Error: {e}", file = sys.stderr)
            return 2
    
    session = _make_session(retry_total = 1)
    
    def render_once() -> int:
        if args.forecast:
            fr = fetch_forecast(args.city, days = int(args.days), timeout_s = float(args.timeout), cache_mode = args.cache, cache_ttl_s = max(0, int(args.cache_ttl)), session = session)
            if args.json:
                print(forecast_to_json(fr, args.units))
            else:
                print(format_forecast(fr, args.units, color_mode = args.color))
            return 0
        
        w = fetch_current(args.city, timeout_s = float(args.timeout), cache_mode = args.cache, cache_ttl_s = max(0, int(args.cache_ttl)), session = session)
        
        if args.json:
            print(current_to_json(w, args.units))
            return 0
        
        if args.quiet:
            value = w.temp_c if args.units == "c" else w.temp_f
            print(f"{value:.1f}")
            return 0
        
        if args.field:
            print(_get_field_value_current(w, args.field, args.units))
            return 0
        
        if args.format:
            print(_render_template(args.format, w, args.units))
            return 0
    
        print(format_current(w, args.units, simple = bool(args.simple), color_mode = args.color))
        return 0
    
    try:
        if args.watch and args.watch > 0:
            while True:
                rc = render_once()
                if rc != 0:
                    return rc
                time.sleep(int(args.watch))
        else:
            return render_once()
    except KeyboardInterrupt:
        return 0
    except Exception as e:
        print(f"Error: {e}", file = sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())