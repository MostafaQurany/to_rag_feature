# API + Celery worker image. CPU-only torch keeps it ~2 GB smaller than the default CUDA wheels;
# Ollama (LLM + embeddings) runs on the host or its own container and is reached over OLLAMA_BASE_URL.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --extra-index-url https://download.pytorch.org/whl/cpu torch torchvision \
    && pip install .

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /app/data/raw /home/app/.cache/docling /home/app/.cache/huggingface /home/app/.EasyOCR \
    && chown -R app:app /app/data /home/app/.cache /home/app/.EasyOCR
USER app

EXPOSE 8000
# Override the command for the worker (see docker-compose.yml, profile "app").
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
