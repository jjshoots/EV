"""Channels: the two-way adapters of the gates.

KINDS  gate kind -> channel class.
make   the channel of one gate.
"""
from ev.channels.base import Channel, FakeChannel, Item, Reply, handle_reply
from ev.channels import slack_api
from ev.channels.slack import SlackViaClaude
from ev.channels.slack_api import SlackViaApi

# Slack is the only gate kind. The unfinished Linear stub was removed (owner ruling 2026-12-03, review call 11).
KINDS = {"slack": SlackViaClaude}


def make(gate: dict, cfg: dict, driver) -> Channel:
    """The channel of one gate. An unknown kind is a ValueError that names gate.kind. A Slack gate goes through
    the Web API when a bot token file exists (owner ruling 2026-12-03: a Slack app with a bot token; no model
    call), else through the owner's connector."""
    kind = gate.get("kind") if isinstance(gate, dict) else None
    if kind not in KINDS:
        raise ValueError(f"gate.kind: {kind!r} is not on the list ({', '.join(KINDS)}).")
    if kind == "slack" and slack_api.configured(cfg):
        return SlackViaApi(gate, cfg, driver)
    return KINDS[kind](gate, cfg, driver)


__all__ = ["KINDS", "Channel", "FakeChannel", "Item", "Reply", "SlackViaApi", "SlackViaClaude", "handle_reply",
           "make"]
