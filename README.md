# APKeepAPI

FastAPI service wrapping the [**apkeep**](https://github.com/EFForg/apkeep) CLI for Google Play APK downloads.

## Features

- **Async downloads** with terminal-like streaming output
- **Direct download** endpoint returning APK binaries
- **Bulk queue** for sequential multi-package downloads
- **Token exchange** helpers (OAuth → AAS master token via GHunt-style android auth)
- **Docker / Docker Compose** ready with non-root user and health checks
- **Persistent config** stored on disk (`data/config.json`)

## Quick Start

```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8090 --reload
```

## Docker

```bash
docker compose up -d --build
```

## Configuration

Save your Google Play credentials via the API:

```bash
curl -X POST http://localhost:8090/config \
  -H "Content-Type: application/json" \
  -d '{"email":"your@gmail.com","token":"aas_et/...","token_type":"aas-token","device":""}'
```

> **Security notice:** credentials are saved to `data/config.json`. This file is ignored by `.gitignore` — **never commit real tokens.**

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Health & status |
| GET/POST/DELETE | `/config` | Manage saved credentials |
| POST | `/download` | Trigger async download |
| GET | `/output` | Stream download output |
| POST | `/stop` | Stop current download |
| GET | `/dl/{package}` | Direct APK download |
| POST | `/bulk-download` | Queue multiple packages |
| GET | `/queue-status` | Check queue progress |
| GET | `/files` | List downloaded APKs |
| GET | `/files/{name}` | Download a specific APK |

Full schema at `/docs` (Swagger UI) or `/redoc`.

## Notes

- Google Play only (`-d google-play`).
- Token type can be `aas-token` (recommended) or `auth-token`.
- Device profile is optional (e.g. `panther` for Pixel 7).
