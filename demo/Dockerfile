# One image for all four demo services. DEMO_SERVICE picks the application.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .

# Runs unprivileged: nothing in the demo needs root, and the fault adapter
# must never find a privileged container on the demo-app allowlist.
RUN useradd --create-home --uid 10001 demo
USER demo

EXPOSE 8000

CMD ["uvicorn", "--factory", "demo_app.entrypoint:app_from_env", \
     "--host", "0.0.0.0", "--port", "8000"]
