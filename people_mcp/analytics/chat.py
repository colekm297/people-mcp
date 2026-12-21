"""Conversational People Analytics Orchestrator (Flagship Multi-Turn Engine).

Pairs a budget-capped hosted LLM API (Gemini 2.5 Flash via GEMINI_API_KEY,
strictly capped at $5.00/mo in SQLite) with a rich multi-intent local planner
and follow-up context tracker across ALL 7 executive outcome categories,
3-year FEVS trajectories (2022–2024), Anthropic task-level AI automation vs.
augmentation, quarterly hierarchical driver attribution (with bootstrap 95% CIs
and 5-fold CV R²), bureau outlier diagnostics, non-linear threshold curves,
86-bureau scatter plots, and Layer 2 controlled read-only SQL fallback.

Adaptive output format (never a rigid forced template):
  - Quick factual questions -> concise plain prose only
  - Comparisons, trends, scatters, drivers, stacked breakdowns -> best visual(s)
  - Tabular requests -> sortable, filterable table with CSV export
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
import uuid
from typing import Any

from .engine import PeopleAnalyticsEngine
from .governance import AnalyticsAccessDenied, AnalyticsRole, get_role
from .storage import AnalyticsStore

GEMINI_INPUT_USD_PER_M = 0.15
GEMINI_OUTPUT_USD_PER_M = 0.60
GEMINI_MODEL = os.environ.get("PEOPLE_ANALYTICS_GEMINI_MODEL", "gemini-2.5-flash")

DEPT_ALIASES: dict[str, str] = {
    "defense": "DOD", "dod": "DOD", "pentagon": "DOD", "army": "DOD", "navy": "DOD", "air force": "DOD",
    "homeland security": "HS", "homeland": "HS", "dhs": "HS",
    "treasury": "TR",
    "health and human services": "HE", "health & human services": "HE", "hhs": "HE",
    "agriculture": "AG", "usda": "AG",
    "commerce": "CM",
    "labor": "DL", "dol": "DL",
}

BUREAU_ALIASES: dict[str, tuple[str, str]] = {
    "census": ("CM63", "U.S. Census Bureau"),
    "noaa": ("CM54", "NOAA"),
    "uspto": ("CM56", "Patent and Trademark Office"),
    "patent": ("CM56", "Patent and Trademark Office"),
    "nist": ("CM57", "NIST"),
    "irs": ("TR93", "Internal Revenue Service"),
    "fda": ("HE36", "Food and Drug Administration"),
    "nih": ("HE38", "National Institutes of Health"),
    "cdc": ("HE39", "Centers for Disease Control and Prevention"),
    "cms": ("HE70", "Centers for Medicare & Medicaid Services"),
    "forest service": ("AG11", "Forest Service"),
    "cbp": ("HSBD", "Customs and Border Protection"),
    "tsa": ("HSBC", "Transportation Security Administration"),
    "fema": ("HSCB", "FEMA"),
    "ice": ("HSBB", "ICE"),
    "cisa": ("HSCA", "CISA"),
    "uscis": ("HSAB", "USCIS"),
    "secret service": ("HSAD", "U.S. Secret Service"),
    "coast guard": ("HSAC", "U.S. Coast Guard"),
    "osha": ("DLSH", "OSHA"),
    "bls": ("DLLS", "Bureau of Labor Statistics"),
    "space force": ("AF4G", "U.S. Space Force"),
    "corps of engineers": ("ARCE", "U.S. Army Corps of Engineers"),
}

FUNCTION_KEYWORDS: dict[str, str] = {
    "healthcare": "Healthcare & Clinical", "clinical": "Healthcare & Clinical", "medical": "Healthcare & Clinical",
    "science": "Science & Research", "research": "Science & Research", "scientist": "Science & Research",
    "engineering": "Engineering & Architecture", "engineer": "Engineering & Architecture",
    "data": "Data, Math & Information Technology", "tech": "Data, Math & Information Technology", "it ": "Data, Math & Information Technology", "software": "Data, Math & Information Technology", "cyber": "Data, Math & Information Technology",
    "legal": "Legal, Regulatory & Compliance", "regulatory": "Legal, Regulatory & Compliance", "attorney": "Legal, Regulatory & Compliance", "compliance": "Legal, Regulatory & Compliance",
    "law enforcement": "Safety, Security & Law Enforcement", "security": "Safety, Security & Law Enforcement", "safety": "Safety, Security & Law Enforcement", "fire": "Safety, Security & Law Enforcement",
    "finance": "Finance, Accounting & Economics", "accounting": "Finance, Accounting & Economics", "budget": "Finance, Accounting & Economics",
    "operations": "General Operations & Administration", "admin": "General Operations & Administration",
    "human resources": "Human Resources & Talent", "hr ": "Human Resources & Talent", "talent": "Human Resources & Talent",
    "supply chain": "Supply Chain, Logistics & Transportation", "logistics": "Supply Chain, Logistics & Transportation", "transportation": "Supply Chain, Logistics & Transportation",
    "communications": "Communications, Education & Public Affairs", "education": "Communications, Education & Public Affairs",
    "facilities": "Facilities, Maintenance & Skilled Trades", "maintenance": "Facilities, Maintenance & Skilled Trades", "trades": "Facilities, Maintenance & Skilled Trades",
}


def _short_name(name: str) -> str:
    s = str(name or "").strip()
    replacements = [
        ("DEPARTMENT OF THE ", ""),
        ("DEPARTMENT OF ", ""),
        ("U.S. ", ""),
        ("NATIONAL OCEANIC AND ATMOSPHERIC ADMINISTRATION", "NOAA"),
        ("NATIONAL INSTITUTE OF STANDARDS AND TECHNOLOGY", "NIST"),
        ("PATENT AND TRADEMARK OFFICE", "USPTO"),
        ("CENTERS FOR DISEASE CONTROL AND PREVENTION", "CDC"),
        ("CENTERS FOR MEDICARE & MEDICAID SERVICES", "CMS"),
        ("FOOD AND DRUG ADMINISTRATION", "FDA"),
        ("NATIONAL INSTITUTES OF HEALTH", "NIH"),
        ("INTERNAL REVENUE SERVICE", "IRS"),
        ("CUSTOMS AND BORDER PROTECTION", "CBP"),
        ("TRANSPORTATION SECURITY ADMINISTRATION", "TSA"),
        ("FEDERAL EMERGENCY MANAGEMENT AGENCY", "FEMA"),
        ("CITIZENSHIP AND IMMIGRATION SERVICES", "USCIS"),
        ("IMMIGRATION AND CUSTOMS ENFORCEMENT", "ICE"),
        ("CYBERSECURITY AND INFRASTRUCTURE SECURITY AGENCY", "CISA"),
        ("OCCUPATIONAL SAFETY AND HEALTH ADMINISTRATION", "OSHA"),
        ("MINE SAFETY AND HEALTH ADMINISTRATION", "MSHA"),
        ("BUREAU OF LABOR STATISTICS", "BLS"),
        ("HEALTH AND HUMAN SERVICES", "Health & Human Services"),
        ("HOMELAND SECURITY", "Homeland Security"),
    ]
    up = s.upper()
    for old, new in replacements:
        if up == old or up.startswith(old):
            s = new + (s[len(old):] if new == "" else "")
            up = s.upper()
    if s.isupper():
        s = s.title()
        for acro in ("Noaa", "Nist", "Uspto", "Cdc", "Cms", "Fda", "Nih", "Irs", "Cbp", "Tsa", "Fema", "Ice", "Cisa", "Uscis", "Osha", "Msha", "Bls", "Dod", "Dhs", "Hhs"):
            s = re.sub(rf"\b{acro}\b", acro.upper(), s)
    return s


def _fmt_int(v: Any) -> str:
    if v is None:
        return "Suppressed (<5)"
    if isinstance(v, str):
        return v
    return f"{int(round(float(v))):,}"


def _fmt_usd(v: Any) -> str:
    if v is None:
        return "Not reported"
    if isinstance(v, str):
        return v
    return f"${int(round(float(v))):,}"


def _extract_entities(text: str) -> dict[str, Any]:
    low = f" {text.lower()} "
    depts: list[str] = []
    for k, code in DEPT_ALIASES.items():
        if re.search(rf"\b{re.escape(k.strip())}\b", low) and code not in depts:
            depts.append(code)
    bureaus: list[str] = []
    for k, (code, _) in BUREAU_ALIASES.items():
        if re.search(rf"\b{re.escape(k)}\b", low) and code not in bureaus:
            bureaus.append(code)
    funcs: list[str] = []
    for k, fn in FUNCTION_KEYWORDS.items():
        if k in low and fn not in funcs:
            funcs.append(fn)

    window = "13m"
    if any(p in low for p in ("month over month", "mom", "last month", "sep 2026", "september 2026")):
        window = "1m"
    elif any(p in low for p in ("3 month", "3-month", "3m", "last quarter", "q3 2026", "past quarter")):
        window = "3m"
    elif any(p in low for p in ("6 month", "6-month", "6m", "half year", "past six")):
        window = "6m"
    elif any(p in low for p in ("12 month", "12-month", "12m", "year over year", "yoy", "past year")):
        window = "12m"
    elif "q4 2025" in low:
        window = "2025q4"
    elif "q1 2026" in low:
        window = "2026q1"
    elif "q2 2026" in low:
        window = "2026q2"

    return {"departments": depts, "sub_agencies": bureaus, "functions": funcs, "window": window}


def _vis_id(prefix: str = "vis") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _enrich_followup_query(q: str, history: list[dict[str, str]] | None) -> str:
    """Resolve short conversational follow-ups ('what about NOAA?', 'break that down by function') from history."""
    if not history:
        return q
    low = q.lower().strip()
    short_followup = len(low.split()) <= 10 and any(
        low.startswith(p) for p in ("what about", "how about", "and for", "now ", "break that", "slice that", "filter to", "same for", "compare that", "show me that")
    )
    if not short_followup:
        return q
    prev_users = [m.get("content", "") for m in history if m.get("role") == "user" and m.get("content")]
    if not prev_users:
        return q
    prev_q = prev_users[-1]
    # Keep topic keywords from previous user question while letting new entities/window override
    topic_hints = []
    for kw in ("driver", "attrition", "drp", "deferred resignation", "pay", "salary", "fevs", "engagement", "ai exposure", "ai task", "span of control", "hiring", "restructuring", "scatter", "threshold", "trend"):
        if kw in prev_q.lower() and kw not in low:
            topic_hints.append(kw)
    if topic_hints:
        return f"{q} ({' '.join(topic_hints[:3])})"
    return q


class ConversationalAnalyst:
    """Orchestrates natural multi-turn questions over PeopleAnalyticsEngine."""

    def __init__(self, engine: PeopleAnalyticsEngine, store: AnalyticsStore) -> None:
        self.engine = engine
        self.store = store

    def llm_mode(self) -> str:
        if os.environ.get("GEMINI_API_KEY") and self.store.can_spend():
            return "gemini"
        return "local"

    def _polish_with_gemini(
        self,
        question: str,
        role: AnalyticsRole,
        data_summary: dict[str, Any],
        draft_markdown: str,
        history: list[dict[str, str]] | None = None,
    ) -> tuple[str, str]:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key or not self.store.can_spend(0.005):
            return draft_markdown, "local"

        system_prompt = (
            "You are a sharp, candid People Science & Workforce Analytics partner answering a question "
            "grounded strictly in real US federal workforce data (OPM 2025-2026, OPM FEVS 2022-2024, O*NET 31.1, "
            "and Anthropic Economic Index Dec 2026). Rules:\n"
            "- Write concise, natural plain human English. NO rigid forced templates, NO code backticks, NO SQL jargon.\n"
            "- Use ONLY numbers present in the verified data JSON. Never invent a figure.\n"
            "- Lead with the real takeaway in 1-2 crisp paragraphs (or short bullets when comparing 3+ items).\n"
            "- If a chart or table sits right below your prose, synthesize what stands out instead of listing every row.\n"
            "- Weave in material caveats naturally (e.g. DoD 0% public pay, hierarchical driver fallback, CV R²)."
        )
        compact_json = json.dumps(data_summary, default=str)[:9500]
        hist_text = ""
        if history:
            hist_text = "Recent turns:\n" + "\n".join(
                f"{m.get('role','user').title()}: {str(m.get('content',''))[:280]}" for m in history[-6:]
            ) + "\n\n"
        user_prompt = (
            f"{hist_text}Active Role: {role.label} ({role.scope_summary})\n"
            f"Question: {question}\n\nVerified Data:\n{compact_json}\n\nWrite the concise, natural answer."
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={api_key}"
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.25, "maxOutputTokens": 480},
        }
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=18) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            usage = data.get("usageMetadata", {})
            in_tok = int(usage.get("promptTokenCount", len(user_prompt) // 4))
            out_tok = int(usage.get("candidatesTokenCount", len(text) // 4))
            cost = (in_tok * GEMINI_INPUT_USD_PER_M + out_tok * GEMINI_OUTPUT_USD_PER_M) / 1_000_000.0
            self.store.record_usage(provider="gemini", model=GEMINI_MODEL, input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost)
            return text, "gemini"
        except Exception:
            return draft_markdown, "local"

    def execute_visual_spec(self, role: AnalyticsRole, query_spec: dict[str, Any]) -> dict[str, Any]:
        """Re-execute any pinned chart/table query_spec under the active role for live RBAC refresh."""
        tool = query_spec.get("tool", "")
        args = dict(query_spec.get("args") or {})
        visual_kind = query_spec.get("visual_kind", "table")

        if tool == "workforce_summary":
            chart_mode = args.pop("chart_mode", "drp_vs_quit")
            res = self.engine.query_workforce_summary(role, **args)
            if visual_kind == "chart":
                return self._build_summary_chart(res, chart_mode, {**query_spec, "args": {**args, "chart_mode": chart_mode}})
            return self._build_summary_table(res, query_spec)
        if tool == "monthly_trend":
            res = self.engine.query_monthly_trend(role, **args)
            return self._build_trend_chart(res, query_spec)
        if tool == "pay_analysis":
            res = self.engine.query_pay_analysis(role, **args)
            return self._build_pay_chart(res, query_spec) if visual_kind == "chart" else self._build_pay_table(res, query_spec)
        if tool == "skills_ai":
            res = self.engine.query_skills_ai(role, **args)
            return self._build_ai_chart(res, query_spec) if visual_kind == "chart" else self._build_ai_table(res, query_spec)
        if tool == "ai_tasks":
            res = self.engine.query_ai_tasks(role, **args)
            return self._build_ai_tasks_table(res, query_spec)
        if tool == "fevs_climate":
            res = self.engine.query_fevs_climate(role, **args)
            return self._build_fevs_chart(res, query_spec) if visual_kind == "chart" else self._build_fevs_table(res, query_spec)
        if tool == "fevs_history":
            res = self.engine.query_fevs_history(role, **args)
            return self._build_fevs_history_chart(res, query_spec)
        if tool == "driver_attribution":
            res = self.engine.run_driver_attribution(role, **args)
            return self._build_driver_chart(res, query_spec)
        if tool == "bureau_diagnostic":
            sub_code = args.pop("sub_agency_code")
            res = self.engine.run_bureau_diagnostic(role, sub_code, **args)
            return self._build_diagnostic_chart(res, query_spec)
        if tool == "threshold_analysis":
            res = self.engine.run_threshold_analysis(role, **args)
            return self._build_threshold_chart(res, query_spec)
        if tool == "bureau_scatter":
            res = self.engine.query_bureau_scatter(role, **args)
            return self._build_scatter_chart(res, query_spec)
        if tool == "monthly_cut_attrition":
            res = self.engine.query_monthly_cut_attrition(role, **args)
            return self._build_cut_attrition_chart(res, query_spec)
        if tool == "restructuring_impact":
            res = self.engine.query_restructuring_impact(role, **args)
            return self._build_restructuring_table(res, query_spec)
        if tool == "snapshot_cut":
            res = self.engine.query_snapshot_cut(role, **args)
            return self._build_cut_chart(res, query_spec)
        raise ValueError(f"Unsupported pinned query_spec tool: {tool}")

    # ------------------------------------------------------------------
    # MAIN CHAT ENTRYPOINT
    # ------------------------------------------------------------------

    def answer(
        self,
        *,
        message: str,
        role_id: str | None = None,
        session_id: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        role = get_role(role_id)
        sid = session_id or f"sess_{uuid.uuid4().hex[:10]}"
        raw_q = message.strip()
        q = _enrich_followup_query(raw_q, history)
        low = q.lower()
        ent = _extract_entities(q)

        req_depts = ent["departments"] or None
        req_subs = ent["sub_agencies"] or None
        req_funcs = ent["functions"] or None
        window = ent["window"]

        try:
            response = self._route_and_execute(raw_q, low, role, req_depts, req_subs, req_funcs, window, history)
        except AnalyticsAccessDenied as exc:
            response = {
                "answer_markdown": (
                    f"**Access blocked by security policy.** {exc}\n\n"
                    "This check ran deterministically in the query layer before any rows were read. "
                    "Switch roles in the top bar to compare Enterprise Analyst, HRBP (Census), and Manager (NOAA)."
                ),
                "access_denied": True,
                "visuals": [],
                "provenance": {
                    "engine_layer": "Deterministic RBAC Policy Gate",
                    "tools_called": ["scope_and_domain_check"],
                    "datasets": [],
                    "role_scope": role.scope_summary,
                    "pay_redacted": not role.can_see_pay,
                    "cells_suppressed": 0,
                    "fallback_note": None,
                    "caveats": [],
                    "sql_preview": f"DENIED for role={role.id} ({role.scope_summary})",
                    "llm_mode": "deterministic_gate",
                },
                "followups": self._role_safe_followups(role),
            }

        payload = {"session_id": sid, "role": role.as_dict(), **response}
        self.store.save_turn(session_id=sid, role_id=role.id, user_message=raw_q, assistant_payload=payload)
        return payload

    def _role_safe_followups(self, role: AnalyticsRole) -> list[str]:
        if role.id == "noaa_manager":
            return [
                "Show headcount and attrition by function inside NOAA",
                "Diagnose NOAA attrition versus the federal benchmark",
                "Which specific tasks in NOAA's functions are automated vs. augmented by AI?",
            ]
        if role.id == "census_hrbp":
            return [
                "Show pay progression across tenure bands inside U.S. Census Bureau",
                "Diagnose U.S. Census Bureau attrition versus model expectations",
                "Break down Census separations by reason since September 2025",
            ]
        return [
            "Plot 2024 leadership trust vs. voluntary attrition across 87 federal bureaus",
            "Diagnose why IRS is an outlier on attrition and DRP",
            "Which tasks in Data, Math & IT are most AI-exposed, and are they automated or augmented?",
        ]

    def _route_and_execute(
        self,
        q: str,
        low: str,
        role: AnalyticsRole,
        depts: list[str] | None,
        subs: list[str] | None,
        funcs: list[str] | None,
        window: str,
        history: list[dict[str, str]] | None,
    ) -> dict[str, Any]:
        # 0. Quick Factual Single-Entity Question (returns concise plain prose — NO forced chart/table!)
        is_quick_fact = (
            (low.startswith("how many ") or low.startswith("what is the headcount") or low.startswith("what's the headcount"))
            and not any(k in low for k in ("compare", "breakdown", "by ", "across", "chart", "table", "trend", "plot"))
            and (bool(subs) or bool(depts) or role.scope_level == "sub_agency_code")
        )
        if is_quick_fact:
            gb = "sub_agency" if (subs or role.scope_level == "sub_agency_code") else "department"
            res = self.engine.query_workforce_summary(
                role, group_by=gb, window=window, department_codes=depts, sub_agency_codes=subs, include_pay=True, limit=5
            )
            if res["rows"]:
                r = res["rows"][0]
                pay_bit = ""
                if res["pay_redacted"]:
                    pay_bit = " Pay is redacted under your current role."
                elif r.get("avg_annual_pay"):
                    pay_bit = f" Average reported pay is {_fmt_usd(r['avg_annual_pay'])}."
                draft = (
                    f"**{_short_name(r['name'])}** has **{_fmt_int(r['headcount'])} active employees** as of September 2026 "
                    f"(down from {_fmt_int(r['hc_start'])} in August 2025, a **{r['net_change_pct']:+.1f}%** net shift). "
                    f"Over {res['window_label']}, it recorded {_fmt_int(r['core_vol_quits'])} regular voluntary quits "
                    f"({r['core_vol_attrition_pct']:.1f}%), {_fmt_int(r['drp_exits'])} Deferred Resignations ({r['drp_takeup_pct']:.1f}%), "
                    f"and {_fmt_int(r['hires'])} new hires (backfill ratio {r.get('backfill_ratio') or 0:.2f}x).{pay_bit}"
                )
                final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
                return {
                    "answer_markdown": final_md,
                    "access_denied": False,
                    "visuals": [],
                    "provenance": {
                        "engine_layer": res["layer"],
                        "tools_called": ["query_workforce_summary"],
                        "datasets": res["datasets"],
                        "role_scope": role.scope_summary,
                        "pay_redacted": res["pay_redacted"],
                        "cells_suppressed": res["cells_suppressed"],
                        "fallback_note": None,
                        "caveats": res["caveats"],
                        "sql_preview": f"Quick factual lookup on cube_monthly_org ({gb})",
                        "llm_mode": llm_used,
                    },
                    "followups": [
                        f"Break down {_short_name(r['name'])} by major function",
                        f"Show the monthly attrition trend for {_short_name(r['name'])}",
                    ],
                }

        # 1. Semantic catalog / definitions
        if any(p in low for p in ("what metrics", "metric catalog", "how do you define", "definition of", "what data", "what datasets", "data sources")):
            sem = self.engine.lookup_semantic(q)
            cat = sem["catalog"]
            lines = [
                "This platform tracks **7 executive outcome categories** on 100% real public data (14 monthly OPM snapshots, 3 years of weighted OPM FEVS surveys from 2022 to 2024, O*NET 31.1 skills, and Anthropic's December 2026 Economic Index):"
            ]
            for c in cat["categories"]:
                lines.append(f"- **{c['name']}:** " + ", ".join(m["name"] for m in c["metrics"]))
            return {
                "answer_markdown": "\n".join(lines),
                "access_denied": False,
                "visuals": [],
                "provenance": {
                    "engine_layer": "Layer 3 Semantic Catalog",
                    "tools_called": ["lookup_semantic"],
                    "datasets": ["OPM Federal Workforce Data", "OPM FEVS 2022–2024", "O*NET 31.1", "Anthropic Economic Index (Dec 2026)"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": not role.can_see_pay,
                    "cells_suppressed": 0,
                    "fallback_note": None,
                    "caveats": list(cat["caveats"].values())[:3],
                    "sql_preview": "Semantic registry lookup",
                    "llm_mode": "local",
                },
                "followups": self._role_safe_followups(role),
            }

        # 2. Controlled SQL fallback
        if low.startswith("sql:") or ("controlled sql" in low):
            raw_sql = q.split(":", 1)[1].strip() if low.startswith("sql:") else (
                "SELECT major_function, seniority_tier, COUNT(*) AS headcount, "
                "ROUND(AVG(observed_ai_exposure)*100, 1) AS ai_exposure_pct "
                "FROM v_emp_latest GROUP BY 1, 2 ORDER BY headcount DESC"
            )
            res = self.engine.run_sql_fallback(role, raw_sql)
            tbl = {
                "id": _vis_id("tbl"),
                "kind": "table",
                "title": "Controlled Read-Only SQL Result",
                "subtitle": f"Scoped to {role.scope_summary} | n < 5 suppression applied",
                "columns": [{"key": c, "label": c.replace("_", " ").title(), "format": "text"} for c in res["columns"]],
                "rows": res["rows"],
            }
            return {
                "answer_markdown": (
                    f"Executed a controlled read-only query under **{role.label}** returning **{len(res['rows'])} rows**"
                    + (f" ({res['cells_suppressed']} small cells suppressed)." if res["cells_suppressed"] else ".")
                ),
                "access_denied": False,
                "visuals": [tbl],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["run_sql_fallback"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": res["pay_redacted"],
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": res["sql_executed"],
                    "llm_mode": "local",
                },
                "followups": self._role_safe_followups(role),
            }

        # 3. Bureau Outlier Diagnostic ("diagnose IRS", "why is Census an outlier")
        if any(k in low for k in ("diagnos", "outlier", "why did ", "why is ")) and (subs or role.scope_level == "sub_agency_code"):
            target_sub = subs[0] if subs else role.scope_value
            if target_sub:
                outcome = "drp_takeup_rate" if any(k in low for k in ("drp", "deferred")) else "core_voluntary_attrition_rate"
                res = self.engine.run_bureau_diagnostic(role, target_sub, outcome=outcome)
                qspec = {"tool": "bureau_diagnostic", "visual_kind": "chart", "args": {"sub_agency_code": target_sub, "outcome": outcome}}
                visuals = [self._build_diagnostic_chart(res, qspec)] if res.get("contributions") else []
                if res.get("ok"):
                    top_pos = res.get("top_factors_above_benchmark", [])[:2]
                    top_neg = res.get("top_factors_below_benchmark", [])[:2]
                    pos_txt = ", ".join(f"**{c['factor_label']}** ({c['contribution_pp']:+.2f} pp)" for c in top_pos) or "none"
                    neg_txt = ", ".join(f"**{c['factor_label']}** ({c['contribution_pp']:+.2f} pp)" for c in top_neg) or "none"
                    loo_bit = (
                        f" Left out of the fit entirely, the model expects **{res['loo_predicted_pct']:.2f}%** "
                        f"(out-of-sample residual **{res['loo_residual_pp']:+.2f} pp**)."
                        if res.get("loo_predicted_pct") is not None
                        else ""
                    )
                    draft = (
                        f"**{_short_name(res['sub_agency'])}** recorded **{res['actual_pct']:.2f}%** on {res['outcome_label']} "
                        f"versus a model-expected **{res['predicted_pct']:.2f}%** (residual **{res['residual_pp']:+.2f} pp**, "
                        f"{res['percentile_rank']:.0f}th percentile of {res['sample_units']} matched federal bureaus).{loo_bit}\n\n"
                        f"- **Factors pushing attrition above benchmark:** {pos_txt}\n"
                        f"- **Protective factors pulling attrition below benchmark:** {neg_txt}\n\n"
                        f"*Model honesty note:* {res.get('fit_quality_note', '')}"
                    )
                else:
                    draft = res.get("reason", f"No matched FEVS diagnostic profile exists for {target_sub}.")
                final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
                return {
                    "answer_markdown": final_md,
                    "access_denied": False,
                    "visuals": visuals,
                    "provenance": {
                        "engine_layer": res["layer"],
                        "tools_called": ["run_bureau_diagnostic"],
                        "datasets": res["datasets"],
                        "role_scope": role.scope_summary,
                        "pay_redacted": False,
                        "cells_suppressed": 0,
                        "fallback_note": None,
                        "caveats": res["caveats"],
                        "sql_preview": f"Residual decomposition for {target_sub} ({outcome})",
                        "llm_mode": llm_used,
                    },
                    "followups": [
                        f"Run the same outlier diagnostic for {_short_name(res.get('sub_agency', target_sub))} on Deferred Resignations",
                        "Plot 2024 leadership trust vs. voluntary attrition across all 87 bureaus",
                    ],
                }

        # 4. Non-Linear Threshold / Inflection Curve
        if any(k in low for k in ("threshold", "inflection", "tipping point", "quartile", "bucket", "spike")):
            pred = "span_of_control" if "span" in low else (
                "avg_ai_exposure" if "ai" in low else (
                    "eei_supervisors" if "supervisor" in low else (
                        "eei_leaders_lead" if "leader" in low else "workload_reasonable"
                    )
                )
            )
            outcome = "drp_takeup_rate" if any(k in low for k in ("drp", "deferred")) else "core_voluntary_attrition_rate"
            res = self.engine.run_threshold_analysis(role, predictor=pred, outcome=outcome)
            qspec = {"tool": "threshold_analysis", "visual_kind": "chart", "args": {"predictor": pred, "outcome": outcome}}
            chart = self._build_threshold_chart(res, qspec)
            bins = res.get("bins", [])
            if res.get("ok") and len(bins) >= 2:
                b0, b_last = bins[0], bins[-1]
                draft = (
                    f"{res.get('summary', '')} Across **{res.get('n_bureaus', 0)} matched bureaus** "
                    f"(shape: **{str(res.get('shape', '')).replace('_', ' ')}**), the lowest bin "
                    f"({b0['label']}, {b0['predictor_min']:.1f}–{b0['predictor_max']:.1f}) averaged **{b0['outcome_pct']:.2f}%** "
                    f"versus **{b_last['outcome_pct']:.2f}%** in the highest bin ({b_last['label']}, "
                    f"{b_last['predictor_min']:.1f}–{b_last['predictor_max']:.1f})."
                )
            else:
                draft = "Not enough bureaus in scope to compute quartile thresholds."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [chart],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["run_threshold_analysis"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": 0,
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": f"Quartile threshold curve: {pred} -> {outcome}",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Run the full multivariate driver attribution model with 95% confidence intervals",
                    "Plot the bureau-by-bureau scatter plot for this relationship",
                ],
            }

        # 5. Scatter Plot across 86 matched federal bureaus
        if any(k in low for k in ("scatter", "plot ", "versus ", "vs.") ) and any(
            k in low for k in ("trust", "leader", "supervisor", "engagement", "workload", "ai exposure", "span", "intent to leave")
        ) and any(k in low for k in ("attrition", "quit", "drp", "deferred", "shrink", "headcount change")):
            x_m = "workload_reasonable" if "workload" in low else (
                "eei_supervisors" if "supervisor" in low else (
                    "ai_exposure_pct" if "ai" in low else (
                        "span_of_control" if "span" in low else (
                            "intent_to_leave_pct" if "intent" in low else (
                                "eei_overall" if "engagement" in low else "eei_leaders_lead"
                            )
                        )
                    )
                )
            )
            y_m = "drp_takeup_pct" if any(k in low for k in ("drp", "deferred")) else (
                "net_change_pct" if "headcount change" in low or "shrink" in low else "core_vol_attrition_pct"
            )
            res = self.engine.query_bureau_scatter(role, x_metric=x_m, y_metric=y_m, department_codes=depts)
            qspec = {"tool": "bureau_scatter", "visual_kind": "chart", "args": {"x_metric": x_m, "y_metric": y_m, "department_codes": depts}}
            chart = self._build_scatter_chart(res, qspec)
            tl = res.get("trendline") or {}
            r_str = f" (r = {tl['r']:+.2f})" if tl.get("r") is not None else ""
            draft = (
                f"Across **{len(res['rows'])} matched federal bureaus**, here is the bureau-by-bureau relationship between "
                f"**{res['x_label']}** and **{res['y_label']}**{r_str}. Bubble size reflects active headcount, and the dashed line shows the linear trend."
            )
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [chart],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_bureau_scatter"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": 0,
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": f"86-bureau scatter: {x_m} vs {y_m}",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Run the full multivariate driver attribution model with 95% confidence intervals",
                    "Diagnose why IRS is an outlier on attrition",
                ],
            }

        # 6. Hierarchical Driver Attribution (with Bootstrap 95% CIs + 5-fold CV R²)
        if any(k in low for k in ("driver", "predict", "why are people leaving", "what drives", "explain attrition", "explain drp", "link climate", "correlat")):
            outcome = "drp_takeup_rate" if any(k in low for k in ("drp", "deferred resignation")) else (
                "net_headcount_change_pct" if "headcount change" in low or "shrink" in low else (
                    "total_separation_rate" if "total separation" in low else "core_voluntary_attrition_rate"
                )
            )
            quarter = "full_window"
            for qk in ("2025Q4", "2026Q1", "2026Q2", "2026Q3"):
                if qk.lower() in low or qk[-2:].lower() in low.split():
                    quarter = qk
                    break
            d_code = depts[0] if depts else None
            s_code = subs[0] if subs else None
            m_fn = funcs[0] if funcs else None
            res = self.engine.run_driver_attribution(
                role, outcome=outcome, quarter=quarter, department_code=d_code, sub_agency_code=s_code, major_function=m_fn
            )
            qspec = {"tool": "driver_attribution", "visual_kind": "chart", "args": {"outcome": outcome, "quarter": quarter, "department_code": d_code, "sub_agency_code": s_code, "major_function": m_fn}}
            chart = self._build_driver_chart(res, qspec)
            top = res["drivers"][:4]
            bullets = []
            for d in top:
                verb = "increases" if d["standardized_beta"] > 0 else "reduces"
                sign = "+" if d["outcome_pp_per_sd"] > 0 else ""
                ci_txt = ""
                if d.get("ci_low") is not None and d.get("ci_high") is not None:
                    sig_tag = ", excludes 0" if d.get("ci_excludes_zero") else ", crosses 0"
                    ci_txt = f", 95% CI [{d['ci_low']:+.2f}, {d['ci_high']:+.2f}]{sig_tag}"
                bullets.append(
                    f"- **{d['factor_label']}** ({d['category']}): {verb} {res['outcome_label'].lower()} "
                    f"by **{sign}{d['outcome_pp_per_sd']:.2f} pp per SD** (r = {d['correlation_r']:+.2f}{ci_txt})."
                )
            fit_note = f"\n\n*Out-of-sample validation ({res.get('fit_quality', 'Checked')}):* {res['fit_quality_note']}" if res.get("fit_quality_note") else ""
            fb_line = f"\n\n*Hierarchical model note:* {res['fallback_reason']}" if res["fallback_used"] else ""
            pb_lines = []
            if res.get("top_playbooks"):
                pb_lines.append("\n\n**Highest-leverage actions:**")
                for pb in res["top_playbooks"][:2]:
                    pb_lines.append(f"- *{pb['factor']}:* {pb['actions'][0]}")
            draft = (
                f"Across **{res['sample_units']} matched units** covering **{res['total_employees_modeled']:,} employees**, "
                f"2022–2024 survey climate and workforce structure explain **{res['r_squared']*100:.1f}%** of in-sample variance "
                f"(5-fold CV R² = **{res.get('cv_r_squared', 0):.2f}**, {res.get('fit_quality', '')}) "
                f"in {res['outcome_label']} ({res['window_label']}, weighted average {res['outcome_mean_pct']:.1f}%):\n\n"
                + "\n".join(bullets)
                + fit_note
                + fb_line
                + "\n".join(pb_lines)
            )
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [chart],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["run_driver_attribution"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": 0,
                    "fallback_note": res["fallback_reason"],
                    "caveats": res["caveats"],
                    "sql_preview": f"Weighted Ridge + 200x Bootstrap CIs (n={res['sample_units']}, R²={res['r_squared']}, CV-R²={res.get('cv_r_squared')})",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Plot 2024 workload sustainability vs. voluntary attrition across 87 bureaus",
                    "Show the non-linear quartile threshold curve for workload sustainability",
                    "Run the same driver model for Deferred Resignation (DRP) take-up",
                ],
            }

        # 7. Task-Level AI Penetration + Automation vs. Augmentation
        if any(k in low for k in ("task", "automat", "augment")) and any(k in low for k in ("ai", "claude", "o*net", "onet", "job", "function", "work")):
            res = self.engine.query_ai_tasks(role, major_functions=funcs, department_codes=depts, sub_agency_codes=subs, limit=18)
            qspec_t = {"tool": "ai_tasks", "visual_kind": "table", "args": {"major_functions": funcs, "department_codes": depts, "sub_agency_codes": subs, "limit": 18}}
            tbl = self._build_ai_tasks_table(res, qspec_t)
            rows = res["rows"]
            if rows:
                top_r = rows[0]
                aa_rows = [r for r in rows if r.get("automation_pct") is not None]
                aa_summary = ""
                if aa_rows:
                    avg_auto = sum(r["automation_pct"] for r in aa_rows) / len(aa_rows)
                    avg_aug = sum(r["augmentation_pct"] for r in aa_rows) / len(aa_rows)
                    aa_summary = f" Across these top tasks with interaction data, real-world Claude usage splits **{avg_aug:.0f}% augmentation** (collaborative iteration/validation/learning) vs. **{avg_auto:.0f}% automation** (directive delegation)."
                draft = (
                    f"The highest-penetration federal work task in this scope is inside **{_short_name(top_r['series_name'])}** "
                    f"({top_r['major_function']}, {_fmt_int(top_r['headcount'])} employees) at **{top_r['task_penetration_pct']:.1f}% observed task penetration**: "
                    f"*{top_r['task_statement']}*.{aa_summary}"
                )
            else:
                draft = "No task-level AI penetration records matched your filter."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [tbl],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_ai_tasks"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": "Task-level join: OPM series -> O*NET 31.1 tasks -> Anthropic Economic Index (Dec 2026)",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Compare observed AI task exposure and median pay across all 12 major functions",
                    "Compare attrition rates across High vs. Moderate vs. Low AI exposure tiers",
                ],
            }

        # 8. Skills, O*NET & Observed AI Task Exposure
        if any(k in low for k in ("ai ", "ai-", "artificial intelligence", "o*net", "onet", "skills", "job zone", "complexity", "software skill", "ai exposure")):
            want_sub = any(k in low for k in ("series", "sub-function", "subfunction", "occupation", "roles", "software skill"))
            gb = "sub_function" if want_sub else ("department" if "department" in low else ("ai_exposure_tier" if "tier" in low or "gap" in low else "major_function"))
            res = self.engine.query_skills_ai(role, group_by=gb, department_codes=depts, sub_agency_codes=subs, major_functions=funcs, limit=15)
            qspec_c = {"tool": "skills_ai", "visual_kind": "chart", "args": {"group_by": gb, "department_codes": depts, "sub_agency_codes": subs, "major_functions": funcs, "limit": 12}}
            qspec_t = {"tool": "skills_ai", "visual_kind": "table", "args": {"group_by": gb, "department_codes": depts, "sub_agency_codes": subs, "major_functions": funcs, "limit": 15}}
            visuals = [self._build_ai_chart(res, qspec_c)]
            if want_sub or "table" in low or "pay" in low or "compare" in low:
                visuals.append(self._build_ai_table(res, qspec_t))
            top = [r for r in res["rows"] if r.get("ai_exposure_pct") is not None]
            if top:
                hi, lo = top[0], top[-1]
                pay_note = " Compensation columns are redacted under your Manager role." if res["pay_redacted"] else (
                    f" Average reported pay in {_short_name(hi['name'])} is {_fmt_usd(hi['avg_annual_pay'])}." if hi.get("avg_annual_pay") else ""
                )
                draft = (
                    f"**{_short_name(hi['name'])}** leads with **{hi['ai_exposure_pct']:.1f}% observed AI task exposure** "
                    f"(O*NET complexity {hi.get('role_complexity_jz', '—')}/5, {_fmt_int(hi['headcount'])} employees), "
                    f"compared to **{_short_name(lo['name'])}** at **{lo['ai_exposure_pct']:.1f}%**.{pay_note} "
                    f"Core voluntary attrition in {_short_name(hi['name'])} ran **{hi.get('core_vol_attrition_pct', 0):.1f}%** "
                    f"alongside **{hi.get('drp_takeup_pct', 0):.1f}%** Deferred Resignation take-up."
                )
            else:
                draft = "No mapped occupations matched your filter."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": visuals,
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_skills_ai"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": res["pay_redacted"],
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": f"Layer 1 cube_subfunction_skills grouped by {gb}",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Which specific tasks in Data, Math & IT are automated vs. augmented by AI?",
                    "Compare attrition across High vs. Low AI exposure tiers",
                ],
            }

        # 9. 3-Year FEVS Climate Trend (2022 -> 2023 -> 2024)
        if any(k in low for k in ("2022", "2023", "momentum", "3-year", "three-year", "over the years", "fevs trend", "engagement trend", "climate trend")):
            res = self.engine.query_fevs_history(role, department_codes=depts)
            qspec_c = {"tool": "fevs_history", "visual_kind": "chart", "args": {"department_codes": depts}}
            chart = self._build_fevs_history_chart(res, qspec_c)
            rows22 = {r["code"]: r for r in res["rows"] if r["survey_year"] == 2022}
            rows24 = {r["code"]: r for r in res["rows"] if r["survey_year"] == 2024}
            deltas = []
            for code, r24 in rows24.items():
                if code in rows22:
                    d = round(r24["eei_overall"] - rows22[code]["eei_overall"], 1)
                    deltas.append((d, _short_name(r24["name"]), rows22[code]["eei_overall"], r24["eei_overall"]))
            deltas.sort(reverse=True)
            if deltas:
                best, worst = deltas[0], deltas[-1]
                draft = (
                    f"Across 1.30 million weighted survey responses from 2022 to 2024, **{_short_name(best[1])}** posted the strongest "
                    f"engagement gain (**{best[0]:+.1f} pp**, from {best[2]:.1f}% to {best[3]:.1f}%), while **{_short_name(worst[1])}** "
                    f"moved **{worst[0]:+.1f} pp** ({worst[2]:.1f}% to {worst[3]:.1f}%)."
                )
            else:
                draft = "Here is the 2022–2024 federal employee survey trajectory."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [chart],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_fevs_history"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": 0,
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": "3-year POSTWT-weighted FEVS history (2022, 2023, 2024)",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Did 2022–2024 climate momentum predict 2025–2026 voluntary attrition?",
                    "Show 2024 engagement and leadership trust by bureau",
                ],
            }

        # 10. Compensation & Pay Benchmarks (triggers live AccessDenied for noaa_manager!)
        if any(k in low for k in ("pay", "salary", "salaries", "compensation", "comp ", "compression", "locality", "wage", "progression", "pay band")):
            cut_by = "department"
            if "tenure" in low or "progression" in low:
                cut_by = "tenure_band"
            elif "locality" in low or "metro" in low or "geographic" in low:
                cut_by = "locality_pay_area"
            elif "state" in low:
                cut_by = "duty_state"
            elif "senior" in low or "grade" in low:
                cut_by = "seniority_tier"
            elif "function" in low:
                cut_by = "major_function"
            elif subs or depts or "bureau" in low or "sub-agency" in low or "commerce" in low:
                cut_by = "sub_agency"

            res = self.engine.query_pay_analysis(role, cut_by=cut_by, department_codes=depts, sub_agency_codes=subs, limit=15)
            qspec_c = {"tool": "pay_analysis", "visual_kind": "chart", "args": {"cut_by": cut_by, "department_codes": depts, "sub_agency_codes": subs, "limit": 12}}
            qspec_t = {"tool": "pay_analysis", "visual_kind": "table", "args": {"cut_by": cut_by, "department_codes": depts, "sub_agency_codes": subs, "limit": 15}}
            visuals = [self._build_pay_chart(res, qspec_c)]
            if "table" in low or "compression" in low or "percentile" in low or "compare" in low:
                visuals.append(self._build_pay_table(res, qspec_t))
            valid = [r for r in res["rows"] if r.get("pay_median")]
            if valid:
                top_r, bot_r = valid[0], valid[-1]
                redacted = [r["name"] for r in res["rows"] if (r.get("pay_coverage_pct") or 0) < 5]
                cav = f" OPM redacts public salary records for {_short_name(redacted[0])} (0% reported)." if redacted else ""
                draft = (
                    f"Median annualized pay spans from **{_fmt_usd(top_r['pay_median'])}** in **{_short_name(top_r['name'])}** "
                    f"(90th percentile {_fmt_usd(top_r.get('pay_p90'))}, P90/P25 ratio {top_r.get('p90_p25_ratio', '—')}x) "
                    f"to **{_fmt_usd(bot_r['pay_median'])}** in **{_short_name(bot_r['name'])}**.{cav}"
                )
            else:
                draft = "OPM redacts public salary records for all employees in this selected scope."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": visuals,
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_pay_analysis"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": f"Pay distribution & compression quantiles cut by {cut_by}",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Show median pay progression across tenure bands",
                    "Compare pay across major metro locality pay areas",
                ],
            }

        # 11. 2024 FEVS Climate Scorecard
        if any(k in low for k in ("fevs", "engagement", "survey", "climate", "culture", "leadership trust", "leaders lead", "supervisor", "workload", "burnout", "satisfaction", "intent to leave", "morale", "innovation", "learning")):
            cut_dim = "supervisory_tier" if ("supervisor" in low and ("vs" in low or "by" in low or "compared" in low)) else (
                "tenure_band" if "tenure" in low else ("age_group" if "age" in low else None)
            )
            level = "cut" if cut_dim else ("sub_agency" if (subs or depts or "bureau" in low or role.scope_level == "sub_agency_code") else "department")
            res = self.engine.query_fevs_climate(role, level=level, cut_dimension=cut_dim, department_codes=depts, sub_agency_codes=subs, limit=15)
            qspec_c = {"tool": "fevs_climate", "visual_kind": "chart", "args": {"level": level, "cut_dimension": cut_dim, "department_codes": depts, "sub_agency_codes": subs, "limit": 12}}
            qspec_t = {"tool": "fevs_climate", "visual_kind": "table", "args": {"level": level, "cut_dimension": cut_dim, "department_codes": depts, "sub_agency_codes": subs, "limit": 15}}
            visuals = [self._build_fevs_chart(res, qspec_c), self._build_fevs_table(res, qspec_t)]
            rows = res["rows"]
            if rows:
                hi, lo = rows[0], rows[-1]
                draft = (
                    f"In the weighted 2024 federal employee survey, **{_short_name(hi['name'])}** leads on Employee Engagement "
                    f"at **{hi['eei_overall']:.1f}% positive** (Leaders Lead {hi['eei_leaders_lead']:.1f}%, Supervisors {hi['eei_supervisors']:.1f}%, "
                    f"Intent to Leave {hi['intent_to_leave_pct']:.1f}%). At the lower end, **{_short_name(lo['name'])}** scored "
                    f"**{lo['eei_overall']:.1f}%** on Engagement with **{lo['intent_to_leave_pct']:.1f}%** planning to leave within a year."
                )
            else:
                draft = "No 2024 FEVS records matched your filter."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": visuals,
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_fevs_climate"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": f"Weighted 2024 OPM FEVS ({level})",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Show the 2022–2024 engagement trend across departments",
                    "How strongly did 2024 leadership trust and workload predict 2025–2026 quits?",
                ],
            }

        # 12. Restructuring Impact & Talent Drain
        if any(k in low for k in ("restructur", "talent drain", "hardest hit", "shrink", "contraction", "hollow")):
            res = self.engine.query_restructuring_impact(role, department_codes=depts, sub_agency_codes=subs, limit=15)
            qspec_t = {"tool": "restructuring_impact", "visual_kind": "table", "args": {"department_codes": depts, "sub_agency_codes": subs, "limit": 15}}
            tbl = self._build_restructuring_table(res, qspec_t)
            rows = res["rows"]
            if rows:
                top3 = ", ".join(
                    f"**{_short_name(r['name'])}** ({r['net_change_pct']:+.1f}% net headcount, {r['drp_takeup_pct']:.1f}% DRP)"
                    for r in rows[:3]
                )
                draft = (
                    f"The sharpest 14-month restructuring impacts hit {top3}. "
                    f"The table pairs net contraction, DRP rate, RIF rate, and backfill ratio with **STEM and senior-band talent drain ratios** "
                    f"(above 1.0x indicates disproportionate loss of STEM or GS-14/15+ staff)."
                )
            else:
                draft = "No bureaus met the 250-employee threshold inside this scope."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [tbl],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_restructuring_impact"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": "Composite Restructuring Impact & Talent Drain (Aug 2025 – Sep 2026)",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Show the monthly headcount and DRP trend over the past 14 months",
                    "Diagnose why IRS is an outlier on attrition and DRP",
                ],
            }

        # 13. Monthly Trend over time
        if any(k in low for k in ("trend", "over time", "monthly", "month by month", "timeline", "trajectory")) and not any(
            k in low for k in ("which departments", "by department", "compare departments", "across departments")
        ):
            res = self.engine.query_monthly_trend(role, department_codes=depts, sub_agency_codes=subs, major_functions=funcs)
            qspec_c = {"tool": "monthly_trend", "visual_kind": "chart", "args": {"department_codes": depts, "sub_agency_codes": subs, "major_functions": funcs}}
            chart = self._build_trend_chart(res, qspec_c)
            rows = res["rows"]
            if len(rows) >= 2:
                first, last = rows[0], rows[-1]
                peak_drp = max(rows[1:], key=lambda r: r.get("drp_exits") or 0)
                chg = round(100.0 * (last["headcount"] - first["headcount"]) / max(first["headcount"], 1), 1)
                draft = (
                    f"Active headcount moved from **{_fmt_int(first['headcount'])}** in {first['month_label']} "
                    f"to **{_fmt_int(last['headcount'])}** in {last['month_label']} (**{chg:+.1f}%**). "
                    f"Deferred Resignations peaked in **{peak_drp['month_label']}** with **{_fmt_int(peak_drp['drp_exits'])} exits** "
                    f"({peak_drp['drp_rate_pct']:.1f}% of active workforce that month), while regular voluntary quits held steadier month to month."
                )
            else:
                draft = "Insufficient monthly points inside your active scope."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [chart],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_monthly_trend"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": False,
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": "14-month time series from cube_monthly_org",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Break down separations by reason (quits, DRP, retirements, RIF) across departments",
                    "Which bureaus had the sharpest restructuring impact?",
                ],
            }

        # 14. Multi-Cut Attrition across arbitrary time windows (seniority / tenure / STEM / AI tier)
        monthly_cut_map = {
            "tenure": "tenure_band", "seniority": "seniority_tier", "grade": "seniority_tier",
            "stem": "stem_occupation_type", "ai tier": "ai_exposure_tier", "exposure tier": "ai_exposure_tier",
        }
        matched_mc = next((ct for kw, ct in monthly_cut_map.items() if kw in low), None)
        if matched_mc and any(k in low for k in ("attrition", "quit", "drp", "deferred", "hiring", "backfill", "separation", "retention")):
            res = self.engine.query_monthly_cut_attrition(role, cut_type=matched_mc, window=window, department_codes=depts, sub_agency_codes=subs)
            qspec_c = {"tool": "monthly_cut_attrition", "visual_kind": "chart", "args": {"cut_type": matched_mc, "window": window, "department_codes": depts, "sub_agency_codes": subs}}
            chart = self._build_cut_attrition_chart(res, qspec_c)
            rows = res["rows"]
            if rows:
                hi_q = max(rows, key=lambda r: r.get("core_vol_attrition_pct") or 0)
                hi_d = max(rows, key=lambda r: r.get("drp_takeup_pct") or 0)
                draft = (
                    f"Sliced by **{matched_mc.replace('_', ' ')}** over **{res['window_label']}**, "
                    f"**{hi_q['name']}** saw the highest core voluntary attrition at **{hi_q['core_vol_attrition_pct']:.1f}%**, "
                    f"while **{hi_d['name']}** saw the highest Deferred Resignation take-up at **{hi_d['drp_takeup_pct']:.1f}%**."
                )
            else:
                draft = "No rows matched that cut inside your scope."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [chart],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_monthly_cut_attrition"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": res["pay_redacted"],
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": f"Layer 1 cube_monthly_cuts ({matched_mc}, {res['window_label']})",
                    "llm_mode": llm_used,
                },
                "followups": self._role_safe_followups(role),
            }

        # 15. Non-sensitive snapshot cuts (age, education, union, permanent/term, work schedule, PATCO)
        cut_keywords = {
            "age": "age_bracket", "education": "education_level_bracket", "degree": "education_level_bracket",
            "tenure": "tenure_band", "stem": "stem_occupation_type", "seniority": "seniority_tier",
            "grade": "seniority_tier", "union": "bargaining_unit_status", "bargaining": "bargaining_unit_status",
            "permanent": "appointment_stability", "term": "appointment_stability", "contingent": "appointment_stability",
            "seasonal": "work_schedule_group", "part-time": "work_schedule_group", "schedule": "work_schedule_group",
            "patco": "occupational_category",
        }
        matched_dim = next((dim for kw, dim in cut_keywords.items() if kw in low), None)
        if matched_dim and not any(k in low for k in ("attrition", "drp", "quit", "span", "hiring", "backfill", "separation")):
            res = self.engine.query_snapshot_cut(role, dimension=matched_dim, department_codes=depts, sub_agency_codes=subs)
            qspec_c = {"tool": "snapshot_cut", "visual_kind": "chart", "args": {"dimension": matched_dim, "department_codes": depts, "sub_agency_codes": subs}}
            chart = self._build_cut_chart(res, qspec_c)
            rows = res["rows"]
            top2 = ", ".join(f"**{r['name']}** ({_fmt_int(r['headcount'])}, {r.get('share_pct', 0):.1f}%)" for r in rows[:2])
            draft = f"Active September 2026 workforce breakdown by **{matched_dim.replace('_', ' ')}**. Largest segments: {top2}."
            final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
            return {
                "answer_markdown": final_md,
                "access_denied": False,
                "visuals": [chart],
                "provenance": {
                    "engine_layer": res["layer"],
                    "tools_called": ["query_snapshot_cut"],
                    "datasets": res["datasets"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": res["pay_redacted"],
                    "cells_suppressed": res["cells_suppressed"],
                    "fallback_note": None,
                    "caveats": res["caveats"],
                    "sql_preview": f"Layer 1 cube_snapshot_cuts sliced by {matched_dim}",
                    "llm_mode": llm_used,
                },
                "followups": self._role_safe_followups(role),
            }

        # 16. Core Workforce Summary (Stacked separation breakdown, DRP vs Quits, Hiring, Span of Control)
        gb = "department"
        if role.scope_level == "sub_agency_code":
            gb = "major_function"
        elif "function" in low or funcs:
            gb = "major_function"
        elif subs or depts or "bureau" in low or "sub-agency" in low:
            gb = "sub_agency"

        chart_mode = "drp_vs_quit"
        sort_by = "drp_takeup_pct"
        if any(k in low for k in ("by reason", "stacked", "breakdown of separation", "separation mix", "all separation")):
            chart_mode = "stacked_seps"
            sort_by = "total_sep_rate_pct"
        elif any(k in low for k in ("span of control", "span", "manager", "leadership layer", "supervisor ratio")):
            chart_mode = "span_of_control"
            sort_by = "span_of_control"
        elif any(k in low for k in ("hiring", "hire", "backfill", "replacement", "pathway", "intern", "growth")):
            chart_mode = "hiring_vs_seps"
            sort_by = "hiring_rate_pct"
        elif any(k in low for k in ("retirement", "retire")):
            chart_mode = "retirement_risk"
            sort_by = "retirement_risk_pct"
        elif any(k in low for k in ("headcount", "size", "overview", "summary")):
            chart_mode = "headcount_change"
            sort_by = "headcount"
        elif "quit" in low and "drp" not in low and "deferred" not in low:
            sort_by = "core_vol_attrition_pct"

        res = self.engine.query_workforce_summary(
            role, group_by=gb, window=window, department_codes=depts, sub_agency_codes=subs,
            major_functions=funcs, include_pay=True, sort_by=sort_by, limit=15,
        )
        qspec_c = {
            "tool": "workforce_summary",
            "visual_kind": "chart",
            "args": {"group_by": gb, "window": window, "department_codes": depts, "sub_agency_codes": subs, "major_functions": funcs, "sort_by": sort_by, "limit": 12, "chart_mode": chart_mode},
        }
        qspec_t = {
            "tool": "workforce_summary",
            "visual_kind": "table",
            "args": {"group_by": gb, "window": window, "department_codes": depts, "sub_agency_codes": subs, "major_functions": funcs, "sort_by": sort_by, "limit": 15},
        }
        visuals = [self._build_summary_chart(res, chart_mode, qspec_c), self._build_summary_table(res, qspec_t)]
        rows = res["rows"]
        if rows:
            tot_hc = sum(r["headcount"] for r in rows if r.get("headcount"))
            tot_drp = sum(r["drp_exits"] for r in rows if r.get("drp_exits"))
            tot_quits = sum(r["core_vol_quits"] for r in rows if r.get("core_vol_quits"))
            lead = rows[0]
            if chart_mode == "span_of_control":
                draft = (
                    f"Across this scope ({_fmt_int(tot_hc)} active employees), **{_short_name(lead['name'])}** has the widest manager span of control "
                    f"at **{lead['span_of_control']:.1f} individual contributors per manager** ({lead['span_shift']:+.2f} shift since August 2025), "
                    f"with managers making up **{lead['manager_share_pct']:.1f}%** of headcount."
                )
            elif chart_mode == "hiring_vs_seps":
                draft = (
                    f"Over {res['window_label']}, **{_short_name(lead['name'])}** led hiring velocity at **{lead['hiring_rate_pct']:.1f}%** "
                    f"({_fmt_int(lead['hires'])} hires, backfill ratio **{lead.get('backfill_ratio') or 0:.2f}x** separations, "
                    f"{lead.get('early_career_share_pct') or 0:.1f}% early-career Pathways hires)."
                )
            elif chart_mode == "stacked_seps":
                draft = (
                    f"Breaking down total separations by exit channel over **{res['window_label']}**, **{_short_name(lead['name'])}** "
                    f"had the highest overall separation rate at **{lead['total_sep_rate_pct']:.1f}%** "
                    f"(DRP {lead['drp_takeup_pct']:.1f}%, core voluntary quits {lead['core_vol_attrition_pct']:.1f}%, "
                    f"core retirements {lead['core_retirement_pct']:.1f}%, involuntary/RIF {lead['involuntary_rif_pct']:.1f}%)."
                )
            else:
                comp = (
                    f"Deferred Resignations (**{_fmt_int(tot_drp)} exits**) outpaced regular voluntary quits (**{_fmt_int(tot_quits)} exits**)"
                    if tot_drp >= tot_quits
                    else f"regular voluntary quits (**{_fmt_int(tot_quits)} exits**) outpaced Deferred Resignations (**{_fmt_int(tot_drp)} exits**)"
                )
                draft = (
                    f"Over **{res['window_label']}**, {comp} across this {_fmt_int(tot_hc)}-employee workforce. "
                    f"**{_short_name(lead['name'])}** led at **{lead['drp_takeup_pct']:.1f}% DRP take-up** vs. **{lead['core_vol_attrition_pct']:.1f}% core voluntary quits** "
                    f"(net headcount change **{lead['net_change_pct']:+.1f}%**)."
                )
            if res["pay_redacted"]:
                draft += " Compensation values are redacted under your current Manager role."
        else:
            draft = "No workforce rows matched your current filters and role scope."

        final_md, llm_used = self._polish_with_gemini(q, role, res, draft, history)
        return {
            "answer_markdown": final_md,
            "access_denied": False,
            "visuals": visuals,
            "provenance": {
                "engine_layer": res["layer"],
                "tools_called": ["query_workforce_summary"],
                "datasets": res["datasets"],
                "role_scope": role.scope_summary,
                "pay_redacted": res["pay_redacted"],
                "cells_suppressed": res["cells_suppressed"],
                "fallback_note": None,
                "caveats": res["caveats"],
                "sql_preview": f"Layer 1 cube_monthly_org grouped by {gb} ({res['window_label']})",
                "llm_mode": llm_used,
            },
            "followups": self._role_safe_followups(role),
        }

    # ------------------------------------------------------------------
    # VISUAL SPEC BUILDERS (Charts & Sortable Tables — Pinnable ONLY)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_summary_chart(res: dict[str, Any], chart_mode: str, qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:12] if r.get("headcount") is not None]
        if chart_mode == "stacked_seps":
            return {
                "id": _vis_id("cht"),
                "kind": "chart",
                "chart_type": "stacked_bar",
                "title": "Separation Rate Breakdown by Exit Channel",
                "subtitle": f"Percent of average headcount | {res['window_label']}",
                "x_label": "Separation Rate (%)",
                "y_label": "",
                "unit": "pct",
                "series": [
                    {"name": "Deferred Resignations (DRP)", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("drp_takeup_pct") or 0, "n": r.get("drp_exits")} for r in rows]},
                    {"name": "Core Voluntary Quits", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("core_vol_attrition_pct") or 0, "n": r.get("core_vol_quits")} for r in rows]},
                    {"name": "Core Retirements", "color": "slate", "points": [{"x": _short_name(r["name"]), "y": r.get("core_retirement_pct") or 0, "n": r.get("core_retirements")} for r in rows]},
                    {"name": "Involuntary / RIF", "color": "ink", "points": [{"x": _short_name(r["name"]), "y": r.get("involuntary_rif_pct") or 0, "n": r.get("involuntary_rif")} for r in rows]},
                ],
                "query_spec": qspec,
            }
        if chart_mode == "span_of_control":
            return {
                "id": _vis_id("cht"), "kind": "chart", "chart_type": "horizontal_bar",
                "title": "Manager Span of Control",
                "subtitle": f"Individual contributors per manager | {res['window_label']}",
                "x_label": "ICs per Manager", "y_label": "", "unit": "ratio",
                "series": [{"name": "Span of Control", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("span_of_control") or 0, "n": r.get("headcount")} for r in rows]}],
                "query_spec": qspec,
            }
        if chart_mode == "hiring_vs_seps":
            return {
                "id": _vis_id("cht"), "kind": "chart", "chart_type": "grouped_bar",
                "title": "Hiring Rate vs. Total Separation Rate", "subtitle": res["window_label"],
                "x_label": "", "y_label": "Rate (%)", "unit": "pct",
                "series": [
                    {"name": "Hiring Rate", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("hiring_rate_pct") or 0, "n": r.get("hires")} for r in rows]},
                    {"name": "Total Separation Rate", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("total_sep_rate_pct") or 0, "n": r.get("separations")} for r in rows]},
                ],
                "query_spec": qspec,
            }
        if chart_mode == "retirement_risk":
            return {
                "id": _vis_id("cht"), "kind": "chart", "chart_type": "horizontal_bar",
                "title": "Retirement-Cliff Exposure (Age 55+ or 20+ Yrs Tenure)",
                "subtitle": "Active September 2026 workforce",
                "x_label": "Share of Workforce (%)", "y_label": "", "unit": "pct",
                "series": [{"name": "Retirement-Eligible Proxy", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("retirement_risk_pct") or 0, "n": r.get("headcount")} for r in rows]}],
                "query_spec": qspec,
            }
        if chart_mode == "headcount_change":
            return {
                "id": _vis_id("cht"), "kind": "chart", "chart_type": "diverging",
                "title": "Net Headcount Change (%)", "subtitle": res["window_label"],
                "x_label": "Net Change (%)", "y_label": "", "unit": "pct",
                "series": [{"name": "Net Headcount Change", "color": "slate", "points": [{"x": _short_name(r["name"]), "y": r.get("net_change_pct") or 0, "n": r.get("headcount")} for r in rows]}],
                "query_spec": qspec,
            }
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "grouped_bar",
            "title": "Deferred Resignations (DRP) vs. Core Voluntary Quits",
            "subtitle": f"Percent of average headcount | {res['window_label']}",
            "x_label": "", "y_label": "Rate (%)", "unit": "pct",
            "series": [
                {"name": "Deferred Resignations (DRP)", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("drp_takeup_pct") or 0, "n": r.get("drp_exits")} for r in rows]},
                {"name": "Core Voluntary Quits", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("core_vol_attrition_pct") or 0, "n": r.get("core_vol_quits")} for r in rows]},
            ],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_summary_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": _vis_id("tbl"), "kind": "table",
            "title": f"Workforce Summary ({res['window_label']})",
            "subtitle": "Real OPM workforce metrics, span of control, AI exposure, and pay",
            "columns": [
                {"key": "name", "label": "Group", "format": "text"},
                {"key": "headcount", "label": "Active HC", "format": "int"},
                {"key": "net_change_pct", "label": "Net Chg %", "format": "pct"},
                {"key": "core_vol_attrition_pct", "label": "Core Quits %", "format": "pct"},
                {"key": "drp_takeup_pct", "label": "DRP %", "format": "pct"},
                {"key": "hiring_rate_pct", "label": "Hiring %", "format": "pct"},
                {"key": "backfill_ratio", "label": "Backfill", "format": "ratio"},
                {"key": "span_of_control", "label": "Span", "format": "ratio"},
                {"key": "ai_exposure_pct", "label": "AI Exp %", "format": "pct"},
                {"key": "avg_annual_pay", "label": "Avg Pay", "format": "usd"},
            ],
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_trend_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"] if r.get("headcount") is not None]
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "line",
            "title": "Monthly Deferred Resignations vs. Core Voluntary Quits",
            "subtitle": "Sep 2025 – Sep 2026 (% of monthly active workforce)",
            "x_label": "Month", "y_label": "Monthly Exit Rate (%)", "unit": "pct",
            "series": [
                {"name": "Deferred Resignations (DRP)", "color": "ochre", "points": [{"x": r["month_label"], "y": r.get("drp_rate_pct") or 0, "n": r.get("drp_exits")} for r in rows[1:]]},
                {"name": "Core Voluntary Quits", "color": "green", "points": [{"x": r["month_label"], "y": r.get("core_vol_rate_pct") or 0, "n": r.get("core_vol_quits")} for r in rows[1:]]},
            ],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_pay_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:12] if r.get("pay_median") is not None]
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "horizontal_bar",
            "title": "Median Annualized Pay",
            "subtitle": f"Reported pay only (Sep 2026) | Cut by {res['cut_by'].replace('_', ' ')}",
            "x_label": "Median Pay (USD)", "y_label": "", "unit": "usd",
            "series": [{"name": "Median Pay", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("pay_median") or 0, "n": r.get("pay_reported_hc")} for r in rows]}],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_pay_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": _vis_id("tbl"), "kind": "table",
            "title": "Compensation Benchmarks & Compression",
            "subtitle": "Annualized adjusted basic pay (OPM Sep 2026)",
            "columns": [
                {"key": "name", "label": "Group", "format": "text"},
                {"key": "headcount", "label": "Headcount", "format": "int"},
                {"key": "pay_coverage_pct", "label": "Pay Reported %", "format": "pct"},
                {"key": "pay_p25", "label": "P25 Pay", "format": "usd"},
                {"key": "pay_median", "label": "Median Pay", "format": "usd"},
                {"key": "pay_p90", "label": "P90 Pay", "format": "usd"},
                {"key": "p90_p25_ratio", "label": "P90/P25", "format": "ratio"},
                {"key": "supervisor_premium_pct", "label": "Mgr Premium", "format": "pct"},
            ],
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_ai_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:12] if r.get("ai_exposure_pct") is not None]
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "horizontal_bar",
            "title": "Observed AI Task Exposure",
            "subtitle": "Anthropic Economic Index (Dec 2026) mapped via EEOC & O*NET 31.1",
            "x_label": "Observed AI Exposure (%)", "y_label": "", "unit": "pct",
            "series": [{"name": "AI Task Exposure", "color": "slate", "points": [{"x": _short_name(r["name"]), "y": r.get("ai_exposure_pct") or 0, "n": r.get("headcount")} for r in rows]}],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_ai_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        cols = [
            {"key": "name", "label": "Function / Series", "format": "text"},
            {"key": "headcount", "label": "Active HC", "format": "int"},
            {"key": "ai_exposure_pct", "label": "AI Exposure %", "format": "pct"},
            {"key": "augmentation_share_pct", "label": "Augment %", "format": "pct"},
            {"key": "automation_share_pct", "label": "Automate %", "format": "pct"},
            {"key": "role_complexity_jz", "label": "O*NET Zone", "format": "score"},
            {"key": "avg_annual_pay", "label": "Avg Pay", "format": "usd"},
            {"key": "core_vol_attrition_pct", "label": "Core Quits %", "format": "pct"},
        ]
        if res["rows"] and "top_software_skills" in res["rows"][0]:
            cols = [c for c in cols if c["key"] not in ("augmentation_share_pct", "automation_share_pct")]
            cols.append({"key": "top_software_skills", "label": "Top Software Skills (O*NET)", "format": "text"})
        return {
            "id": _vis_id("tbl"), "kind": "table",
            "title": "Skills, Role Complexity & Observed AI Exposure",
            "subtitle": "O*NET 31.1 + Anthropic Economic Index (Dec 2026)",
            "columns": cols,
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_ai_tasks_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": _vis_id("tbl"), "kind": "table",
            "title": "Top AI-Exposed Work Tasks: Automation vs. Augmentation",
            "subtitle": "Real O*NET 31.1 task statements joined with Anthropic Economic Index",
            "columns": [
                {"key": "series_name", "label": "Job Series", "format": "text"},
                {"key": "headcount", "label": "Employees", "format": "int"},
                {"key": "task_statement", "label": "O*NET Task", "format": "text"},
                {"key": "task_penetration_pct", "label": "Observed AI %", "format": "pct"},
                {"key": "augmentation_pct", "label": "Augment %", "format": "pct"},
                {"key": "automation_pct", "label": "Automate %", "format": "pct"},
            ],
            "rows": [{**r, "series_name": _short_name(r["series_name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_fevs_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = res["rows"][:12]
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "grouped_bar",
            "title": "2024 Engagement, Senior Leadership Trust & Intent to Leave",
            "subtitle": "Official weighted OPM FEVS 2024 (% positive / % planning to leave)",
            "x_label": "", "y_label": "Percent (%)", "unit": "pct",
            "series": [
                {"name": "Engagement (EEI)", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("eei_overall") or 0, "n": r.get("fevs_respondents")} for r in rows]},
                {"name": "Leaders Lead", "color": "slate", "points": [{"x": _short_name(r["name"]), "y": r.get("eei_leaders_lead") or 0, "n": r.get("fevs_respondents")} for r in rows]},
                {"name": "Intent to Leave", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("intent_to_leave_pct") or 0, "n": r.get("fevs_respondents")} for r in rows]},
            ],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_fevs_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": _vis_id("tbl"), "kind": "table",
            "title": "OPM FEVS 2024 Organizational Climate Scorecard",
            "subtitle": "Official POSTWT-weighted percent-positive scores",
            "columns": [
                {"key": "name", "label": "Organization / Cut", "format": "text"},
                {"key": "fevs_respondents", "label": "Responses", "format": "int"},
                {"key": "eei_overall", "label": "Engagement", "format": "pct"},
                {"key": "eei_leaders_lead", "label": "Leaders Lead", "format": "pct"},
                {"key": "eei_supervisors", "label": "Supervisors", "format": "pct"},
                {"key": "workload_reasonable", "label": "Workload", "format": "pct"},
                {"key": "pay_satisfaction", "label": "Pay Sat", "format": "pct"},
                {"key": "innovation_climate", "label": "Innovation", "format": "pct"},
                {"key": "intent_to_leave_pct", "label": "Leave Intent", "format": "pct"},
            ],
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_fevs_history_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        by_dept: dict[str, list[dict[str, Any]]] = {}
        for r in res["rows"]:
            by_dept.setdefault(_short_name(r["name"]), []).append(r)
        palette_cycle = ["green", "slate", "ochre", "ink"]
        series = []
        for idx, (dname, pts) in enumerate(by_dept.items()):
            pts.sort(key=lambda p: p["survey_year"])
            series.append({
                "name": dname,
                "color": palette_cycle[idx % len(palette_cycle)],
                "points": [{"x": str(p["survey_year"]), "y": p.get("eei_overall") or 0, "n": p.get("fevs_respondents")} for p in pts],
            })
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "line",
            "title": "3-Year Employee Engagement Index Trend (2022–2024)",
            "subtitle": "Official POSTWT-weighted OPM FEVS (% positive)",
            "x_label": "Survey Year", "y_label": "Engagement (%)", "unit": "pct",
            "series": series,
            "query_spec": qspec,
        }

    @staticmethod
    def _build_driver_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        drivers = res["drivers"]
        cv_bit = f" | 5-fold CV R² = {res['cv_r_squared']:.2f}" if res.get("cv_r_squared") is not None else ""
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "diverging",
            "title": f"Top Drivers of {res['outcome_label']}",
            "subtitle": f"Effect (pp per +1 SD) with 95% Bootstrap CI | {res['sample_units']} bureaus (R² = {res['r_squared']:.2f}{cv_bit})",
            "x_label": "Outcome Impact (pp per +1 SD)", "y_label": "", "unit": "pct",
            "series": [{
                "name": "Standardized Effect",
                "color": "green",
                "points": [
                    {
                        "x": d["factor_label"],
                        "y": d["outcome_pp_per_sd"],
                        "n": res["sample_units"],
                        "meta": {
                            "r": d["correlation_r"],
                            "strength": d["signal_strength"],
                            "category": d["category"],
                            "ci_low": d.get("ci_low"),
                            "ci_high": d.get("ci_high"),
                        },
                    }
                    for d in drivers
                ],
            }],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_diagnostic_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        contribs = res.get("contributions", [])[:8]
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "diverging",
            "title": f"Why {_short_name(res.get('sub_agency', 'Bureau'))} Differs from Benchmark",
            "subtitle": f"Actual {res.get('actual_pct', 0):.2f}% vs. Predicted {res.get('predicted_pct', 0):.2f}% ({res.get('outcome_label', '')})",
            "x_label": "Contribution vs. Federal Benchmark (pp)", "y_label": "", "unit": "pct",
            "series": [{
                "name": "Factor Contribution",
                "color": "green",
                "points": [
                    {"x": c["factor_label"], "y": c["contribution_pp"], "meta": {"category": c.get("category", "")}}
                    for c in contribs
                ],
            }],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_threshold_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        bins = res.get("bins", [])
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "grouped_bar",
            "title": f"{res.get('outcome_label', 'Attrition')} by {res.get('predictor_label', 'Factor')} Quartile",
            "subtitle": f"Headcount-balanced quartiles across {res.get('n_bureaus', 0)} matched bureaus ({str(res.get('shape', '')).replace('_', ' ')})",
            "x_label": res.get("predictor_label", ""), "y_label": "Rate (%)", "unit": "pct",
            "series": [
                {
                    "name": res.get("outcome_label", "Outcome"),
                    "color": "green",
                    "points": [{"x": f"{b['label']} ({b['predictor_min']:.0f}–{b['predictor_max']:.0f})", "y": b["outcome_pct"], "n": b["employees"]} for b in bins],
                },
                {
                    "name": "DRP Take-Up Rate",
                    "color": "ochre",
                    "points": [{"x": f"{b['label']} ({b['predictor_min']:.0f}–{b['predictor_max']:.0f})", "y": b["drp_takeup_pct"], "n": b["employees"]} for b in bins],
                },
            ],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_scatter_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        tl = res.get("trendline")
        r_str = f" | Linear correlation r = {tl['r']:+.2f}" if tl and tl.get("r") is not None else ""
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "scatter",
            "title": f"{res['x_label']} vs. {res['y_label']}",
            "subtitle": f"{len(res['rows'])} matched federal bureaus (bubble size = headcount){r_str}",
            "x_label": res["x_label"], "y_label": res["y_label"], "unit": "pct",
            "trendline": tl,
            "series": [{
                "name": "Federal Bureaus",
                "color": "green",
                "points": [
                    {
                        "x": float(r["x_val"]),
                        "y": float(r["y_val"]),
                        "n": int(r["headcount"] or 0),
                        "label": _short_name(r["name"]),
                        "meta": {"department": r["department_code"]},
                    }
                    for r in res["rows"]
                ],
            }],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_cut_attrition_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:10] if r.get("headcount") is not None]
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "grouped_bar",
            "title": f"Attrition & DRP by {res['cut_type'].replace('_', ' ').title()}",
            "subtitle": res["window_label"],
            "x_label": "", "y_label": "Rate (%)", "unit": "pct",
            "series": [
                {"name": "Deferred Resignations (DRP)", "color": "ochre", "points": [{"x": r["name"], "y": r.get("drp_takeup_pct") or 0, "n": r.get("drp_exits")} for r in rows]},
                {"name": "Core Voluntary Quits", "color": "green", "points": [{"x": r["name"], "y": r.get("core_vol_attrition_pct") or 0, "n": r.get("core_vol_quits")} for r in rows]},
            ],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_restructuring_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": _vis_id("tbl"), "kind": "table",
            "title": "Restructuring Impact & Attrition-Adjusted Talent Drain",
            "subtitle": "Bureaus >= 250 employees | Aug 2025 – Sep 2026",
            "columns": [
                {"key": "name", "label": "Bureau", "format": "text"},
                {"key": "headcount", "label": "Active HC", "format": "int"},
                {"key": "net_change_pct", "label": "Net Chg %", "format": "pct"},
                {"key": "drp_takeup_pct", "label": "DRP %", "format": "pct"},
                {"key": "involuntary_rif_pct", "label": "RIF / Invol %", "format": "pct"},
                {"key": "backfill_ratio", "label": "Backfill", "format": "ratio"},
                {"key": "stem_drain_ratio", "label": "STEM Drain", "format": "ratio"},
                {"key": "senior_drain_ratio", "label": "Senior Drain", "format": "ratio"},
                {"key": "restructuring_impact_score", "label": "Impact Score", "format": "score"},
            ],
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_cut_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:12] if r.get("headcount") is not None]
        return {
            "id": _vis_id("cht"), "kind": "chart", "chart_type": "horizontal_bar",
            "title": f"Workforce Distribution by {res['dimension'].replace('_', ' ').title()}",
            "subtitle": "Active September 2026 workforce",
            "x_label": "Employees", "y_label": "", "unit": "count",
            "series": [{"name": "Headcount", "color": "green", "points": [{"x": str(r["name"]), "y": r["headcount"], "n": r["headcount"]} for r in rows]}],
            "query_spec": qspec,
        }
