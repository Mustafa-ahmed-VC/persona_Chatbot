"""Chunker: size cap, overlap between neighbours, nothing lost, hard cuts for run-on text."""

import pytest

from app.rag.chunker import chunk_text
from app.rag.parsers import normalize_whitespace


def _words(text: str) -> set[str]:
    return set(text.split())


def test_short_text_is_one_chunk_and_empty_text_is_none() -> None:
    assert chunk_text("One paragraph.\n\nAnother one.") == ["One paragraph.\n\nAnother one."]
    assert chunk_text("") == []
    assert chunk_text("\n\n   \n") == []


def test_chunks_respect_the_cap_overlap_and_cover_everything() -> None:
    paragraphs = [f"Paragraph {i} says something. It has a second sentence {i}." for i in range(60)]
    text = "\n\n".join(paragraphs)

    chunks = chunk_text(text, max_chars=300, overlap_chars=80)

    assert len(chunks) > 5
    assert all(len(chunk) <= 300 for chunk in chunks)
    assert set().union(*map(_words, chunks)) == _words(text)
    for previous, current in zip(chunks, chunks[1:], strict=False):
        assert current.split("\n\n")[0] in previous  # starts with the tail of the previous


def test_long_paragraph_splits_by_sentence_then_hard_cut() -> None:
    sentences = " ".join(f"Sentence number {i} is here." for i in range(50))
    run_on = "x" * 1000  # no spaces at all: must be hard-cut

    chunks = chunk_text(sentences + "\n\n" + run_on, max_chars=200, overlap_chars=0)

    assert all(len(chunk) <= 200 for chunk in chunks)
    assert "".join(chunks).count("x") == 1000
    assert set().union(*map(_words, chunks)) >= _words(sentences)


def test_invalid_overlap_is_rejected() -> None:
    with pytest.raises(ValueError):
        chunk_text("text", max_chars=100, overlap_chars=100)


def test_normalize_whitespace() -> None:
    raw = "Line  one\t here \r\n\r\n\r\n\r\nLine\x00 two  end  "
    assert normalize_whitespace(raw) == "Line one here\n\nLine two end"
