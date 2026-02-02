# Weather CLI (WeatherAPI)

A small, script-friendly command-line weather app powered by WeatherAPI.

- **Default** current conditions for a city name
- Optional **7-day forecast**
- Output modes for humans and scripts: `--simple`, `--quiet`, `--json`, `--field`, `--format`
- Optional disk caching with `requests-cache`

## Requirements

- Python 3.10+
- A WeatherAPI key

## Setup

### 1) Install dependencies

If running from source:

```bash
pip install -r requirements.txt
```

Or with `pyproject.toml` (recommended):

```bash
pip install .
```

### 2) Set your API key

**Windows PowerShell (persist):**
```powershell
setx WEATHERAPI_KEY "YOUR_KEY"
```
Then **open a new terminal**.

**Windows PowerShell (session only):**
```powershell
$env:WEATHERAPI_KEY = "YOUR_KEY"
```

**macOS/Linux (session):**
```bash
export WEATHERAPI_KEY = "YOUR_KEY"
```

## Usage

### Current weather (default)

```bash
weather "Boston, MA"
```

### Forecast (7-day)

```bash
weather "Boston, MA" --forecast --days 7
```

### Units

```bash
weather "London, UK" --units c
```

### Script-friendly modes

Just the temperature number:
```bash
weather "Boston, MA" --quiet
```

JSON output:
```bash
weather "Boston, MA" --json
weather "Boston, MA" --forecast --json
```

Single field:
```bash
weather "Boston, MA" --field condition
```

Template output:
```bash
weather "Boston, MA" --format '{city}: {temp}°{unit} {condition}'
```

### Caching

Memory cache (default, per run):
```bash
weather "Boston, MA" --cache memory --cache-ttl 60
```

Disk cache (persists across runs):
```bash
pip install "weatherapi-cli[disk]"
weather "Boston, MA" --cache disk --cache-ttl 120
```

## Development

Run directly:
```bash
python weather.py "Boston, MA"
```

## License

MIT. See `LICENSE`.