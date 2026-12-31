# SPDX-License-Identifier: AGPL-3.0-only
"""Step 2 reads every page of the organisation's teams, not only the first 50. No Docker needed."""
import fakes  # noqa: F401  (the test environment)
from agenthost import forge, state


def test_join_team_finds_a_team_past_the_first_page(monkeypatch):
    teams = [{"id": i, "name": f"team-{i}"} for i in range(1, 61)] + [{"id": 99, "name": "agents"}]
    calls = []

    def fake_forgejo(method, path, body=None, auth=None):
        calls.append((method, path))
        if method == "GET":
            page = int(path.rsplit("page=", 1)[1])
            return teams[(page - 1) * 50:page * 50]
        return None

    monkeypatch.setattr(forge, "forgejo", fake_forgejo)
    monkeypatch.setattr(forge, "FORGEJO_TEAM", "northworld/agents")
    monkeypatch.setitem(state.state, "nw9", {"forgejo": {"user": "agenthost-nw9"}, "setup": {}})
    forge.join_team("nw9")
    assert state.state["nw9"]["setup"]["forgejo_team"]["state"] == "done"
    assert calls == [("GET", "/orgs/northworld/teams?limit=50&page=1"),
                     ("GET", "/orgs/northworld/teams?limit=50&page=2"),
                     ("PUT", "/teams/99/members/agenthost-nw9")]
