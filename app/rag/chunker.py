"""Recursive text splitter: paragraphs, then sentences, then a hard cut. Packs the pieces into
chunks of at most `max_chars`, and starts each chunk with the tail of the previous one
(up to `overlap_chars`) so an idea split across a boundary is still retrievable."""

import re

CHARS_PER_TOKEN = 4  # token estimate used across the app
MAX_CHUNK_CHARS = 800 * CHARS_PER_TOKEN
OVERLAP_CHARS = MAX_CHUNK_CHARS * 15 // 100

_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_PARAGRAPH_JOINER = "\n\n"
_SENTENCE_JOINER = " "

# A unit is (joiner, text): the joiner goes before the text unless it starts a chunk.
Unit = tuple[str, str]


def chunk_text(
    text: str, max_chars: int = MAX_CHUNK_CHARS, overlap_chars: int = OVERLAP_CHARS
) -> list[str]:
    if not 0 <= overlap_chars < max_chars:
        raise ValueError("overlap_chars must be >= 0 and smaller than max_chars")

    chunks: list[str] = []
    window: list[Unit] = []
    for unit in _units(text, max_chars):
        if window and len(_join([*window, unit])) > max_chars:
            chunks.append(_join(window))
            window = _tail(window, overlap_chars)
            while window and len(_join([*window, unit])) > max_chars:
                window.pop(0)
        window.append(unit)
    if window:
        chunks.append(_join(window))
    return chunks


def _units(text: str, max_chars: int) -> list[Unit]:
    units: list[Unit] = []
    for paragraph in _PARAGRAPH_BREAK.split(text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            units.append((_PARAGRAPH_JOINER, paragraph))
            continue
        joiner = _PARAGRAPH_JOINER
        for sentence in _SENTENCE_END.split(paragraph):
            for piece in _hard_split(sentence, max_chars):
                units.append((joiner, piece))
                joiner = _SENTENCE_JOINER
    return units


def _hard_split(text: str, max_chars: int) -> list[str]:
    """Cut an over-long sentence at the last space before the limit (or at the limit)."""
    pieces = []
    while len(text) > max_chars:
        cut = text.rfind(" ", 0, max_chars + 1)
        if cut < max_chars // 2:
            cut = max_chars
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        pieces.append(text)
    return pieces


def _join(units: list[Unit]) -> str:
    return "".join(text if i == 0 else joiner + text for i, (joiner, text) in enumerate(units))


def _tail(units: list[Unit], max_chars: int) -> list[Unit]:
    tail: list[Unit] = []
    for unit in reversed(units):
        if len(_join([unit, *tail])) > max_chars:
            break
        tail.insert(0, unit)
    return tail
