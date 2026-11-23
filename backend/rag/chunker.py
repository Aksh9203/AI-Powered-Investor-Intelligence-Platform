import re
from typing import Dict, List, Any


class TextChunker:
    """
    Splits document text into manageable, overlapping chunks
    suitable for dense vector embedding and retrieval.
    """

    def __init__(self, chunk_size: int = 1000, chunk_overlap: int = 150):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def chunk_text(
        self,
        text: str,
        company: str,
        year: str,
        document_id: str
    ) -> List[Dict[str, Any]]:
        """
        Chunks text while preserving paragraph and sentence boundaries where possible.
        """
        if not text or not text.strip():
            return []

        # Split on double newlines (paragraphs) first
        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        chunks: List[Dict[str, Any]] = []
        current_chunk = []
        current_length = 0

        for para in paragraphs:
            para_len = len(para)
            if current_length + para_len <= self.chunk_size:
                current_chunk.append(para)
                current_length += para_len + 2
            else:
                if current_chunk:
                    chunk_text = "\n\n".join(current_chunk)
                    chunks.append({
                        "document_id": document_id,
                        "company": company,
                        "year": year,
                        "chunk_index": len(chunks),
                        "content": chunk_text,
                        "metadata": {
                            "char_count": len(chunk_text),
                            "company": company,
                            "year": year
                        }
                    })

                # Handle very large paragraphs by breaking on sentences
                if para_len > self.chunk_size:
                    sentences = re.split(r'(?<=[.?!])\s+', para)
                    sub_chunk = []
                    sub_len = 0
                    for s in sentences:
                        if sub_len + len(s) <= self.chunk_size:
                            sub_chunk.append(s)
                            sub_len += len(s) + 1
                        else:
                            if sub_chunk:
                                sub_text = " ".join(sub_chunk)
                                chunks.append({
                                    "document_id": document_id,
                                    "company": company,
                                    "year": year,
                                    "chunk_index": len(chunks),
                                    "content": sub_text,
                                    "metadata": {
                                        "char_count": len(sub_text),
                                        "company": company,
                                        "year": year
                                    }
                                })
                            sub_chunk = [s]
                            sub_len = len(s)
                    current_chunk = sub_chunk
                    current_length = sub_len
                else:
                    current_chunk = [para]
                    current_length = para_len

        if current_chunk:
            final_text = "\n\n".join(current_chunk)
            chunks.append({
                "document_id": document_id,
                "company": company,
                "year": year,
                "chunk_index": len(chunks),
                "content": final_text,
                "metadata": {
                    "char_count": len(final_text),
                    "company": company,
                    "year": year
                }
            })

        # Prefix each chunk with the tail of the one before it (back to front, so every tail is
        # taken from unprefixed text): a figure cut at a boundary stays retrievable from either side.
        if self.chunk_overlap:
            for prev, chunk in reversed(list(zip(chunks, chunks[1:]))):
                chunk["content"] = prev["content"][-self.chunk_overlap:] + " " + chunk["content"]
                chunk["metadata"]["char_count"] = len(chunk["content"])

        return chunks


chunker = TextChunker()
