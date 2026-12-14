# Madar AI single-server deployment

Run from this directory on the AlmaLinux 9 host. The host must already have the image `to_rag_app:madar`.

1. Copy this directory to the server. Do not copy a project `.env` or `data/`.
2. Run `chmod 700 gen-env.sh && chmod 755 init-db.sh`, then run `./gen-env.sh`. It creates `.env` once, with mode `0600`, and `s3.config.json`, with mode `0440`.
3. Edit `.env` locally on the server. Fill `GEMINI_API_KEY` and set `CORS_ORIGINS` to the public UI origin. Keep `ALLOW_REGISTRATION=false` until the demo tenant is created.
4. Build the image elsewhere after the Dockerfile cache-directory change, then load it on the server as `to_rag_app:madar`.
5. Start the private stack: `docker compose -p madar_ai -f compose.yml up -d`.
6. Check health: `curl --fail http://127.0.0.1:8000/healthz`. Check readiness: `curl --fail http://127.0.0.1:8000/readyz`.
7. Before installing the proxy, temporarily set `ALLOW_REGISTRATION=true` in `.env`, recreate only `api`, and register the one demo tenant through `http://127.0.0.1:8000/api/v1/auth/register-tenant`.
8. Set `ALLOW_REGISTRATION=false`, recreate `api`, verify registration returns 403, then install the vhost additions from `openlitespeed.md`.
9. Gracefully restart OpenLiteSpeed and verify `/ai-api/healthz` through the public HTTPS domain. Verify docs and registration return 403.

Rollback: restore the vhost backup, gracefully restart OpenLiteSpeed, then run `docker compose -p madar_ai -f compose.yml down`. This keeps named volumes. Do not add `-v`.

The stack publishes only `127.0.0.1:8000`. Postgres, Redis, and S3 have no host ports. API and worker run as uid 10001 because the repo Dockerfile ends with `USER app` after creating uid 10001. SeaweedFS has no repo Dockerfile; compose pins its service to uid 0 so it can read the host-generated `0440` config. This user/mode pairing has not had a live container read check here. Redis uses `noeviction` so queued jobs are not evicted. No test or deployment step makes a model request.
