# Built with the repository's root as its context (compose.yaml); Dockerfile.dockerignore
# next to this file lets in only what it copies. /app keeps the repository's layout, so
# web.py finds Northworld's look in theme/ next to rookery/, and shared.py the provider
# table's loader and the name rules in providers/, as they do in the repository.
FROM python:3.12-slim
WORKDIR /app/rookery
COPY rookery/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY theme/northworld-tokens.css theme/forgejo-favicon.svg /app/theme/
COPY theme/fonts /app/theme/fonts
COPY providers/table.py providers/rules.py /app/providers/
COPY rookery/agenthost ./agenthost
EXPOSE 8000
# Its tokenless /heartbeat (states only) says the service is up. The first start is
# slow (it builds the agent image before it serves), hence the long grace period.
HEALTHCHECK --interval=15s --timeout=5s --start-period=300s --retries=20 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/heartbeat', timeout=4).status == 200 else 1)"]
CMD ["uvicorn", "agenthost.app:app", "--host", "0.0.0.0", "--port", "8000"]
