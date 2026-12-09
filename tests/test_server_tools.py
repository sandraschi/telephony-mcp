"""Test the MCP tool surface through FastMCP's in-memory client."""

import asyncio

import pytest
from fastmcp import Client

from telephony_mcp.server import mcp

EXPECTED_TOOLS = {
    "make_call",
    "make_emergency_call",
    "send_sms",
    "telephony_dispatch_test",
    "add_contact",
    "list_contacts",
    "remove_contact",
    "telephony_status",
}


def _call(name: str, args: dict):
    async def _run():
        async with Client(mcp) as client:
            result = await client.call_tool(name, args)
            return result

    return asyncio.run(_run())


def _data(result):
    """Extract the structured payload from a FastMCP tool result."""
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        # FastMCP wraps non-object returns; unwrap a single 'result' key.
        if set(structured) == {"result"}:
            return structured["result"]
        return structured
    return result


def test_all_expected_tools_registered():
    async def _names() -> set[str]:
        async with Client(mcp) as client:
            tools = await client.list_tools()
            return {t.name for t in tools}

    names = asyncio.run(_names())
    missing = EXPECTED_TOOLS - names
    assert not missing, f"tools missing from the server: {sorted(missing)}"


def test_status_returns_structured_readiness():
    data = _data(_call("telephony_status", {}))
    assert isinstance(data, dict)
    assert data["provider"] in {"asterisk", "twilio"}
    assert isinstance(data["ready"], bool)
    assert "checks" in data
    assert "stats" in data


def test_status_never_leaks_the_ari_password():
    data = _data(_call("telephony_status", {}))
    blob = repr(data)
    assert "robofang_pass" not in blob, "ARI password leaked into tool output"
    assert data["config"]["ASTERISK_ARI_PASS"] in {"set", "missing"}


def test_make_call_rejects_unknown_contact_without_dialling():
    data = _data(
        _call(
            "make_call",
            {"contact": "definitely-not-a-contact-xyz", "message": "hallo"},
        )
    )
    assert data["success"] is False
    assert "not found" in data["error"].lower()


def test_list_contacts_returns_a_list():
    data = _data(_call("list_contacts", {}))
    assert isinstance(data["contacts"], list)
    assert isinstance(data["count"], int)


def test_contact_round_trip():
    name = "pytest-contact"
    number = "+430000000000"

    _call("add_contact", {"name": name, "number": number})
    listed = _data(_call("list_contacts", {}))
    assert any(c.get("name") == name for c in listed["contacts"])

    removed = _data(_call("remove_contact", {"name": name}))
    assert removed.get("success") is True

    after = _data(_call("list_contacts", {}))
    assert not any(c.get("name") == name for c in after["contacts"])


@pytest.mark.parametrize("tool", ["make_call", "send_sms"])
def test_tools_require_a_contact_argument(tool):
    """Guard against a tool whose signature silently drifts."""

    async def _schema() -> dict:
        async with Client(mcp) as client:
            tools = await client.list_tools()
            found = {t.name: t for t in tools}
            return found[tool].inputSchema

    schema = asyncio.run(_schema())
    assert "contact" in schema.get("properties", {})
