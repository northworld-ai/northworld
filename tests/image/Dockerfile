# Stand-in for images/Dockerfile so tests don't download agent CLIs.
FROM node:22-bookworm-slim
ARG PACKAGE
RUN apt-get update && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /home/node/workspace && chown node:node /home/node/workspace
USER node
ENTRYPOINT ["tini", "--"]
CMD ["sh", "-c", "echo token=$MY_SECRET; exec sleep infinity"]
