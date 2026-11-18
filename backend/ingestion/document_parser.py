import io
import logging
import re
from typing import Dict, Any, Tuple
import pymupdf as fitz

logger = logging.getLogger("backend.ingestion.parser")


class DocumentParser:
    """
    Parses PDF financial reports (SEC Form 10-K/10-Q) into structured text and metadata.
    """

    @staticmethod
    def parse_pdf_bytes(pdf_bytes: bytes, filename: str = "") -> Tuple[str, Dict[str, Any]]:
        """
        Parses raw PDF bytes into full text and extracted metadata.
        """
        full_text_pages = []
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")

        total_pages = len(doc)
        logger.info(f"Parsing PDF ({filename}) containing {total_pages} pages...")

        for page_num in range(total_pages):
            page = doc[page_num]
            page_text = page.get_text("text")
            if page_text.strip():
                full_text_pages.append(page_text.strip())

        doc.close()
        combined_text = "\n\n".join(full_text_pages)
        if not combined_text:
            raise ValueError("PDF has no extractable text (scanned or blank pages need OCR first)")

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
    def _detect_company_and_year(filename: str, header_text: str) -> Tuple[str, str]:
        """
        Infers company name and report year from filename or first page text.
        """
        detected_company = "Unknown Corp"
        detected_year = "2024"

        # Check year pattern (e.g. 2020-2030)
        year_match = re.search(r'\b(202[0-9]|201[5-9])\b', filename)
        if not year_match:
            year_match = re.search(r'\b(202[0-9]|201[5-9])\b', header_text)
        if year_match:
            detected_year = year_match.group(1)

        # Common company names in financial filings
        common_companies = [
            ("Tesla", ["tesla", "tsla"]),
            ("Apple", ["apple", "aapl"]),
            ("Microsoft", ["microsoft", "msft"]),
            ("Amazon", ["amazon", "amzn"]),
            ("Google", ["alphabet", "google", "googl"]),
            ("NVIDIA", ["nvidia", "nvda"]),
            ("Meta", ["meta", "facebook"])
        ]

        lower_fn = filename.lower()
        lower_header = header_text.lower()

        for name, patterns in common_companies:
            if any(p in lower_fn or p in lower_header for p in patterns):
                detected_company = name
                break

        return detected_company, detected_year


document_parser = DocumentParser()
