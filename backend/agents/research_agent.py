import json
import logging
import re
from typing import Dict, Any, List, Optional
from botocore.exceptions import BotoCoreError, ClientError

from backend.config.settings import get_settings
from backend.llm.bedrock_client import bedrock_client
from backend.tools.ticker_tool import ticker_tool
from backend.tools.sec_edgar_tool import sec_edgar_tool
from backend.tools.yahoo_finance_tool import yahoo_finance_tool

logger = logging.getLogger("backend.agents.research")
settings = get_settings()


class ResearchAgent:
    """
    Autonomous Financial Research Agent powered by Amazon Bedrock Claude 3 Haiku.
    Implements Bedrock Converse API with Tool Calling to autonomously resolve tickers
    and retrieve up to 5 years of historical 10-K filings from SEC EDGAR.
    """

    SYSTEM_PROMPT = """You are an elite Autonomous Financial Research Agent.
You assist investors by investigating public companies, retrieving real-time stock market data,
locating official SEC EDGAR 10-K filings, and synthesizing financial insights.

When asked about a public company:
1. Use `lookup_company_ticker` to resolve the company to its official ticker and SEC CIK.
2. Use `fetch_live_market_data` to retrieve real-time stock price, day change, market capitalization, P/E ratio, and Wall Street consensus.
3. Use `fetch_sec_10k_filings` to retrieve recent 10-K annual reports (up to 5 years).
4. Use `query_processed_metrics` to check if financial KPIs are already stored in the platform database.
5. Present a comprehensive, executive financial report synthesizing live market valuation with audited SEC filing history.
"""

    TOOLS_CONFIG = {
        "tools": [
            {
                "toolSpec": {
                    "name": "lookup_company_ticker",
                    "description": "Resolves a company name to its stock ticker and official SEC CIK number.",
                    "inputSchema": {
                        "json": {
                            "type": "object",
                            "properties": {
                                "company_name": {
                                    "type": "string",
                                    "description": "Name of the company (e.g., Apple, Tesla, Microsoft)."
                                }
                            },
                            "required": ["company_name"]
                        }
                    }
                }
            },
            {
                "toolSpec": {
                    "name": "fetch_live_market_data",
                    "description": "Fetches real-time stock quotes, market cap, P/E ratios, and analyst consensus from Yahoo Finance.",
                    "inputSchema": {
                        "json": {
                            "type": "object",
                            "properties": {
                                "ticker": {
                                    "type": "string",
                                    "description": "The stock ticker symbol (e.g. AAPL, TSLA, MSFT)."
                                }
                            },
                            "required": ["ticker"]
                        }
                    }
                }
            },
            {
                "toolSpec": {
                    "name": "fetch_sec_10k_filings",
                    "description": "Fetches official SEC EDGAR 10-K annual filings for a company (up to 5 years).",
                    "inputSchema": {
                        "json": {
                            "type": "object",
                            "properties": {
                                "ticker_or_company": {
                                    "type": "string",
                                    "description": "The stock ticker (e.g. AAPL) or company name."
                                },
                                "limit_years": {
                                    "type": "integer",
                                    "description": "Number of years of historical 10-K reports (1 to 5).",
                                    "default": 5
                                }
                            },
                            "required": ["ticker_or_company"]
                        }
                    }
                }
            },
            {
                "toolSpec": {
                    "name": "query_processed_metrics",
                    "description": "Queries the database for existing financial KPIs of a company.",
                    "inputSchema": {
                        "json": {
                            "type": "object",
                            "properties": {
                                "company": {
                                    "type": "string",
                                    "description": "Company name to search in the database."
                                }
                            },
                            "required": ["company"]
                        }
                    }
                }
            }
        ]
    }

    def execute_tool(self, tool_name: str, tool_input: Dict[str, Any]) -> Dict[str, Any]:
        """
        Dispatches tool execution to the appropriate backend tool.
        """
        logger.info(f"Executing tool '{tool_name}' with input: {tool_input}")

        if tool_name == "lookup_company_ticker":
            company_name = tool_input.get("company_name", "")
            return ticker_tool.resolve(company_name)

        elif tool_name == "fetch_live_market_data":
            ticker = tool_input.get("ticker", "")
            return yahoo_finance_tool.fetch_live_market_data(ticker)

        elif tool_name == "fetch_sec_10k_filings":
            ticker = tool_input.get("ticker_or_company", "")
            years = int(tool_input.get("limit_years", 5))
            return sec_edgar_tool.fetch_recent_10k_filings(ticker, limit_years=years)

        elif tool_name == "query_processed_metrics":
            company = tool_input.get("company", "")
            try:
                from backend.database.metrics import get_metrics
                all_metrics = get_metrics()
                matching = [m for m in all_metrics if company.lower() in str(m.get("company", "")).lower()]
                return {"success": True, "metrics": matching}
            except Exception as exc:
                return {"success": False, "error": str(exc), "metrics": []}

        return {"error": f"Unknown tool: {tool_name}"}

    def run(self, user_prompt: str) -> Dict[str, Any]:
        """
        Executes the autonomous agent loop using configured LLM provider:
        - Google Gemini (Gemini 2.5 Flash with Tool Calling)
        - Amazon Bedrock (Claude 3 Haiku with Tool Calling)
        - Deterministic fallback if offline or credentials are unset
        """
        if settings.LLM_PROVIDER.lower() == "gemini":
            return self._run_gemini_agent(user_prompt)

        return self._run_bedrock_agent(user_prompt)

    def _run_gemini_agent(self, user_prompt: str) -> Dict[str, Any]:
        """
        Executes autonomous agent loop using Google Gemini 2.5 Flash Tool Calling.
        """
        from backend.llm.gemini_client import gemini_client
        client = gemini_client.client
        if client is None:
            logger.info("Gemini client not initialized (GEMINI_API_KEY missing). Falling back to local agent.")
            return self._run_local_fallback(user_prompt)

        try:
            from google.genai import types

            tools_executed = []

            def lookup_company_ticker(company_name: str) -> dict:
                """Resolves a company name to its stock ticker and official SEC CIK number."""
                tools_executed.append("lookup_company_ticker")
                return self.execute_tool("lookup_company_ticker", {"company_name": company_name})

            def fetch_live_market_data(ticker: str) -> dict:
                """Fetches real-time stock quotes, market cap, P/E ratios, and analyst consensus from Yahoo Finance."""
                tools_executed.append("fetch_live_market_data")
                return self.execute_tool("fetch_live_market_data", {"ticker": ticker})

            def fetch_sec_10k_filings(ticker_or_company: str, limit_years: int = 5) -> dict:
                """Fetches official SEC EDGAR 10-K annual filings for a company (up to 5 years)."""
                tools_executed.append("fetch_sec_10k_filings")
                return self.execute_tool("fetch_sec_10k_filings", {"ticker_or_company": ticker_or_company, "limit_years": limit_years})

            def query_processed_metrics(company: str) -> dict:
                """Queries processed financial KPI metrics stored in the platform database."""
                tools_executed.append("query_processed_metrics")
                return self.execute_tool("query_processed_metrics", {"company": company})

            logger.info(f"Invoking Gemini Tool Calling with {settings.GEMINI_MODEL_ID}...")
            response = client.models.generate_content(
                model=settings.GEMINI_MODEL_ID,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=self.SYSTEM_PROMPT,
                    tools=[lookup_company_ticker, fetch_live_market_data, fetch_sec_10k_filings, query_processed_metrics],
                    temperature=0.1,
                    max_output_tokens=2048,
                )
            )

            final_text = response.text or ""
            return {
                "success": True,
                "answer": final_text,
                "tools_used": tools_executed,
                "provider": f"Gemini ({settings.GEMINI_MODEL_ID})"
            }

        except Exception as exc:
            logger.warning(f"Gemini Tool Calling failed ({exc}). Running local deterministic agent fallback.")
            return self._run_local_fallback(user_prompt)

    def _run_bedrock_agent(self, user_prompt: str) -> Dict[str, Any]:
        """
        Executes autonomous agent loop using Bedrock Converse API with Tool Calling.
        """
        messages = [
            {
                "role": "user",
                "content": [{"text": user_prompt}]
            }
        ]

        tools_executed = []
        max_turns = 5
        turn = 0

        try:
            client = bedrock_client.client

            while turn < max_turns:
                turn += 1
                logger.info(f"Bedrock Agent converse turn {turn}...")

                response = client.converse(
                    modelId=settings.BEDROCK_TEXT_MODEL_ID,
                    messages=messages,
                    system=[{"text": self.SYSTEM_PROMPT}],
                    toolConfig=self.TOOLS_CONFIG,
                    inferenceConfig={"maxTokens": 2048, "temperature": 0.1}
                )

                stop_reason = response.get("stopReason")
                output_msg = response["output"]["message"]
                messages.append(output_msg)

                if stop_reason == "tool_use":
                    # Extract tool calls
                    tool_results_content = []
                    for content_block in output_msg.get("content", []):
                        if "toolUse" in content_block:
                            t_use = content_block["toolUse"]
                            t_id = t_use["toolUseId"]
                            t_name = t_use["name"]
                            t_input = t_use.get("input", {})

                            result = self.execute_tool(t_name, t_input)
                            tools_executed.append({"tool": t_name, "input": t_input, "result": result})

                            tool_results_content.append({
                                "toolResult": {
                                    "toolUseId": t_id,
                                    "content": [{"json": result}]
                                }
                            })

                    # Send tool results back to Claude 3 Haiku
                    messages.append({
                        "role": "user",
                        "content": tool_results_content
                    })

                elif stop_reason in ["end_turn", "stop_sequence"]:
                    # Agent completed its thoughts
                    final_text = ""
                    for block in output_msg.get("content", []):
                        if "text" in block:
                            final_text += block["text"]

                    return {
                        "success": True,
                        "answer": final_text,
                        "tools_used": tools_executed,
                        "turns": turn
                    }

            # If max turns reached, pull last text
            final_text = ""
            for block in output_msg.get("content", []):
                if "text" in block:
                    final_text += block["text"]
            return {
                "success": True,
                "answer": final_text,
                "tools_used": tools_executed,
                "turns": turn
            }

        except (BotoCoreError, ClientError, Exception) as exc:
            logger.warning(f"Bedrock Tool Calling converse failed ({exc}). Running local deterministic agent fallback.")
            return self._run_local_fallback(user_prompt)

    def _run_local_fallback(self, user_prompt: str) -> Dict[str, Any]:
        """
        Deterministic local fallback agent used when AWS Bedrock is offline or awaiting credentials.
        Extracts company name, resolves ticker, fetches SEC filings, and formats an executive summary.
        """
        tools_executed = []
        # Detect all companies mentioned in prompt
        company_aliases = {
            "google": "Alphabet",
            "googl": "Alphabet",
            "alphabet": "Alphabet",
            "apple": "Apple",
            "aapl": "Apple",
            "tesla": "Tesla",
            "tsla": "Tesla",
            "microsoft": "Microsoft",
            "msft": "Microsoft",
            "amazon": "Amazon",
            "amzn": "Amazon",
            "nvidia": "NVIDIA",
            "nvda": "NVIDIA",
            "meta": "Meta",
            "netflix": "Netflix",
            "walmart": "Walmart"
        }

        detected_entities = []
        for alias, normalized in company_aliases.items():
            if re.search(r'\b' + re.escape(alias) + r'\b', user_prompt.lower()):
                if normalized not in detected_entities:
                    detected_entities.append(normalized)

        # Multi-company comparison mode
        if len(detected_entities) >= 2:
            multi_records = []
            for comp in detected_entities:
                t_res = self.execute_tool("lookup_company_ticker", {"company_name": comp})
                tools_executed.append({"tool": "lookup_company_ticker", "input": {"company_name": comp}, "result": t_res})
                
                m_res = {"success": False}
                f_res = {"filings": []}
                if t_res.get("success"):
                    t_sym = t_res["ticker"]
                    m_res = self.execute_tool("fetch_live_market_data", {"ticker": t_sym})
                    tools_executed.append({"tool": "fetch_live_market_data", "input": {"ticker": t_sym}, "result": m_res})
                    f_res = self.execute_tool("fetch_sec_10k_filings", {"ticker_or_company": t_sym, "limit_years": 3})
                    tools_executed.append({"tool": "fetch_sec_10k_filings", "input": {"ticker": t_sym}, "result": f_res})

                q_res = self.execute_tool("query_processed_metrics", {"company": comp})
                tools_executed.append({"tool": "query_processed_metrics", "input": {"company": comp}, "result": q_res})

                multi_records.append({
                    "company": t_res.get("company", comp),
                    "ticker": t_res.get("ticker", "N/A"),
                    "cik": t_res.get("cik", "N/A"),
                    "market": m_res,
                    "filings": f_res.get("filings", []),
                    "metrics": q_res.get("metrics")
                })

            # Format multi-company comparative report
            title_tickers = " vs ".join([r["ticker"] for r in multi_records])
            lines = [
                f"### Multi-Company Institutional Benchmark: {title_tickers}",
                f"Comparative intelligence audit across {len(multi_records)} public entities.",
                "",
                "| Company | Ticker | Price | Day Chg | Market Cap | Trailing P/E | Fwd P/E | Wall St Target | Consensus |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |"
            ]

            for r in multi_records:
                m = r["market"]
                price = m.get("current_price", "N/A") if m.get("success") else "N/A"
                chg = m.get("day_change", "N/A") if m.get("success") else "N/A"
                mcap = m.get("market_cap", "N/A") if m.get("success") else "N/A"
                t_pe = str(m.get("trailing_pe", "N/A")) if m.get("success") else "N/A"
                f_pe = str(m.get("forward_pe", "N/A")) if m.get("success") else "N/A"
                tgt = m.get("analyst_target_price", "N/A") if m.get("success") else "N/A"
                cons = m.get("analyst_consensus", "N/A") if m.get("success") else "N/A"
                lines.append(f"| **{r['company']}** | `{r['ticker']}` | {price} | {chg} | {mcap} | {t_pe} | {f_pe} | {tgt} | {cons} |")

            lines.extend([
                "",
                "**Comparative Executive Analysis & Peer Insights:**"
            ])

            for r in multi_records:
                t = r["ticker"]
                f_count = len(r["filings"])
                latest_f = r["filings"][0] if r["filings"] else None
                f_str = f"Latest 10-K: FY{latest_f.get('year')} ({latest_f.get('filing_date', 'N/A')})" if latest_f else "10-Ks synced"
                lines.append(f"* **{r['company']} (`{t}`):** {f_str} on SEC EDGAR. Multiples reflect peer valuation positioning.")

            lines.extend([
                "",
                "**Benchmarking Conclusion:**",
                "Review the side-by-side operating margins, revenue scale, and cash flow conversion in the **Multi-Benchmark** analytical table to evaluate risk-adjusted capital allocation across these peers."
            ])

            return {
                "success": True,
                "answer": "\n".join(lines),
                "tools_used": tools_executed,
                "turns": 1,
                "mode": "deterministic_multi_benchmark"
            }

        # Single company detection
        company_query = detected_entities[0] if detected_entities else None

        if not company_query:
            words = user_prompt.split()
            company_query = words[-1] if words else "Apple"

        # 1. Resolve ticker
        ticker_res = self.execute_tool("lookup_company_ticker", {"company_name": company_query})
        tools_executed.append({"tool": "lookup_company_ticker", "input": {"company_name": company_query}, "result": ticker_res})

        market_res = {"success": False}
        filings_res = {"filings": []}
        if ticker_res.get("success"):
            # 2. Fetch live market stats from Yahoo Finance
            market_res = self.execute_tool("fetch_live_market_data", {"ticker": ticker_res["ticker"]})
            tools_executed.append({"tool": "fetch_live_market_data", "input": {"ticker": ticker_res["ticker"]}, "result": market_res})

            # 3. Fetch SEC 10-Ks
            filings_res = self.execute_tool("fetch_sec_10k_filings", {"ticker_or_company": ticker_res["ticker"], "limit_years": 5})
            tools_executed.append({"tool": "fetch_sec_10k_filings", "input": {"ticker": ticker_res["ticker"]}, "result": filings_res})

        # 4. Query local metrics
        metrics_res = self.execute_tool("query_processed_metrics", {"company": company_query})
        tools_executed.append({"tool": "query_processed_metrics", "input": {"company": company_query}, "result": metrics_res})

        # Format synthetic answer
        company_name = ticker_res.get("company", company_query.title())
        ticker = ticker_res.get("ticker", "UNKNOWN")
        filings = filings_res.get("filings", [])

        lines = [
            f"### Executive Intelligence Report: {company_name} ({ticker})",
            f"**SEC Central Index Key (CIK):** `{ticker_res.get('cik', 'N/A')}`",
            ""
        ]

        if market_res.get("success"):
            lines.extend([
                "**Live Market Data (Yahoo Finance):**",
                f"* **Current Price:** `{market_res.get('current_price')}` ({market_res.get('day_change')})",
                f"* **Market Capitalization:** `{market_res.get('market_cap')}`",
                f"* **52-Week Trading Range:** `{market_res.get('fifty_two_week_range')}`",
                f"* **Valuation Multiples:** Trailing P/E: `{market_res.get('trailing_pe')}` | Forward P/E: `{market_res.get('forward_pe')}`",
                f"* **Wall Street Target:** `{market_res.get('analyst_target_price')}` (Consensus: **{market_res.get('analyst_consensus')}**)",
                ""
            ])

        lines.append(f"**Historical 10-K Filings Discovered on SEC EDGAR (Last {len(filings)} Years):**")

        for f in filings:
            lines.append(
                f"* **{f.get('year')} Form 10-K** (Period: {f.get('report_date', 'N/A')}, Filed: {f.get('filing_date', 'N/A')}) — [SEC Archive Link]({f.get('url')})"
            )

        if not filings:
            lines.append("* *No external SEC filings downloaded yet or offline mode active.*")

        lines.extend([
            "",
            "**Active Pipeline Status:**",
            f"The agent successfully triggered automated retrieval for {company_name}. "
            "Filings can be passed into the asynchronous S3 + Step Functions pipeline for full parsing, Titan embedding, and Claude 3 Haiku KPI extraction."
        ])

        return {
            "success": True,
            "answer": "\n".join(lines),
            "tools_used": tools_executed,
            "turns": 1,
            "mode": "deterministic_fallback"
        }


research_agent = ResearchAgent()
