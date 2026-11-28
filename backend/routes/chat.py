import logging
import re
from typing import Any, Dict, Literal, Optional
from fastapi import APIRouter, HTTPException, Request, Depends
from pydantic import BaseModel

from backend.config.settings import get_settings
from backend.llm import get_llm_client
from backend.vectorstore.pgvector_store import vector_store
from backend.agents.research_agent import research_agent
from backend.tools.ticker_tool import ticker_tool
from backend.config.security import limiter, verify_api_key

logger = logging.getLogger("backend.routes.chat")
router = APIRouter()


def _whole_words(phrases):
    return re.compile(r"\b(?:" + "|".join(re.escape(p) for p in phrases) + r")\b")


# Auto mode: public investigation, filings, or comparisons go to the agent. Whole words only, so "sector" is not "sec".
AGENT_TRIGGERS = _whole_words([
    "report on", "give me a report", "fetch", "download",
    "sec", "edgar", "filing", "filings", "cik", "investigate",
    "10-k", "10k",
    "compare", "comparison", "better", "versus", "vs", "benchmark",
    "peers", "difference", "ranking", "which company", "which companies"
])
COMPANY_MENTIONS = _whole_words([
    "google", "alphabet", "googl", "apple", "aapl", "tesla", "tsla",
    "microsoft", "msft", "amazon", "amzn", "nvidia", "nvda", "meta"
])
# Where a fetch_metrics row came from, as the LLM and the reader should see it.
SOURCE_LABELS = {
    "database": "Extracted from a stored 10-K",
    "sample": "Sample data, not from your filings",
}


class ChatRequest(BaseModel):
    question: Optional[str] = None
    query: Optional[str] = None
    message: Optional[str] = None
    company: Optional[str] = None
    year: Optional[int] = None
    mode: Literal["auto", "agent", "rag"] = "auto"

    def get_prompt(self) -> str:
        return (self.message or self.question or self.query or "").strip()


def _chat_response(answer: Optional[str], sources: list, mode: str, provider: Optional[str],
                   degraded_reason: Optional[str]) -> Dict[str, Any]:
    """answer is None when nothing usable came back; degraded_reason says why an answer is missing or weaker."""
    return {
        "answer": answer,
        "response": answer,
        "sources": sources,
        "agentic": mode == "agent",
        "mode": mode,
        "provider": provider,
        "degraded": degraded_reason is not None,
        "degraded_reason": degraded_reason
    }


@router.post("/chat", dependencies=[Depends(verify_api_key)])
@limiter.limit("20/minute")
def chat(request: Request, body: ChatRequest):
    """
    A plain def: FastAPI runs it in its threadpool, so the blocking agent, search and Gemini
    calls below never stall the event loop for other requests.

    Dual-mode Chat endpoint:
    1. Agentic Mode: Triggered for public company investigation ("Give me a report on...", "Fetch filings...")
       via Gemini function calling and SEC EDGAR.
    2. RAG QA Mode: Grounded question-answering across ingested filings using pgvector similarity search
       and Gemini.
    """
    try:
        user_query = body.get_prompt()
        if not user_query:
            raise HTTPException(status_code=400, detail="Query or question is required.")

        q_lower = user_query.lower()
        wants_agent = bool(AGENT_TRIGGERS.search(q_lower)) or len(set(COMPANY_MENTIONS.findall(q_lower))) >= 2

        # 1. Route to Autonomous Research Agent for public investigation, filings, or multi-company comparisons
        if body.mode == "agent" or (body.mode == "auto" and wants_agent):
            logger.info("Routing query to Autonomous Research Agent (Agentic / Multi-Entity Mode)...")
            agent_result = research_agent.run(user_query)
            return _chat_response(
                agent_result["answer"] or None, agent_result["tools_used"], "agent",
                agent_result["provider"], agent_result["degraded_reason"]
            )

        # 2. Standard Grounded RAG flow across pgvector store
        context_reason = None
        try:
            chunks = vector_store.similarity_search(
                query=user_query,
                company=body.company,
                year=str(body.year) if body.year else None,
                k=4
            )
        except Exception as search_exc:
            logger.warning(f"Similarity search unavailable ({search_exc}).")
            chunks, context_reason = [], "vector_search_unavailable"

        context_texts = [c.get("content", "") for c in chunks if c.get("content")]
        context = "\n\n---\n\n".join(context_texts)

        # Fallback to structured metrics (stored or sample) if vector store has no indexed chunks
        if not context:
            context_reason = context_reason or "no_context"
            from backend.app import fetch_metrics
            metrics_list = fetch_metrics()
            target_entity = (body.company or "").lower()
            for sym in ["google", "alphabet", "googl", "apple", "aapl", "tesla", "tsla", "microsoft", "msft"]:
                if sym in q_lower:
                    target_entity = sym
                    break

            matched_metrics = [
                m for m in metrics_list
                if target_entity and (target_entity in m.get("company", "").lower() or target_entity in m.get("ticker", "").lower())
            ]
            if not matched_metrics:
                matched_metrics = metrics_list  # include all monitored entities

            context_parts = []
            for m in matched_metrics:
                context_parts.append(
                    f"{SOURCE_LABELS[m['source']]}: {m.get('company')} ({m.get('ticker', '')}) - FY{m.get('year', '2023')}:\n"
                    f"- Revenue: {m.get('revenue')}\n"
                    f"- Operating Income: {m.get('operating_income')}\n"
                    f"- GAAP Net Income: {m.get('net_income')}\n"
                    f"- Operating Cash Flow: {m.get('cash_flow')}\n"
                    f"- Total Assets: {m.get('total_assets')}\n"
                    f"- Total Liabilities: {m.get('total_liabilities')}\n"
                    f"- Key Growth Drivers: {', '.join(m.get('growth_drivers') or [])}\n"
                    f"- Item 1A Risk Factors: {', '.join(m.get('risk_factors') or [])}"
                )
            context = "\n\n---\n\n".join(context_parts)

        system_prompt = (
            "You are ALEX Co-Pilot, an elite institutional Wall Street financial analyst and investor intelligence specialist. "
            "Present your answers using crisp, professional GitHub Markdown (bold metrics, bullet points, headers, and clean tables where applicable). "
            "Deliver deep, actionable analytical insights citing exact numbers from the provided filings and financial metrics. "
            "Calculate operating margins, solvency, or cash generation efficiency when helpful, and explain what the figures mean for investors."
        )

        user_prompt = f"""Context from corporate filings:
----------------------------------------
{context if context else 'No specific report excerpts found.'}
----------------------------------------

User Question: {user_query}

Analyst Answer:"""

        settings = get_settings()
        try:
            result = get_llm_client().complete(
                prompt=user_prompt,
                system_prompt=system_prompt,
                max_tokens=2048,
                temperature=0.2,
                thinking_budget=512  # thinking counts against max_tokens; 2.5 Pro can't turn it off, so not 0
            )
            provider, llm_reason = result["provider"], result["degraded_reason"]
            # A guardrail's canned refusal is not an analyst answer.
            answer = None if llm_reason == "guardrail" else result["text"] or None
        except Exception as llm_exc:
            logger.warning(f"LLM ({settings.GEMINI_MODEL_ID}) invocation failed ({llm_exc}). Providing fallback analyst response.")
            provider, llm_reason, answer = None, "llm_unavailable", None
            # Retrieve available structured metrics for the requested company only
            matched = None
            if body.company:
                from backend.app import fetch_metrics
                target = ticker_tool.resolve(body.company)
                matched = next(
                    (m for m in fetch_metrics() if ticker_tool.same_company(target, ticker_tool.resolve(m.get("company", "")))),
                    None
                )

            if matched:
                provider = "template_fallback"
                c_name = matched.get("company")
                yr = matched.get("year", "2023")
                growth_list = "\n".join(f"* {d}" for d in matched.get("growth_drivers") or [])
                risk_list = "\n".join(f"* {r}" for r in matched.get("risk_factors") or [])
                answer = (
                    f"### Financial Summary: {c_name} (FY{yr})\n\n"
                    f"_{SOURCE_LABELS[matched['source']]}._\n\n"
                    f"* **Revenue:** `{matched.get('revenue')}`\n"
                    f"* **GAAP Net Income:** `{matched.get('net_income')}`\n"
                    f"* **Operating Income:** `{matched.get('operating_income')}`\n"
                    f"* **Operating Cash Flow:** `{matched.get('cash_flow')}`\n"
                    f"* **Balance Sheet:** Total Assets `{matched.get('total_assets')}` vs Liabilities `{matched.get('total_liabilities')}`\n\n"
                    f"**Core Growth Drivers:**\n{growth_list}\n\n"
                    f"**Disclosed Risk Factors (Item 1A):**\n{risk_list}"
                )

        sources = [
            {
                "company": c.get("company"),
                "year": c.get("year"),
                "chunk_index": c.get("chunk_index"),
                "distance": c.get("distance")
            }
            for c in chunks
        ]
        return _chat_response(answer, sources, "rag", provider, llm_reason or context_reason)

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error handling chat request: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))
