"""LinearChannel: an issue tracker gate. Planned; in 0.1 every hook returns an empty result."""
from ev.channels.base import Channel, Item, Reply


class LinearChannel(Channel):
    """Planned. Reads nothing and sends nothing."""

    def __init__(self, gate: dict, cfg: dict, driver=None) -> None:
        super().__init__(gate, cfg)
        self.driver = driver

    def _ingest(self, cursor: str) -> tuple[list[Item], str]:
        return [], cursor

    def _read_replies(self, threads: list[str], cursor: str) -> tuple[list[Reply], str]:
        return [], cursor

    def _post(self, thread: str, text: str) -> bool:
        return False
