import io
import logging
import re
from typing import Dict, Any, Optional, Tuple
import pymupdf as fitz

logger = logging.getLogger("backend.ingestion.parser")

# 20xx only: every 10-K cover cites the "Securities Exchange Act of 1934".
YEAR_PATTERN = re.compile(r"(?<!\d)(20\d{2})(?!\d)")

KNOWN_COMPANIES = [
    ("Tesla", ["tesla", "tsla"]),
    ("Apple", ["apple", "aapl"]),
    ("Microsoft", ["microsoft", "msft"]),
    ("Amazon", ["amazon", "amzn"]),
    ("Google", ["alphabet", "google", "googl"]),
    ("NVIDIA", ["nvidia", "nvda"]),
    ("Meta", ["meta", "facebook"])
]

PLACEHOLDER_COMPANIES = {"unknown", "unknown corp", "company name", "n/a", "none", "null"}


def resolve_company_and_year(llm_company, llm_year, metadata: Dict[str, Any]) -> Tuple[str, int]:
    """
    Picks the company and year to save: the LLM's value when well-formed, else the
    filename/header detection in `metadata`. Raises when either is still unknown.
    """
    company = llm_company.strip() if isinstance(llm_company, str) else ""
    if company.lower() in PLACEHOLDER_COMPANIES or len(company) > 100:  # financial_metrics.company is VARCHAR(100)
        company = ""
    company = company or metadata.get("company")

    year_match = YEAR_PATTERN.search(str(llm_year or ""))
    year = year_match.group(1) if year_match else metadata.get("year")

    if not company:
        raise ValueError("Could not determine the company from the document or its filename")
    if not year:
        raise ValueError("Could not determine the report year from the document or its filename")
    return company, int(year)


class DocumentParser:
    """
    Parses financial reports (SEC Form 10-K/10-Q), as PDF or EDGAR HTML, into structured text and metadata.
    """

    @staticmethod
    def parse_document_bytes(file_bytes: bytes, filename: str = "") -> Tuple[str, Dict[str, Any]]:
        """
        Parses raw PDF or HTML (.htm/.html, as EDGAR serves 10-Ks) bytes into full text and extracted metadata.
        """
        full_text_pages = []
        filetype = "html" if filename.lower().endswith((".htm", ".html")) else "pdf"
        doc = fitz.open(stream=file_bytes, filetype=filetype)

        total_pages = len(doc)
        logger.info(f"Parsing {filetype.upper()} ({filename}) containing {total_pages} pages...")

        for page_num in range(total_pages):
            page = doc[page_num]
            page_text = page.get_text("text")
            if page_text.strip():
                full_text_pages.append(page_text.strip())

        doc.close()
        combined_text = "\n\n".join(full_text_pages)
        if not combined_text:
            raise ValueError("Document has no extractable text (scanned or blank pages need OCR first)")

        # Extract company and year heuristics from filename or opening pages
        company, year = DocumentParser._detect_company_and_year(filename, combined_text[:3000])

        metadata = {
            "filename": filename,
            "total_pages": total_pages,
            "company": company,
            "year": year,
            "char_count": len(combined_text)
        }

        return combined_text, metadata

    @staticmethod
    def _detect_company_and_year(filename: str, header_text: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Infers company name and report year from the filename, then the first page text.
        Matches whole words only; None when nothing matches.
        """
        # "tesla_2022_10k.pdf" -> "tesla 2022 10k pdf", so \b also splits on underscores
        sources = [re.sub(r"[\W_]+", " ", s.lower()) for s in (filename, header_text)]

        detected_year = next((m.group(1) for s in sources if (m := YEAR_PATTERN.search(s))), None)
        detected_company = next(
            (name for s in sources for name, aliases in KNOWN_COMPANIES
             if any(re.search(rf"\b{alias}\b", s) for alias in aliases)),
            None
        )
        return detected_company, detected_year


document_parser = DocumentParser()
