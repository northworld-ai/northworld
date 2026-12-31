# Stand-in for agenthost/images so tests don't download agent CLIs. It has what the SSH key
# step and the SSH push test need: ssh-keygen and git.
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends tini openssh-client git ca-certificates && rm -rf /var/lib/apt/lists/*
USER node
ENTRYPOINT ["tini", "--"]
CMD ["sh", "-c", "echo token=$MY_SECRET forgejo=$FORGEJO_TOKEN; exec sleep infinity"]
