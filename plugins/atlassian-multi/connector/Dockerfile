# Build from the plugin folder, one level up: it needs atl.py too. compose.yaml does this.
FROM python:3.13-slim

WORKDIR /app
COPY connector/requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY skills/atlassian-multi/scripts/atl.py connector/server.py connector/auth.py ./
RUN useradd --system --uid 10001 connector \
    && install -d -o connector -m 700 /data /key

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 \
    CONNECTOR_DB=/data/connector.db CONNECTOR_KEY_FILE=/key/connector.key
USER connector
VOLUME ["/data", "/key"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"]
CMD ["python", "server.py"]
