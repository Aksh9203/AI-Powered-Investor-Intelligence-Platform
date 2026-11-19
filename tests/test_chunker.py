"""Consecutive chunks overlap by chunk_overlap characters, so text cut at a boundary stays retrievable."""
from backend.rag.chunker import TextChunker

PARAGRAPHS = "\n\n".join(" ".join(f"p{i}w{j}" for j in range(30)) for i in range(6))
ONE_LONG_PARAGRAPH = " ".join(f"Sentence {i} reports revenue of {i} billion dollars." for i in range(40))


def chunk(text, overlap):
    return [c["content"] for c in TextChunker(chunk_size=200, chunk_overlap=overlap).chunk_text(text, "Tesla", "2023", "d")]


def test_paragraph_chunks_overlap():
    chunks = chunk(PARAGRAPHS, 60)
    assert len(chunks) > 1
    for prev, nxt in zip(chunks, chunks[1:]):
        assert prev[-40:] in nxt


def test_sentence_split_chunks_overlap():
    chunks = chunk(ONE_LONG_PARAGRAPH, 60)
    assert len(chunks) > 1
    for prev, nxt in zip(chunks, chunks[1:]):
        assert prev[-40:] in nxt


def test_zero_overlap_repeats_nothing():
    chunks = chunk(PARAGRAPHS, 0)
    assert all(prev[-40:] not in nxt for prev, nxt in zip(chunks, chunks[1:]))


def test_char_count_matches_content():
    chunker = TextChunker(chunk_size=200, chunk_overlap=60)
    for c in chunker.chunk_text(PARAGRAPHS, "Tesla", "2023", "d"):
        assert c["metadata"]["char_count"] == len(c["content"])
