"""Channels: the two-way adapters of the gates.

KINDS  gate kind -> channel class.
make   the channel of one gate.
"""
from ev.channels.base import Channel, FakeChannel, Item, Reply, handle_reply, parse_answer
from ev.channels.linear import LinearChannel
from ev.channels.slack import SlackViaClaude

KINDS = {"slack": SlackViaClaude, "linear": LinearChannel}


def make(gate: dict, cfg: dict, driver) -> Channel:
    """The channel of one gate. An unknown kind is a ValueError that names gate.kind."""
    kind = gate.get("kind") if isinstance(gate, dict) else None
    if kind not in KINDS:
        raise ValueError(f"gate.kind: {kind!r} is not on the list ({', '.join(KINDS)}).")
    return KINDS[kind](gate, cfg, driver)


__all__ = ["KINDS", "Channel", "FakeChannel", "Item", "LinearChannel", "Reply", "SlackViaClaude", "handle_reply",
           "make", "parse_answer"]
