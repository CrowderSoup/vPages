# vPages

Cloudflare Worker in Blood (`0.0.28`) with zero-import step-based `blood-web`, D1, R2, and Browser Run. Read `README.md` for architecture, settings, and file layout.

- Build & unit tests: `npm run build` and `npm test` (`node tools/blood.mjs test app`).
- Integration checks (Miniflare via `dev/serve.mjs`): `python3 dev/check.py`, `python3 dev/check_mcp.py`, `python3 dev/check_cleanup.py`, `python3 dev/check_storage.py`, `python3 dev/check_atomic.py`, `python3 dev/check_secrets.py`, and `python3 dev/check_pictures.py` (requires Chrome + Playwright).
- Architecture: `app/app.blood` holds the top-level `Machine` and routes requests to per-domain state machines organized under `app/{core,auth,sites,mcp,stats,ui,jobs}/`. `packages/cf` adapts vPages to upstream `anomalyco/blood-web`'s `web.worker` v2 (`BWW2`) protocol; only custom Worker actions and vPages-specific edge glue stay in `worker.js`.
- Migrations are plain SQL in `migrations/`, applied in name order during deploy (`cf d1 migrations apply`). Never edit one that has shipped; add the next number.
- `dev/mcp_tools.json` is the MCP `tools/list` schema contract checked by `dev/check_mcp.py` — update it in the same change as any tool schema change.
- Never log secrets, cookies, signed links, or unredacted auth headers.
- Merging to `main` deploys to Cloudflare (Forgejo Actions → `ci/deploy.sh`).
