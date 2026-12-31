# SPDX-License-Identifier: AGPL-3.0-only
"""The Rookery's name rules are Northworld's (providers/rules.py), and its table loader is Northworld's
(providers/table.py). No Docker needed."""
import html
import re

import pytest
from pydantic import ValidationError

from fakes import H, TestClient, ah, steps
from agenthost import config, harnesses, shared, state
from agenthost.dreams import dreamers

rules = shared.rules


def test_one_copy_of_each_rule():
    assert shared.table.rules is rules, "table.py and the Rookery load the same rules.py"
    assert harnesses.TableError is shared.table.TableError
    assert config.MODEL_NAME == rules.MODEL_NAME.pattern and config.AGENT_NAME == rules.AGENT_NAME.pattern
    assert config.ENV_NAME is rules.ENV_NAME and config.ENV_DENY is rules.ENV_DENY
    assert config.SECRET_NAME is rules.LOOKS_SECRET and dreamers.DREAMER_NAME is rules.AGENT_NAME
    assert state.Spec.model_fields["name"].metadata[0].pattern == rules.AGENT_NAME.pattern
    assert state.Spec.model_fields["model"].metadata[0].pattern == rules.MODEL_NAME.pattern


def test_the_add_forms_pattern_is_the_agent_name_rule():
    """The HTML copy: the browser anchors a pattern itself, and reads `\\-` in a class as `-`."""
    ui = TestClient(ah.app, base_url="https://testserver")
    assert ui.post("/ui/login", data={"token": "t" * 32}).status_code == 200
    page = ui.get("/ui/new").text
    found = re.findall(r'<input name="name"[^>]* pattern="([^"]*)"', page)
    assert len(found) == 1, found
    assert "^" + html.unescape(found[0]).replace("\\-", "-") + "$" == rules.AGENT_NAME.pattern


@pytest.mark.parametrize("name", sorted(rules.RESERVED_AGENT_NAMES))
def test_a_service_name_is_refused(name):
    with pytest.raises(ValidationError, match="one of Northworld's services"):
        state.Spec(name=name)


def test_names_like_a_services_are_fine():
    for name in ("wuji-2", "my-rookery", "setup1", "forgejo-bot"):
        assert state.Spec(name=name).name == name


def test_the_api_refuses_a_service_name(world):
    r = world["client"].post("/agents", json={"name": "wuji-admin", "cpus": 0.5, "memory_mb": 256},
                             headers={"Authorization": "Bearer " + "t" * 32})
    assert r.status_code == 422 and "'wuji-admin' is the name of one of Northworld's services" in r.text, r.text
    assert "wuji-admin" not in ah.state


def test_a_container_name_is_refused_for_a_new_agent_and_an_existing_one_repaired(world, monkeypatch):
    """compose's container names on the agents' network (northworld-wuji-1 ...) are reserved too. An agent
    that took one before they were is still repaired: only adding an agent checks the name."""
    c, n = world["client"], "northworld-wuji-1"
    assert {n, "northworld-agent-door-1"} <= rules.RESERVED_AGENT_NAMES
    with monkeypatch.context() as m:  # added before the name was reserved
        m.setattr(state, "RESERVED_AGENT_NAMES", rules.RESERVED_AGENT_NAMES - {n})
        assert c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    world["running"].discard(n)
    r = c.post(f"/agents/{n}/repair", headers=H)
    assert r.status_code == 200 and steps(r.json())["rookery"] == "done", r.text
    assert n in world["running"]
    r = c.post("/agents", json={"name": "northworld-agent-door-1", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 422 and "is the name of one of Northworld's services" in r.text, r.text
    assert "northworld-agent-door-1" not in ah.state


@pytest.mark.parametrize("name", ["FOO\n", "AGENT_NAME\n"])
def test_a_trailing_newline_is_not_a_name(name):
    """`$` also matches before a final newline, so each name is checked with fullmatch."""
    with pytest.raises(ValidationError, match="variable not allowed"):
        state.Spec(name="nw1", env={name: "x"})
    assert state.Spec(name="nw1", env={name.strip(): "x"}).env == {name.strip(): "x"}
