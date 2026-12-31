# One image for every item-writing Dreamer: dreamlib on the import path (so `python -I` finds it), and each
# Dreamer's folder under /dreamers. northworld's compose.yaml builds it as northworld/dreamers:local; each
# Dreamer's compose.yaml names that image and its own command.
FROM python:3.12-slim
COPY dreamlib.py /usr/local/lib/python3.12/site-packages/
COPY . /dreamers
