#!/bin/sh
set -eu
umask 077

dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
env_file="$dir/.env"
s3_config="$dir/s3.config.json"
if [ -e "$env_file" ]; then
    if [ ! -e "$s3_config" ]; then
        echo "Refusing to start: $s3_config is missing beside existing .env" >&2
        exit 1
    fi
    exit 0
fi

tmp_file="$dir/.env.tmp.$$"
tmp_s3_config="$dir/s3.config.json.tmp.$$"
trap 'rm -f "$tmp_file" "$tmp_s3_config"' EXIT HUP INT TERM
postgres_password=$(openssl rand -hex 32)
app_user_password=$(openssl rand -hex 32)
jwt_secret=$(openssl rand -hex 48)
minio_access_key=$(openssl rand -hex 16)
minio_secret_key=$(openssl rand -hex 32)

cat >"$tmp_file" <<EOF
APP_ENV=production
POSTGRES_PASSWORD=$postgres_password
APP_USER_PASSWORD=$app_user_password
JWT_SECRET_KEY=$jwt_secret
MINIO_ACCESS_KEY=$minio_access_key
MINIO_SECRET_KEY=$minio_secret_key
GEMINI_API_KEY=
LLM_MODEL=gemini-3.8-flash
GEMINI_FALLBACK_MODELS=gemini-3.5-flash,gemini-4-hydrogen
EMBEDDING_MODEL=gemini-embedding-2
EMBEDDING_DIMENSION=1024
CORS_ORIGINS=https://your-domain.example
ALLOW_REGISTRATION=false
ENABLE_DOCS=false
TRUST_PROXY_HEADERS=true
LOGIN_RATE_LIMIT=20
KNOWLEDGE_RATE_LIMIT=120
AI_DAILY_QUESTION_LIMIT=100
GEMINI_MAX_REQUEST_SECONDS=45
GEMINI_MODEL_COOLDOWN_S=3600
AUTO_INDEX_MAX_ROWS=5000
LOGIN_IP_RATE_LIMIT=60
JWT_EXPIRE_MINUTES=480
MAX_UPLOAD_MB=20
MAX_UNCOMPRESSED_MB=200
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=5
EOF
cat >"$tmp_s3_config" <<EOF
{
  "identities": [
    {
      "name": "madar-app",
      "credentials": [{"accessKey": "$minio_access_key", "secretKey": "$minio_secret_key"}],
      "actions": ["Read", "Write", "List", "Tagging", "Admin"]
    }
  ]
}
EOF
chmod 0600 "$tmp_file"
chmod 0440 "$tmp_s3_config"
mv "$tmp_file" "$env_file"
mv "$tmp_s3_config" "$s3_config"
trap - EXIT HUP INT TERM
