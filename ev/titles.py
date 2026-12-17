"""Short titles of research projects and items, for the page. Built in code; no model call.

A project row may carry `title` (written by the runner); clean() makes it safe to show. With no title,
fallback() builds one from the request text: no gate mention, no Slack link markup, the first sentence of
three words or more, cut at MAX characters on a word boundary.
"""
import re
import unicodedata

MAX = 60
MIN_WORDS = 3
CUT = "…"
_LINK = re.compile(r"<([^<>|\s]+)(?:\|([^<>]*))?>")
_BARE_URL = re.compile(r"\b(?:https?|ftp)://\S+|\bwww\.\S+", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_WORD = re.compile(r"\w")


def _one_line(text) -> str:
    """The text with no control or format characters, every run of white space one space, stripped."""
    if not isinstance(text, str):
        return ""
    kept = "".join(" " if ch.isspace() else "" if unicodedata.category(ch)[0] == "C" else ch for ch in text)
    return re.sub(r"\s+", " ", kept).strip()


def cut(text: str, room: int = MAX) -> str:
    """At most `room` characters; a longer text ends at a word boundary with an ellipsis. Also for other short
    lines EV builds from free text (a file's first line, an ask named in a state line)."""
    if len(text) <= room:
        return text
    head = text[:room - 1]
    if " " in head and not text[room - 1].isspace():
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:-–—([{") + CUT


def clean(text) -> str:
    """One line, stripped, at most MAX characters, no control characters; "" when nothing is left."""
    return cut(_one_line(text))


def _link(match: re.Match) -> str:
    """Slack link markup: <url|label> gives the label; <url>, <@user>, <!here> and a label that is itself a URL
    give nothing."""
    target, label = match.group(1), (match.group(2) or "").strip()
    if target.startswith(("@", "!", "#")) or not label or _BARE_URL.fullmatch(label):
        return ""
    return label


def _strip_mention(text: str, mentions) -> str:
    for mention in sorted({m.strip() for m in mentions if isinstance(m, str) and m.strip()}, key=len, reverse=True):
        found = re.match(r"\s*" + re.escape(mention) + r"(?![\w])[\s,:;.!\-–—]*", text, re.IGNORECASE)
        if found:
            return text[found.end():]
    return text


def fallback(item_text, mention="") -> str:
    """A title from the request text; "" when no sentence of at least three words is left.
    `mention` is one gate mention ("Hey EV") or a list of them; a leading one is dropped."""
    if not isinstance(item_text, str):
        return ""
    mentions = [mention] if isinstance(mention, str) else list(mention or [])
    text = _strip_mention(item_text.strip(), mentions)
    text = _BARE_URL.sub("", _LINK.sub(_link, text))
    for line in text.splitlines():
        for sentence in _SENTENCE_END.split(_one_line(line)):
            sentence = sentence.strip()
            # A sentence that ends in a colon points at what followed it (often a link): it is no title.
            if sentence.endswith(":") or sum(1 for word in sentence.split() if _WORD.search(word)) < MIN_WORDS:
                continue
            sentence = sentence.rstrip(" .;,")
            if not sentence:
                continue
            return clean(sentence[0].upper() + sentence[1:])
    return ""


def mentions(cfg) -> list[str]:
    """The mention text of every gate in the config."""
    gates = cfg.get("gates", []) if isinstance(cfg, dict) else []
    return [g["mention"] for g in gates if isinstance(g, dict) and isinstance(g.get("mention"), str) and g["mention"]]


def title_of(project_row, item_row, cfg) -> str:
    """The title of a project (or of an item that has no project): the project's own `title`, cleaned; else one
    built from the item's request text, then from the project's question; else the id. Never ""."""
    project = project_row if isinstance(project_row, dict) else {}
    item = item_row if isinstance(item_row, dict) else {}
    said = mentions(cfg)
    return (clean(project.get("title")) or fallback(item.get("text"), said) or fallback(project.get("question"), said)
            or fallback(item.get("question"), said) or clean(project.get("id")) or clean(item.get("id")) or "Untitled")
