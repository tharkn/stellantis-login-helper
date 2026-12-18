FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# libatomic1: needed by Playwright's bundled Node on aarch64 (missing in -slim)
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir --root-user-action=ignore . \
 && playwright install --with-deps chromium

# Runs as root so the HA add-on can read /data/options.json; for plain Docker
# you can add `USER nobody`.
EXPOSE 8099
# --no-access-log: request lines would include the ?token= query string
CMD ["uvicorn", "stellantis_login.main:app", "--host", "0.0.0.0", "--port", "8099", "--no-access-log"]
