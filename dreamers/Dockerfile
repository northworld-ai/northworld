# One image for every item-writing Dreamer: dreamlib on the import path (so `python -I` finds it), and each
# Dreamer's folder under /dreamers. northworld's compose.yaml builds it as northworld/dreamers:local, from the
# repository's root (Dockerfile.dockerignore lets in dreamers/ alone); each Dreamer's compose.yaml names that
# image and its own command.
FROM python:3.12-slim
COPY dreamers/dreamlib.py /usr/local/lib/python3.12/site-packages/
COPY dreamers /dreamers
