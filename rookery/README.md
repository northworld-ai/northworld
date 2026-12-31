# The Rookery

The Rookery is Northworld's agent host: a small HTTP service, with a browser UI, that adds, starts, stops, repairs, dreams and deletes the agents. Each agent is a sandboxed Docker container that boots into a Multica runtime with Claude Code, Codex and OpenCode, with its own Forgejo user, SSH key, wuji token and Multica account. The Rookery manages the agents' lives only; Multica runs their tasks. Its Python package is `agenthost`, and what it makes is named `agenthost-*`.

To audit it, read the guarantees in `agenthost/__init__.py`: each one names the function that enforces it.

## Where its code is

| | |
|---|---|
| `agenthost/__init__.py` | the guarantees, and what each module is for |
| `agenthost/app.py` | the API, and what the Rookery does when it starts |
| `agenthost/web.py`, `agenthost/ui/style.css` | the browser UI, and its look |
| `agenthost/setup.py` | the setup steps, in order, and Repair |
| `agenthost/forge.py`, `board.py`, `gateway.py`, `fleet.py` | the four roles: Forgejo, Multica, wuji and MLflow, Docker |
| `agenthost/dreams/` | dreams: bedtime, the snapshot, the schedules and the Dreamers |
| `agenthost/config.py`, `state.py`, `client.py`, `harnesses.py`, `shared.py` | its settings, its record of the agents, its one HTTP client, the harnesses, and Northworld's `providers/` code it shares |
| `agenthost/images/` | the agent image: `Dockerfile` and `entrypoint.sh` |
| `Dockerfile`, `requirements.txt` | the Rookery's own image |
| `tests/` | its tests |

## More

- [The Rookery](../docs/rookery.md): adding an agent, what an agent gets, dreams, the UI, the API and restarts.
- [Using Northworld](../docs/using.md): adding agents and Dreamers, day to day.
- [Security](../docs/security.md): what each part can reach, and who holds which secret.
- [Architecture](../docs/architecture.md): the four roles, and what each must provide.
- [Development](../docs/development.md#testing): its tests.

## License

[GNU AGPL-3.0](../LICENSE).
