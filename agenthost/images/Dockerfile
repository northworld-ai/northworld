# Agent runtime image. AgentHost builds one per runtime, passing the upstream
# npm package as PACKAGE (see RUNTIMES in app.py). No registry, nothing to pin.
FROM node:22-bookworm-slim
ARG PACKAGE
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git openssh-client python3 ripgrep tini \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g "$PACKAGE" \
 && npm cache clean --force \
 && mkdir -p /home/node/workspace && chown node:node /home/node/workspace
USER node
WORKDIR /home/node/workspace
ENTRYPOINT ["tini", "--"]
CMD ["sleep", "infinity"]
