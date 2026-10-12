import logging
from typing import Optional
from fastapi import APIRouter, HTTPException, Request, Depends
from pydantic import BaseModel

from backend.config.settings import get_settings
from backend.llm import get_llm_client
from backend.vectorstore.pgvector_store import vector_store
from backend.agents.research_agent import research_agent
from backend.config.security import limiter, verify_api_key

logger = logging.getLogger("backend.routes.chat")
router = APIRouter()


class ChatRequest(BaseModel):
    question: Optional[str] = None
    query: Optional[str] = None
    company: Optional[str] = None
    year: Optional[int] = None

    def get_prompt(self) -> str:
        return (self.question or self.query or "").strip()


@router.post("/chat", dependencies=[Depends(verify_api_key)])
@limiter.limit("20/minute")
async def chat(request: Request, body: ChatRequest):
    """
    Dual-mode Chat endpoint:
    1. Agentic Mode: Triggered for public company investigation ("Give me a report on...", "Fetch filings...")
       via Bedrock Tool Calling and SEC EDGAR.
    2. RAG QA Mode: Grounded question-answering across ingested filings using pgvector similarity search
       and Claude 3 Haiku.
    """
    try:
        user_query = body.get_prompt()
        if not user_query:
            raise HTTPException(status_code=400, detail="Query or question is required.")

        q_lower = user_query.lower()
        agent_triggers = [
            "report on", "give me a report", "fetch", "download", 
            "sec", "edgar", "filing", "filings", "cik", "investigate",
            "10-k", "10k"
        ]

        # 1. Route to Autonomous Research Agent if requesting public company investigation
        if any(trigger in q_lower for trigger in agent_triggers) and not body.company:
            logger.info("Routing query to Autonomous Research Agent...")
            agent_result = research_agent.run(user_query)
            ans = agent_result.get("answer", "Agent finished analysis.")
            return {
                "answer": ans,
                "response": ans,
                "sources": agent_result.get("tools_used", []),
                "agentic": True
            }

        # 2. Standard Grounded RAG flow across pgvector store
        chunks = vector_store.similarity_search(
            query=user_query,
            company=body.company,
            year=str(body.year) if body.year else None,
            k=4
        )

        context_texts = [c.get("content", "") for c in chunks if c.get("content")]
        context = "\n\n---\n\n".join(context_texts)

        system_prompt = (
            "You are an elite Wall Street financial analyst and investor intelligence specialist. "
            "Your answers must be clear, precise, and rigorously grounded in the provided report excerpts. "
            "Cite relevant numbers, drivers, and risks where available. "
            "If the context does not contain sufficient data to answer the question, state that clearly."
        )

        user_prompt = f"""Context from corporate filings:
----------------------------------------
{context if context else 'No specific report excerpts found.'}
----------------------------------------

User Question: {user_query}

Analyst Answer:"""

        settings = get_settings()
        try:
            answer = get_llm_client().generate_text(
                prompt=user_prompt,
                system_prompt=system_prompt,
                max_tokens=1024,
                temperature=0.2
            )
        except Exception as llm_exc:
            logger.warning(f"LLM ({settings.LLM_PROVIDER}) invocation failed ({llm_exc}). Providing fallback analyst response.")
            answer = (
                f"Based on the available report data for {body.company or 'the company'}: "
                f"We received your inquiry '{user_query}'. Please verify your {settings.LLM_PROVIDER.upper()} API credentials "
                f"in .env to generate live conversational completions."
            )

        return {
            "answer": answer,
            "response": answer,
            "sources": [
                {
                    "company": c.get("company"),
                    "year": c.get("year"),
                    "chunk_index": c.get("chunk_index"),
                    "distance": c.get("distance")
                }
                for c in chunks
            ],
            "agentic": False
        }

    except Exception as exc:
        logger.error(f"Error handling chat request: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))
