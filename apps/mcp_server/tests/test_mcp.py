import pytest

from apps.users.models import User

from .conftest import McpClient, McpError, get


@pytest.fixture
def alice(transactional_db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


@pytest.fixture
def avery(transactional_db):
    return User.objects.create_user("avery", email="avery@example.com", handle="avery")


def test_metadata(transactional_db):
    resource = get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == "http://testserver/mcp"
    assert resource["authorization_servers"] == ["http://testserver/o"]


def test_publish_uses_the_token_user_not_a_passed_name(alice, avery, connect):
    client = connect(alice)
    saved = client.call(
        "publish",
        project="plan",
        files=[{"path": "index.html", "text": "<p>plan</p>"}],
        visibility="public",
    )
    assert saved["url"] == "http://alice.testserver/plan/"
    assert saved["project"] == "plan"
    assert client.call("list")["projects"][0]["project"] == "plan"
    assert avery.projects.count() == 0


def test_delete_is_two_steps(alice, connect):
    client = connect(alice)
    client.call("publish", project="plan", files=[{"path": "index.html", "text": "x"}], visibility="private")
    plan = client.call("delete", project="plan")
    assert plan["deleted"] is False
    assert plan["confirm_token"]
    assert alice.projects.exists()
    with pytest.raises(McpError, match="confirm_token"):
        client.call("delete", project="plan", confirm_token="nope")
    done = client.call("delete", project="plan", confirm_token=plan["confirm_token"])
    assert done["deleted"] is True
    assert not alice.projects.exists()


def test_set_visibility(alice, connect):
    client = connect(alice)
    client.call("publish", project="plan", files=[{"path": "index.html", "text": "x"}], visibility="public")
    updated = client.call("set_visibility", project="plan", visibility="private", allowlist=["Avery@Example.com"])
    assert updated["visibility"] == "private"
    assert updated["allowlist"] == ["avery@example.com"]


def test_no_token_is_rejected(transactional_db):
    assert McpClient(None).raw("tools/list").status_code == 401
