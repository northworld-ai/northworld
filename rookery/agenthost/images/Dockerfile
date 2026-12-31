# The AgentHost image. One image for every agent: Claude Code, Codex, OpenCode
# and the multica daemon, installed from upstream at build time (latest
# releases, nothing pinned). AgentHost builds it locally; there is no registry.
#
# The agent "owns the machine": `node` has passwordless sudo and the root
# filesystem is writable, so agents can apt-install whatever they need. The
# container boundary (no socket, no host mounts, not privileged, resource
# limits, its own network) is what keeps that safe.
FROM node:22-bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git jq less openssh-client procps python3 ripgrep sudo tini \
 && rm -rf /var/lib/apt/lists/* \
 && echo 'node ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/node && chmod 0440 /etc/sudoers.d/node

# Tools live in /opt/agenthost, owned by node, so their self-updaters work
# without sudo (multica daemon auto-update, claude update, npm -g).
ENV NPM_CONFIG_PREFIX=/opt/agenthost PATH=/opt/agenthost/bin:$PATH
RUN mkdir -p /opt/agenthost/bin && chown -R node:node /opt/agenthost
USER node
RUN npm install -g @anthropic-ai/claude-code @openai/codex opencode-ai && npm cache clean --force
# multica CLI from its latest GitHub release, checked against the release's checksums.txt.
RUN set -eu; cd /tmp; arch=$(dpkg --print-architecture); \
    tag=$(curl -fsSL https://api.github.com/repos/multica-ai/multica/releases/latest | jq -r .tag_name); \
    f="multica-cli-${tag#v}-linux-${arch}.tar.gz"; base="https://github.com/multica-ai/multica/releases/download/${tag}"; \
    curl -fsSLO "$base/$f" && curl -fsSL "$base/checksums.txt" | grep " $f\$" | sha256sum -c -; \
    tar -xzf "$f" -C /opt/agenthost/bin multica && rm "$f" && multica version

# Plain COPY + chmod: AgentHost builds through the Docker API (docker-py), which
# uses the classic builder, so BuildKit-only syntax like COPY --chmod fails.
USER root
COPY entrypoint.sh /opt/agenthost/entrypoint.sh
RUN chmod 0755 /opt/agenthost/entrypoint.sh
USER node
WORKDIR /home/node
ENTRYPOINT ["tini", "--", "/opt/agenthost/entrypoint.sh"]
