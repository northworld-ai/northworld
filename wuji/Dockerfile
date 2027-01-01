# Built with the repository's root as its context (compose.yaml), for the licence;
# Dockerfile.dockerignore next to this file lets in only what it copies.
FROM python:3.12-slim

RUN useradd --create-home --uid 10001 wuji
WORKDIR /app

COPY wuji/pyproject.toml wuji/README.md ./
COPY LICENSE ./
COPY wuji/src ./src
RUN pip install --no-cache-dir .

# Its configuration, wuji.toml, is not in the image: compose.yaml mounts the repository's
# wuji/wuji.toml at /app/wuji.toml (WUJI_CONFIG's default), next to the provider table, so
# the two change together and providers.py check holds them to each other.

# Issued agent tokens (hashed) live here; mount a volume so they survive rebuilds.
RUN mkdir /data && chown wuji:wuji /data
VOLUME /data

USER wuji
ENV WUJI_HOST=0.0.0.0 WUJI_PORT=8080 WUJI_TOKEN_FILE=/data/tokens.json PYTHONUNBUFFERED=1
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status == 200 else 1)"

CMD ["wuji", "serve"]
