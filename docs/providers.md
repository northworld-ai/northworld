# The provider table

`providers/providers.toml` lists every way Northworld can get a model, once. A provider is one way of getting one: Claude Code's subscription login, an Ollama Cloud key, and so on. The aim is that switching one on is one secret in `.env` plus, when you want an agent on it, a harness in `NORTHWORLD_AGENTS`; no other file changes.

Today the table is read by its validator, its tests, the install wizard (`install.sh`: prompts, validation, the harness an agent gets when added by name alone, and the `.env` it writes) `setup` (which gives each secret to its holder) and the Rookery (its list of harnesses; set `AGENTHOST_PROVIDERS_FILE`, as `compose.yaml` does, to use it; its built-in list is used when unset). Wuji, the security page and the home page are moving onto it one at a time, and until each has moved it still carries its own copy of what the table says.

## Fields

`schema` is the version of the table's layout (1).

`[harness.NAME]` is a CLI an agent runs its tasks with. The NAME is what goes in `NORTHWORLD_AGENTS=name=harness:model`.

| Key | Meaning |
|---|---|
| `title` | what people call it |
| `multica_provider` | the runtime name its daemon registers under in Multica |
| `model` | the model an agent gets when none is given: the provider's own name, which wuji serves |

`[provider.NAME]` is one way of getting a model. It enables one harness.

| Key | Meaning |
|---|---|
| `title` | what people call it |
| `harness` | the harness it enables; usable once `secret` is set |
| `secret` | the `.env` variable holding the credential. It ends in `_KEY`, `_TOKEN` or `_SECRET` (the Rookery treats such names as credentials), and may not be a name Northworld uses itself |
| `held_by` | `gateway`: only wuji and MLflow hold it. `agent`: every agent container holds it |
| `prompt`, `hint` | the wizard's question, and the line of help under it |
| `expect`, `expect_note` | optional. A pattern the value usually matches, and the warning when it doesn't. The wizard warns and carries on; it never refuses |
| `risk` | what holding the secret there means, in plain words |
| `leak` | what someone who gets the secret can do |
| `revoke` | what to do after a leak |
| `wuji_connection` | the wuji connection (in `wuji.toml`) that serves it. A `gateway` secret needs one, and no two providers share one |

The order of the file is the order the wizard asks in. The first provider whose secret is set decides the harness an agent gets when it is added by name alone.

## Where the secrets live

`held_by` is the one fact the rest depends on. A `gateway` secret is given to wuji, which writes it into MLflow, and never to an agent container. An `agent` secret is given to the Rookery, which hands it to every agent it creates. That is a real difference in what a leak costs, so each provider also says `risk` and `leak` in plain words, and the security page and the wizard's warning will be generated from them.

How it is enforced: `setup` is the one service that reads `.env` (`env_file` in `compose.yaml`, optional), and no key is named anywhere else in that file. On every start it writes each secret to a `providers.env` in its holder's share of the `secrets` volume: gateway secrets in wuji's (`not-set` when unset, as before), agent secrets in the Rookery's (empty when unset). Each of those shares is mounted by its own service only, and every service sources its share when it starts. The Rookery's share also carries `AGENTHOST_HARNESSES`, the harnesses whose provider has its secret set. It is not a secret, and it lets the Rookery know a harness is usable without holding a gateway secret.

`./test.sh` checks this for every entry in the table, so a new provider needs no new check: no service but `setup` names a secret, and running `setup.sh` on a scratch directory with a distinct value per secret finds each value only in its holder's `providers.env`. It cannot show what a running container sees; that takes a real `docker compose up`.

## The file format

It is TOML, restricted so a shell can read it with `awk`: one `key = "text"` or `key = 1` per line, text without a quote or a backslash inside, no arrays or inline tables. The validator reads the file twice, as TOML and line by line, and rejects it if the two differ, so every reader sees the same table.

## Checking it

    python3 -I providers/providers.py check
    python3 -I providers/providers.py list
    python3 -I providers/test_providers.py

`./test.sh` runs the first and the last.
