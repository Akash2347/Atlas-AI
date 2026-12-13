# AMD Token Lab

Atlas can use AMD Token Lab as the independently selectable SQL-generation provider. The existing local Qwen schema/result path, Gemini path, NVIDIA path, SQL verification, execution, charts and pivots are unchanged.

## Windows PowerShell setup

Copy the example configuration and fill in the AMD values without replacing the existing `.env`:

```powershell
Copy-Item .env.example .env -ErrorAction Stop
```

Set these values in `.env`:

```text
AMD_API_KEY=your-token-lab-key
AMD_BASE_URL=https://api.tokenlab.amd.com/v1
AMD_MODEL=your-token-lab-model-id
SQL_GENERATION_PROVIDER=amd
```

The model ID is intentionally not hardcoded; use the ID shown by AMD Token Lab for the selected account/model. Install the existing project dependencies and frontend packages:

```powershell
python -m pip install -r requirements.txt
Set-Location frontend
npm install
Set-Location ..
```

Start Atlas with the retained launch commands:

```powershell
python -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000
Set-Location frontend
npm run dev
```

The authenticated `GET /api/model/health?provider=amd` endpoint performs a lightweight `/models` check and never returns the API key. The selector in Atlas displays whether AMD is configured.

## Capabilities and limits

Verified integration behavior: bearer authentication, configurable base URL/model, system and multi-message chat, temperature/max-token request fields, JSON response validation, usage logging when returned, bounded exponential retries for transient HTTP failures, timeout/network/auth/model error categories, and missing-credential protection.

The Token Lab endpoint is OpenAI-compatible, but native JSON-schema output, tool calling and reasoning fields vary by model and are not assumed by Atlas. Atlas therefore uses prompt-based JSON plus strict response validation, and returns an application error if tools or streaming are requested through this client. The raw response retains provider usage/reasoning metadata for callers that need it. No live AMD request was made by the automated tests.

Common failures: 401/403 means the token or permission is invalid; 404 usually means the configured model is unavailable; 429 is rate-limited and retried with exponential backoff; an empty `AMD_MODEL` or `AMD_API_KEY` is reported as configuration rather than crashing startup.

Switch providers by changing `SQL_GENERATION_PROVIDER` or using the Atlas model selector: `gemini`, `nvidia`, or `amd`. Existing Gemini/NVIDIA configuration remains independent.
