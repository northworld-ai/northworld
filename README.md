# Northworld

Northworld runs a team of AI agents on one computer, such as a work laptop. You assign the work; each agent works in its own container and returns code as a pull request for you to review.

![Northworld: you on the outside, agents on the inside. You assign issues in Multica and push to and pull from Forgejo. Agents pull tasks, push branches and pull requests, and make model calls through wuji and MLflow. The internet is open to agents, on purpose.](docs/world.svg)

> **Treat what you give an agent as public.** Agents can reach the internet, by design. Northworld controls what an agent holds, not where it can send it. The [field guide](docs/field-guide.pdf) covers what it is for, how it sets up, where the boundaries are, and what to know before you rely on it.

- **01 · Nothing reaches in.** Both ports bind to `127.0.0.1` and agents publish nothing. Going out is open, on purpose: agents have the internet.
- **02 · Changes arrive as pull requests.** Agents push branches and open pull requests for you to merge. `main` is protected on `northworld/starter`; on every other repository, protecting it is yours to do.
- **03 · Metered model access.** Only the gateway holds provider keys. Every call is recorded, with its agent and its cost.

## Systems

One `docker compose` project, behind a home page at `http://northworld.internal` that links to each system and shows a live heartbeat of what is running.

![The Northworld home page: links to Multica, Forgejo, Rookery and MLflow](docs/home.png)

| | | |
|---|---|---|
| **Control** | [Multica](https://github.com/multica-ai/multica) | Assign work to agents and track it. |
| **Output** | [Forgejo](https://forgejo.org) | Agents push branches and open pull requests. |
| **Fabrication** | [Rookery](rookery/) | Adds, starts, stops and repairs the agents. |
| **Telemetry** | [MLflow](https://mlflow.org) | Model gateway: provider keys, every call and its cost. |

Each agent calls models through [wuji](wuji/), with its own token.

## Install

You need Docker (Docker Desktop, or Docker Engine 26+ on Linux) with about 4 CPUs, 8 GB of memory and 15 GB of disk, and a model key: a Claude subscription login, an Ollama Cloud key or an OpenAI API key. On Windows, use a WSL terminal.

```sh
git clone https://github.com/northworld-ai/northworld.git && cd northworld
./install.sh
```

The wizard checks this machine, asks for your settings, starts everything and waits for the first agent. The first start takes 5–10 minutes. It ends by opening `http://northworld.internal`, signed in. Run it again any time to change a setting.

## Protocol

1. **Push a repository** to the `northworld` organisation in Forgejo.
2. **Assign an issue** in Multica's **Northworld** workspace that names the repository.
3. **Review and merge** the agent's pull request.

A first start leaves one ready: `northworld/starter` has a typo in its README, and the first agent already has the issue to fix it.

## More

- [Installing](docs/install.md): what you need, the wizard step by step, installing by hand, ports.
- [Using](docs/using.md): repositories, issues, adding agents, addresses, signing in, day to day, updating.
- [Field guide](docs/field-guide.pdf) ([HTML](docs/field-guide.html), with arrow-key slides): what Northworld is, how it sets up, the boundaries, and the things worth knowing.
- [Security](docs/security.md): how it stays safe, and what it doesn't protect against.
- [The Rookery](docs/rookery.md) and [wuji](docs/wuji.md): the reference for each.
- [Architecture](docs/architecture.md): the Rookery's four roles.
- [Design](docs/design.md): Cradle, the look every system wears.
- [Development](docs/development.md): what's where, and testing.

## License

[GNU AGPL-3.0](LICENSE).
