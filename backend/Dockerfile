# Verified: built with Docker 29.1.3 (WSL); container healthy; demo bootstrap passed independent verification inside it. See docs/KNOWN_LIMITATIONS.md.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 UV_LINK_MODE=copy PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN pip install --no-cache-dir uv==0.12.1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
# playwright's bundled node needs libatomic1, which the slim image lacks
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/* && /app/.venv/bin/python -m playwright install --with-deps chromium && rm -rf /var/lib/apt/lists/*
COPY . .
RUN uv sync --frozen --no-dev
RUN useradd -m appilot && mkdir -p /app/data && chown -R appilot /app/data
USER appilot
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health')"
# Run the venv interpreter directly: `uv run` as a non-root user could try to re-sync a root-owned .venv.
# Browser-mode demonstration recording opens a *visible* window and cannot work in this headless container;
# use guided demonstrations (API/UI) in Docker.
CMD ["python", "-m", "uvicorn", "apppilot.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
