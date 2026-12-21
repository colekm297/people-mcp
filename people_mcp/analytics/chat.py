"""Conversational People Analytics Orchestrator.

Pairs a cheap, budget-capped hosted LLM API (Gemini 2.5 Flash via GEMINI_API_KEY,
strictly capped at $5.00/mo in SQLite) with a full-featured deterministic
conversational planner fallback so the app works fast, accurately, and naturally
both locally (zero key needed) and live 24/7 on colekmonroe.com.

Outputs natural adaptive prose, interactive charts (when visuals help), and
sortable tables (when tabular comparison helps)—never a rigid forced template.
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
from .semantic import DEPARTMENTS_META, get_catalog_payload, lookup_metric
from .storage import AnalyticsStore
from .taxonomy import MAJOR_FUNCTIONS

# Pricing for Gemini 2.5 Flash (per 1M tokens)
GEMINI_INPUT_USD_PER_M = 0.15
GEMINI_OUTPUT_USD_PER_M = 0.60
GEMINI_MODEL = os.environ.get("PEOPLE_ANALYTICS_GEMINI_MODEL", "gemini-2.5-flash")

# Natural-language entity matchers for real departments, bureaus, and functions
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
    "healthcare": "Healthcare & Clinical", "clinical": "Healthcare & Clinical", "medical": "Healthcare & Clinical", "nurse": "Healthcare & Clinical",
    "science": "Science & Research", "research": "Science & Research", "scientist": "Science & Research",
    "engineering": "Engineering & Architecture", "engineer": "Engineering & Architecture",
    "data": "Data, Math & Information Technology", "tech": "Data, Math & Information Technology", "it ": "Data, Math & Information Technology", "software": "Data, Math & Information Technology", "cyber": "Data, Math & Information Technology",
    "legal": "Legal, Regulatory & Compliance", "regulatory": "Legal, Regulatory & Compliance", "attorney": "Legal, Regulatory & Compliance", "compliance": "Legal, Regulatory & Compliance",
    "law enforcement": "Safety, Security & Law Enforcement", "security": "Safety, Security & Law Enforcement", "safety": "Safety, Security & Law Enforcement", "fire": "Safety, Security & Law Enforcement",
    "finance": "Finance, Accounting & Economics", "accounting": "Finance, Accounting & Economics", "budget": "Finance, Accounting & Economics", "econom": "Finance, Accounting & Economics",
    "operations": "General Operations & Administration", "admin": "General Operations & Administration",
    "human resources": "Human Resources & Talent", "hr ": "Human Resources & Talent", "talent": "Human Resources & Talent",
    "supply chain": "Supply Chain, Logistics & Transportation", "logistics": "Supply Chain, Logistics & Transportation", "transportation": "Supply Chain, Logistics & Transportation",
    "communications": "Communications, Education & Public Affairs", "education": "Communications, Education & Public Affairs",
    "facilities": "Facilities, Maintenance & Skilled Trades", "maintenance": "Facilities, Maintenance & Skilled Trades", "trades": "Facilities, Maintenance & Skilled Trades",
}


def _short_name(name: str) -> str:
    s = name.strip()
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


def _fmt_pct(v: Any) -> str:
    if v is None:
        return "Suppressed (<5)"
    if isinstance(v, str):
        return v
    return f"{float(v):.1f}%"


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


class ConversationalAnalyst:
    """Orchestrates natural-language questions over PeopleAnalyticsEngine."""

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
        """Use Gemini 2.5 Flash (under strict $5/mo cap) to synthesize natural conversational prose."""
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key or not self.store.can_spend(0.005):
            return draft_markdown, "local"

        system_prompt = (
            "You are a sharp, candid People Science & Workforce Analytics partner answering a question "
            "grounded strictly in real US federal workforce data (OPM 2025-2026, OPM FEVS 2024, O*NET 31.1, "
            "and Anthropic Economic Index Dec 2026). Rules:\n"
            "- Write concise, natural plain human English. NO rigid templates, NO robotic headers unless needed, "
            "NO code backticks, NO column names or SQL jargon.\n"
            "- Use ONLY numbers from the provided verified data JSON. Never invent or extrapolate a number.\n"
            "- Lead directly with the real answer/insight in 1-2 tight paragraphs (or short bullets when comparing 3+ items).\n"
            "- If data caveats matter directly to the answer (like DoD 0% public pay or hierarchical driver fallback), weave them in naturally in one plain sentence.\n"
            "- A chart or table may already be rendered right below your text, so highlight what stands out instead of mechanically reading every row."
        )
        compact_json = json.dumps(data_summary, default=str)[:9000]
        hist_text = ""
        if history:
            recent = history[-4:]
            hist_text = "Recent conversation:\n" + "\n".join(
                f"{m.get('role','user').title()}: {str(m.get('content',''))[:300]}" for m in recent
            ) + "\n\n"

        user_prompt = (
            f"{hist_text}"
            f"Active Role: {role.label} ({role.scope_summary})\n"
            f"User Question: {question}\n\n"
            f"Verified Analytics Result JSON:\n{compact_json}\n\n"
            "Write the clear, natural response now."
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={api_key}"
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.25, "maxOutputTokens": 450},
        }
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=18) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            usage = data.get("usageMetadata", {})
            in_tok = int(usage.get("promptTokenCount", len(user_prompt) // 4))
            out_tok = int(usage.get("candidatesTokenCount", len(text) // 4))
            cost = (in_tok * GEMINI_INPUT_USD_PER_M + out_tok * GEMINI_OUTPUT_USD_PER_M) / 1_000_000.0
            self.store.record_usage(
                provider="gemini",
                model=GEMINI_MODEL,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_usd=cost,
            )
            return text, "gemini"
        except Exception:
            return draft_markdown, "local"

    def execute_visual_spec(self, role: AnalyticsRole, query_spec: dict[str, Any]) -> dict[str, Any]:
        """Re-execute a pinned chart/table query_spec under the active role for live RBAC refresh."""
        tool = query_spec.get("tool", "")
        args = dict(query_spec.get("args") or {})
        visual_kind = query_spec.get("visual_kind", "table")

        if tool == "workforce_summary":
            res = self.engine.query_workforce_summary(role, **args)
            if visual_kind == "chart":
                return self._build_summary_chart(res, args.get("chart_mode", "drp_vs_quit"), query_spec)
            return self._build_summary_table(res, query_spec)
        if tool == "monthly_trend":
            res = self.engine.query_monthly_trend(role, **args)
            return self._build_trend_chart(res, query_spec)
        if tool == "pay_analysis":
            res = self.engine.query_pay_analysis(role, **args)
            if visual_kind == "chart":
                return self._build_pay_chart(res, query_spec)
            return self._build_pay_table(res, query_spec)
        if tool == "skills_ai":
            res = self.engine.query_skills_ai(role, **args)
            if visual_kind == "chart":
                return self._build_ai_chart(res, query_spec)
            return self._build_ai_table(res, query_spec)
        if tool == "fevs_climate":
            res = self.engine.query_fevs_climate(role, **args)
            if visual_kind == "chart":
                return self._build_fevs_chart(res, query_spec)
            return self._build_fevs_table(res, query_spec)
        if tool == "driver_attribution":
            res = self.engine.run_driver_attribution(role, **args)
            return self._build_driver_chart(res, query_spec)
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
        q = message.strip()
        low = q.lower()
        ent = _extract_entities(q)

        # Resolve org scope cleanly
        req_depts = ent["departments"] or None
        req_subs = ent["sub_agencies"] or None
        req_funcs = ent["functions"] or None
        window = ent["window"]

        # If scoped role didn't name a forbidden org, keep query cleanly in their own scope
        if role.scope_level == "sub_agency_code" and not req_subs and not req_depts:
            pass  # engine will automatically bind WHERE sub_agency_code = role.scope_value

        try:
            response = self._route_and_execute(q, low, role, req_depts, req_subs, req_funcs, window, history)
        except AnalyticsAccessDenied as exc:
            response = {
                "answer_markdown": (
                    f"**Access blocked by security policy.** {exc}\n\n"
                    "This check ran deterministically in the query layer before any rows were read. "
                    "You can switch roles in the top bar to compare what Enterprise Analyst, HRBP (Census), "
                    "and Unit Manager (NOAA) are allowed to see."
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

        payload = {
            "session_id": sid,
            "role": role.as_dict(),
            **response,
        }
        self.store.save_turn(session_id=sid, role_id=role.id, user_message=q, assistant_payload=payload)
        return payload

    def _role_safe_followups(self, role: AnalyticsRole) -> list[str]:
        if role.id == "noaa_manager":
            return [
                "Show headcount and attrition by function inside NOAA",
                "What are NOAA's 2024 engagement, leadership trust, and workload scores?",
                "Compare AI task exposure across NOAA's functions",
            ]
        if role.id == "census_hrbp":
            return [
                "Show pay progression across tenure bands inside U.S. Census Bureau",
                "Break down Census attrition by Deferred Resignations vs. regular quits",
                "What are the main drivers of voluntary attrition for Census?",
            ]
        return [
            "How did 2024 leadership trust and workload predict 2025–2026 voluntary attrition?",
            "Compare observed AI task exposure and pay across all 12 major functions",
            "Which bureaus had the sharpest restructuring impact and senior talent drain?",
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
        # 1. Explicit metric / catalog / definition questions
        if any(p in low for p in ("what metrics", "metric catalog", "how do you define", "definition of", "what data", "what datasets", "data sources")):
            sem = self.engine.lookup_semantic(q)
            cat = sem["catalog"]
            lines = [
                "Here is what this platform tracks across **7 executive outcome categories**, built entirely on real public data (OPM workforce snapshots and dynamics, 2024 OPM FEVS survey weights, O*NET 31.1 skills, and Anthropic's December 2026 Economic Index):"
            ]
            for c in cat["categories"]:
                m_names = ", ".join(m["name"] for m in c["metrics"])
                lines.append(f"- **{c['name']}:** {m_names}")
            draft = "\n".join(lines)
            return {
                "answer_markdown": draft,
                "access_denied": False,
                "visuals": [],
                "provenance": {
                    "engine_layer": "Layer 3 Semantic Catalog",
                    "tools_called": ["lookup_semantic"],
                    "datasets": ["OPM Federal Workforce Data", "OPM FEVS 2024", "O*NET 31.1", "Anthropic Economic Index (Dec 2026)"],
                    "role_scope": role.scope_summary,
                    "pay_redacted": not role.can_see_pay,
                    "cells_suppressed": 0,
                    "fallback_note": None,
                    "caveats": list(cat["caveats"].values())[:3],
                    "sql_preview": "Semantic registry lookup (no raw row scan required)",
                    "llm_mode": "local",
                },
                "followups": self._role_safe_followups(role),
            }

        # 2. Controlled SQL fallback explicitly requested (or super niche cross-cut like state x stem x grade)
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
            draft = (
                f"Executed a controlled read-only query under **{role.label}** returning **{len(res['rows'])} rows**"
                + (f" ({res['cells_suppressed']} small cells suppressed)." if res["cells_suppressed"] else ".")
            )
            return {
                "answer_markdown": draft,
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

        # 3. Driver Attribution (predict / drivers / why / correlation / link FEVS to attrition/DRP)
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
            res = self.engine.run_driver_attribution(
                role, outcome=outcome, quarter=quarter, department_code=d_code, sub_agency_code=s_code
            )
            qspec = {
                "tool": "driver_attribution",
                "visual_kind": "chart",
                "args": {"outcome": outcome, "quarter": quarter, "department_code": d_code, "sub_agency_code": s_code},
            }
            chart = self._build_driver_chart(res, qspec)
            top = res["drivers"][:4]
            bullets = []
            for d in top:
                verb = "increases" if d["standardized_beta"] > 0 else "reduces"
                sign = "+" if d["outcome_pp_per_sd"] > 0 else ""
                bullets.append(
                    f"- **{d['factor_label']}** ({d['category']}): {verb} {res['outcome_label'].lower()} "
                    f"by **{sign}{d['outcome_pp_per_sd']:.2f} percentage points per standard deviation** "
                    f"(correlation {d['correlation_r']:+.2f}, {d['signal_strength'].lower()} signal)."
                )
            fb_line = f"\n\n*Model scope note:* {res['fallback_reason']}" if res["fallback_used"] else ""
            pb_lines = []
            if res.get("top_playbooks"):
                pb_lines.append("\n\n**Highest-leverage actions:**")
                for pb in res["top_playbooks"][:2]:
                    pb_lines.append(f"- *{pb['factor']}:* {pb['actions'][0]}")
            draft = (
                f"Across **{res['sample_units']} matched federal bureaus** covering **{res['total_employees_modeled']:,} employees**, "
                f"2024 survey climate and workforce structure explain **{res['r_squared']*100:.1f}% of the variance** "
                f"in {res['outcome_label']} ({res['window_label']}, average {res['outcome_mean_pct']:.1f}%):\n\n"
                + "\n".join(bullets)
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
                    "sql_preview": f"Weighted Ridge attribution (n={res['sample_units']} bureaus, R²={res['r_squared']}, level={res['model_level']})",
                    "llm_mode": llm_used,
                },
                "followups": [
                    "Run the same driver model for Deferred Resignation (DRP) take-up",
                    "Which bureaus had the lowest 2024 senior leadership trust and highest intent to leave?",
                    "Show the bureaus hit hardest by restructuring and senior talent drain",
                ],
            }

        # 4. Skills, O*NET & Observed AI Task Exposure
        if any(k in low for k in ("ai ", "ai-", "artificial intelligence", "automation", "o*net", "onet", "skills", "job zone", "complexity", "software skill", "ai exposure")):
            want_sub = any(k in low for k in ("series", "sub-function", "subfunction", "occupation", "job", "roles", "software skill"))
            gb = "sub_function" if want_sub else ("department" if "department" in low else ("ai_exposure_tier" if "tier" in low or "gap" in low else "major_function"))
            res = self.engine.query_skills_ai(
                role, group_by=gb, department_codes=depts, sub_agency_codes=subs, major_functions=funcs, limit=15
            )
            qspec_chart = {"tool": "skills_ai", "visual_kind": "chart", "args": {"group_by": gb, "department_codes": depts, "sub_agency_codes": subs, "major_functions": funcs, "limit": 12}}
            qspec_tbl = {"tool": "skills_ai", "visual_kind": "table", "args": {"group_by": gb, "department_codes": depts, "sub_agency_codes": subs, "major_functions": funcs, "limit": 15}}
            visuals = [self._build_ai_chart(res, qspec_chart), self._build_ai_table(res, qspec_tbl)]
            top = [r for r in res["rows"] if r.get("ai_exposure_pct") is not None]
            if top:
                hi, lo = top[0], top[-1]
                pay_note = ""
                if res["pay_redacted"]:
                    pay_note = " Compensation columns are redacted under your current Manager role."
                elif hi.get("avg_annual_pay"):
                    pay_note = f" Average reported pay in {hi['name']} is {_fmt_usd(hi['avg_annual_pay'])}."
                draft = (
                    f"**{_short_name(hi['name'])}** leads with **{hi['ai_exposure_pct']:.1f}% observed AI task exposure** "
                    f"(O*NET complexity {hi.get('role_complexity_jz', '—')}/5, {_fmt_int(hi['headcount'])} employees), "
                    f"compared to **{_short_name(lo['name'])}** at **{lo['ai_exposure_pct']:.1f}%**.{pay_note} "
                    f"Core voluntary attrition in {_short_name(hi['name'])} ran **{hi.get('core_vol_attrition_pct', 0):.1f}%** "
                    f"alongside **{hi.get('drp_takeup_pct', 0):.1f}%** Deferred Resignation take-up."
                )
            else:
                draft = "No mapped occupations matched your current filter and scope."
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
                    "Which specific job series have the highest observed AI exposure and software skills?",
                    "Compare attrition and hiring rates across High vs. Low AI exposure tiers",
                    "How strongly does AI task exposure drive voluntary quits compared to leadership trust?",
                ],
            }

        # 5. Compensation & Pay Progression (explicit pay check -> triggers live AccessDenied for noaa_manager!)
        if any(k in low for k in ("pay", "salary", "salaries", "compensation", "comp ", "compression", "locality", "wage", "progression", "tenure pay", "pay band")):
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

            res = self.engine.query_pay_analysis(
                role, cut_by=cut_by, department_codes=depts, sub_agency_codes=subs, limit=15
            )
            qspec_c = {"tool": "pay_analysis", "visual_kind": "chart", "args": {"cut_by": cut_by, "department_codes": depts, "sub_agency_codes": subs, "limit": 12}}
            qspec_t = {"tool": "pay_analysis", "visual_kind": "table", "args": {"cut_by": cut_by, "department_codes": depts, "sub_agency_codes": subs, "limit": 15}}
            visuals = [self._build_pay_chart(res, qspec_c), self._build_pay_table(res, qspec_t)]
            valid = [r for r in res["rows"] if r.get("pay_median")]
            if valid:
                top_r, bot_r = valid[0], valid[-1]
                redacted_depts = [r["name"] for r in res["rows"] if (r.get("pay_coverage_pct") or 0) < 5]
                caveat_txt = (
                    f" Note that OPM redacts public salary records for {_short_name(redacted_depts[0])} (0% reported)."
                    if redacted_depts
                    else ""
                )
                draft = (
                    f"Median annualized pay ranges from **{_fmt_usd(top_r['pay_median'])}** in **{_short_name(top_r['name'])}** "
                    f"(90th percentile {_fmt_usd(top_r.get('pay_p90'))}, P90/P25 ratio {top_r.get('p90_p25_ratio', '—')}x) "
                    f"to **{_fmt_usd(bot_r['pay_median'])}** in **{_short_name(bot_r['name'])}**.{caveat_txt}"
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
                    "Switch to Unit Manager (NOAA) to watch pay access get blocked in SQL",
                ],
            }

        # 6. Engagement, Leadership, Culture & Survey (OPM FEVS 2024)
        if any(k in low for k in ("fevs", "engagement", "survey", "climate", "culture", "leadership trust", "leaders lead", "supervisor", "workload", "burnout", "satisfaction", "intent to leave", "morale", "innovation", "learning")):
            cut_dim = None
            if "supervisor" in low and ("vs" in low or "by" in low or "compared" in low):
                cut_dim = "supervisory_tier"
            elif "tenure" in low:
                cut_dim = "tenure_band"
            elif "age" in low:
                cut_dim = "age_group"
            level = "cut" if cut_dim else ("sub_agency" if (subs or depts or "bureau" in low or role.scope_level == "sub_agency_code") else "department")
            res = self.engine.query_fevs_climate(
                role, level=level, cut_dimension=cut_dim, department_codes=depts, sub_agency_codes=subs, limit=15
            )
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
                    "How strongly did those 2024 climate scores predict 2025–2026 voluntary attrition?",
                    "Compare engagement and workload between supervisors and non-supervisors",
                    "Show bureau-level engagement across Health & Human Services",
                ],
            }

        # 7. Restructuring Impact & Talent Drain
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
                    f"The table below pairs net contraction, Deferred Resignation rate, RIF rate, and backfill ratio with "
                    f"**STEM and senior-band talent drain ratios** (above 1.0x means departures pulled disproportionately from STEM or GS-14/15+ staff)."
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
                    "Show the monthly headcount and DRP wave trend over the past 14 months",
                    "What drove Deferred Resignation take-up across bureaus?",
                    "How did manager span of control change during this restructuring?",
                ],
            }

        # 8. Monthly Trend over time (trend / over time / monthly)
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
                    f"({peak_drp['drp_rate_pct']:.1f}% of workforce that month), while regular voluntary quits remained steadier across the year."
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
                    "Break down Deferred Resignations vs. regular quits by department",
                    "Which bureaus saw the sharpest net contraction?",
                    "How did hiring backfill ratios track against separations?",
                ],
            }

        # 9. Non-sensitive workforce cuts (age, education, tenure, STEM, union, permanent/term, work schedule)
        cut_keywords = {
            "age": "age_bracket",
            "education": "education_level_bracket",
            "degree": "education_level_bracket",
            "tenure": "tenure_band",
            "length of service": "tenure_band",
            "stem": "stem_occupation_type",
            "seniority": "seniority_tier",
            "grade": "seniority_tier",
            "union": "bargaining_unit_status",
            "bargaining": "bargaining_unit_status",
            "permanent": "appointment_stability",
            "term": "appointment_stability",
            "contingent": "appointment_stability",
            "seasonal": "work_schedule_group",
            "part-time": "work_schedule_group",
            "schedule": "work_schedule_group",
            "patco": "occupational_category",
        }
        matched_dim = next((dim for kw, dim in cut_keywords.items() if kw in low), None)
        if matched_dim and not any(k in low for k in ("attrition", "drp", "quit", "span", "hiring", "backfill")):
            res = self.engine.query_snapshot_cut(role, dimension=matched_dim, department_codes=depts, sub_agency_codes=subs)
            qspec_c = {"tool": "snapshot_cut", "visual_kind": "chart", "args": {"dimension": matched_dim, "department_codes": depts, "sub_agency_codes": subs}}
            chart = self._build_cut_chart(res, qspec_c)
            rows = res["rows"]
            top2 = ", ".join(f"**{r['name']}** ({_fmt_int(r['headcount'])}, {r.get('share_pct', 0):.1f}%)" for r in rows[:2])
            draft = f"Here is the active September 2026 workforce breakdown by **{matched_dim.replace('_', ' ')}**. Largest segments: {top2}."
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

        # 10. Default Core Workforce Summary (Attrition/DRP, Hiring/Backfill, Span of Control, Org/Function comparison)
        gb = "department"
        if role.scope_level == "sub_agency_code":
            gb = "major_function"
        elif "function" in low or funcs:
            gb = "major_function"
        elif subs or depts or "bureau" in low or "sub-agency" in low:
            gb = "sub_agency"

        chart_mode = "drp_vs_quit"
        sort_by = "drp_takeup_pct"
        if any(k in low for k in ("span of control", "span", "manager", "leadership layer", "supervisor ratio")):
            chart_mode = "span_of_control"
            sort_by = "span_of_control"
        elif any(k in low for k in ("hiring", "hire", "backfill", "replacement", "pathway", "intern", "growth")):
            chart_mode = "hiring_vs_seps"
            sort_by = "hiring_rate_pct"
        elif any(k in low for k in ("retirement", "retire")):
            chart_mode = "retirement_risk"
            sort_by = "retirement_risk_pct"
        elif any(k in low for k in ("headcount", "how many", "size", "overview", "summary")):
            chart_mode = "headcount_change"
            sort_by = "headcount"
        elif "quit" in low and "drp" not in low and "deferred" not in low:
            sort_by = "core_vol_attrition_pct"

        res = self.engine.query_workforce_summary(
            role,
            group_by=gb,
            window=window,
            department_codes=depts,
            sub_agency_codes=subs,
            major_functions=funcs,
            include_pay=True,
            sort_by=sort_by,
            limit=15,
        )
        qspec_c = {
            "tool": "workforce_summary",
            "visual_kind": "chart",
            "args": {
                "group_by": gb,
                "window": window,
                "department_codes": depts,
                "sub_agency_codes": subs,
                "major_functions": funcs,
                "sort_by": sort_by,
                "limit": 12,
                "chart_mode": chart_mode,
            },
        }
        qspec_t = {
            "tool": "workforce_summary",
            "visual_kind": "table",
            "args": {
                "group_by": gb,
                "window": window,
                "department_codes": depts,
                "sub_agency_codes": subs,
                "major_functions": funcs,
                "sort_by": sort_by,
                "limit": 15,
            },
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
                    f"at **{lead['span_of_control']:.1f} individual contributors per manager** "
                    f"({lead['span_shift']:+.2f} shift since August 2025), while managers represent **{lead['manager_share_pct']:.1f}%** of headcount."
                )
            elif chart_mode == "hiring_vs_seps":
                draft = (
                    f"Over {res['window_label']}, **{_short_name(lead['name'])}** led hiring velocity at **{lead['hiring_rate_pct']:.1f}%** "
                    f"({_fmt_int(lead['hires'])} hires, backfill ratio **{lead.get('backfill_ratio', 0):.2f}x** separations, "
                    f"{lead.get('early_career_share_pct', 0):.1f}% early-career Pathways hires)."
                )
            else:
                if tot_drp >= tot_quits:
                    comp_phrase = f"Deferred Resignations (**{_fmt_int(tot_drp)} exits**) outpaced regular voluntary quits (**{_fmt_int(tot_quits)} exits**)"
                else:
                    comp_phrase = f"regular voluntary quits (**{_fmt_int(tot_quits)} exits**) outpaced Deferred Resignations (**{_fmt_int(tot_drp)} exits**)"
                draft = (
                    f"Over **{res['window_label']}**, {comp_phrase} across this {_fmt_int(tot_hc)}-employee workforce. "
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
    # VISUAL SPEC BUILDERS (Charts & Sortable Tables — Pinnable to Dashboard)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_summary_chart(res: dict[str, Any], chart_mode: str, qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:12] if r.get("headcount") is not None]
        if chart_mode == "span_of_control":
            return {
                "id": _vis_id("cht"),
                "kind": "chart",
                "chart_type": "horizontal_bar",
                "title": "Manager Span of Control",
                "subtitle": f"Individual contributors per manager | {res['window_label']}",
                "x_label": "ICs per Manager",
                "y_label": "",
                "unit": "ratio",
                "series": [{
                    "name": "Span of Control",
                    "color": "green",
                    "points": [{"x": _short_name(r["name"]), "y": r.get("span_of_control") or 0, "n": r.get("headcount")} for r in rows],
                }],
                "query_spec": qspec,
            }
        if chart_mode == "hiring_vs_seps":
            return {
                "id": _vis_id("cht"),
                "kind": "chart",
                "chart_type": "grouped_bar",
                "title": "Hiring Rate vs. Total Separation Rate",
                "subtitle": res["window_label"],
                "x_label": "",
                "y_label": "Rate (%)",
                "unit": "pct",
                "series": [
                    {"name": "Hiring Rate", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("hiring_rate_pct") or 0, "n": r.get("hires")} for r in rows]},
                    {"name": "Total Separation Rate", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("total_sep_rate_pct") or 0, "n": r.get("separations")} for r in rows]},
                ],
                "query_spec": qspec,
            }
        if chart_mode == "retirement_risk":
            return {
                "id": _vis_id("cht"),
                "kind": "chart",
                "chart_type": "horizontal_bar",
                "title": "Retirement-Cliff Exposure (Age 55+ or 20+ Yrs Tenure)",
                "subtitle": "Active September 2026 workforce",
                "x_label": "Share of Workforce (%)",
                "y_label": "",
                "unit": "pct",
                "series": [{
                    "name": "Retirement-Eligible Proxy",
                    "color": "ochre",
                    "points": [{"x": _short_name(r["name"]), "y": r.get("retirement_risk_pct") or 0, "n": r.get("headcount")} for r in rows],
                }],
                "query_spec": qspec,
            }
        if chart_mode == "headcount_change":
            return {
                "id": _vis_id("cht"),
                "kind": "chart",
                "chart_type": "diverging",
                "title": "Net Headcount Change (%)",
                "subtitle": res["window_label"],
                "x_label": "Net Change (%)",
                "y_label": "",
                "unit": "pct",
                "series": [{
                    "name": "Net Headcount Change",
                    "color": "slate",
                    "points": [{"x": _short_name(r["name"]), "y": r.get("net_change_pct") or 0, "n": r.get("headcount")} for r in rows],
                }],
                "query_spec": qspec,
            }
        return {
            "id": _vis_id("cht"),
            "kind": "chart",
            "chart_type": "grouped_bar",
            "title": "Deferred Resignations (DRP) vs. Core Voluntary Quits",
            "subtitle": f"Percent of average headcount | {res['window_label']}",
            "x_label": "",
            "y_label": "Rate (%)",
            "unit": "pct",
            "series": [
                {"name": "Deferred Resignations (DRP)", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("drp_takeup_pct") or 0, "n": r.get("drp_exits")} for r in rows]},
                {"name": "Core Voluntary Quits", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("core_vol_attrition_pct") or 0, "n": r.get("core_vol_quits")} for r in rows]},
            ],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_summary_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        cols = [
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
        ]
        clean_rows = [{**r, "name": _short_name(r["name"])} for r in res["rows"]]
        return {
            "id": _vis_id("tbl"),
            "kind": "table",
            "title": f"Workforce Summary ({res['window_label']})",
            "subtitle": "Real OPM workforce metrics, span of control, AI exposure, and pay",
            "columns": cols,
            "rows": clean_rows,
            "query_spec": qspec,
        }

    @staticmethod
    def _build_trend_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"] if r.get("headcount") is not None]
        return {
            "id": _vis_id("cht"),
            "kind": "chart",
            "chart_type": "line",
            "title": "Monthly Deferred Resignations vs. Core Voluntary Quits",
            "subtitle": "Sep 2025 – Sep 2026 (% of monthly active workforce)",
            "x_label": "Month",
            "y_label": "Monthly Exit Rate (%)",
            "unit": "pct",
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
            "id": _vis_id("cht"),
            "kind": "chart",
            "chart_type": "horizontal_bar",
            "title": "Median Annualized Pay",
            "subtitle": f"Reported pay only (Sep 2026) | Cut by {res['cut_by'].replace('_', ' ')}",
            "x_label": "Median Pay (USD)",
            "y_label": "",
            "unit": "usd",
            "series": [{
                "name": "Median Pay",
                "color": "green",
                "points": [{"x": _short_name(r["name"]), "y": r.get("pay_median") or 0, "n": r.get("pay_reported_hc")} for r in rows],
            }],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_pay_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        cols = [
            {"key": "name", "label": "Group", "format": "text"},
            {"key": "headcount", "label": "Headcount", "format": "int"},
            {"key": "pay_coverage_pct", "label": "Pay Reported %", "format": "pct"},
            {"key": "pay_p25", "label": "P25 Pay", "format": "usd"},
            {"key": "pay_median", "label": "Median Pay", "format": "usd"},
            {"key": "pay_p90", "label": "P90 Pay", "format": "usd"},
            {"key": "p90_p25_ratio", "label": "P90/P25", "format": "ratio"},
            {"key": "supervisor_premium_pct", "label": "Mgr Premium", "format": "pct"},
        ]
        return {
            "id": _vis_id("tbl"),
            "kind": "table",
            "title": "Compensation Benchmarks & Compression",
            "subtitle": "Annualized adjusted basic pay (OPM Sep 2026)",
            "columns": cols,
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_ai_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:12] if r.get("ai_exposure_pct") is not None]
        return {
            "id": _vis_id("cht"),
            "kind": "chart",
            "chart_type": "horizontal_bar",
            "title": "Observed AI Task Exposure",
            "subtitle": "Anthropic Economic Index (Dec 2026) mapped via EEOC & O*NET 31.1",
            "x_label": "Observed AI Exposure (%)",
            "y_label": "",
            "unit": "pct",
            "series": [{
                "name": "AI Task Exposure",
                "color": "slate",
                "points": [{"x": _short_name(r["name"]), "y": r.get("ai_exposure_pct") or 0, "n": r.get("headcount")} for r in rows],
            }],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_ai_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        cols = [
            {"key": "name", "label": "Function / Series", "format": "text"},
            {"key": "headcount", "label": "Active HC", "format": "int"},
            {"key": "ai_exposure_pct", "label": "AI Exposure %", "format": "pct"},
            {"key": "role_complexity_jz", "label": "O*NET Zone", "format": "score"},
            {"key": "avg_annual_pay", "label": "Avg Pay", "format": "usd"},
            {"key": "core_vol_attrition_pct", "label": "Core Quits %", "format": "pct"},
            {"key": "drp_takeup_pct", "label": "DRP %", "format": "pct"},
        ]
        if res["rows"] and "top_software_skills" in res["rows"][0]:
            cols.append({"key": "top_software_skills", "label": "Top Software Skills (O*NET)", "format": "text"})
        return {
            "id": _vis_id("tbl"),
            "kind": "table",
            "title": "Skills, Role Complexity & Observed AI Exposure",
            "subtitle": "O*NET 31.1 + Anthropic Economic Index (Dec 2026)",
            "columns": cols,
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_fevs_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = res["rows"][:12]
        return {
            "id": _vis_id("cht"),
            "kind": "chart",
            "chart_type": "grouped_bar",
            "title": "2024 Engagement, Senior Leadership Trust & Intent to Leave",
            "subtitle": "Official weighted OPM FEVS 2024 (% positive / % planning to leave)",
            "x_label": "",
            "y_label": "Percent (%)",
            "unit": "pct",
            "series": [
                {"name": "Engagement (EEI)", "color": "green", "points": [{"x": _short_name(r["name"]), "y": r.get("eei_overall") or 0, "n": r.get("fevs_respondents")} for r in rows]},
                {"name": "Leaders Lead", "color": "slate", "points": [{"x": _short_name(r["name"]), "y": r.get("eei_leaders_lead") or 0, "n": r.get("fevs_respondents")} for r in rows]},
                {"name": "Intent to Leave", "color": "ochre", "points": [{"x": _short_name(r["name"]), "y": r.get("intent_to_leave_pct") or 0, "n": r.get("fevs_respondents")} for r in rows]},
            ],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_fevs_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        cols = [
            {"key": "name", "label": "Organization / Cut", "format": "text"},
            {"key": "fevs_respondents", "label": "Responses", "format": "int"},
            {"key": "eei_overall", "label": "Engagement", "format": "pct"},
            {"key": "eei_leaders_lead", "label": "Leaders Lead", "format": "pct"},
            {"key": "eei_supervisors", "label": "Supervisors", "format": "pct"},
            {"key": "workload_reasonable", "label": "Workload", "format": "pct"},
            {"key": "pay_satisfaction", "label": "Pay Sat", "format": "pct"},
            {"key": "innovation_climate", "label": "Innovation", "format": "pct"},
            {"key": "intent_to_leave_pct", "label": "Leave Intent", "format": "pct"},
        ]
        return {
            "id": _vis_id("tbl"),
            "kind": "table",
            "title": "OPM FEVS 2024 Organizational Climate Scorecard",
            "subtitle": "Official POSTWT-weighted percent-positive scores",
            "columns": cols,
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_driver_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        drivers = res["drivers"]
        return {
            "id": _vis_id("cht"),
            "kind": "chart",
            "chart_type": "diverging",
            "title": f"Top Drivers of {res['outcome_label']}",
            "subtitle": f"Effect (percentage points per +1 SD) | {res['sample_units']} matched bureaus (R² = {res['r_squared']:.2f})",
            "x_label": "Outcome Impact (pp per +1 SD)",
            "y_label": "",
            "unit": "pct",
            "series": [{
                "name": "Standardized Effect",
                "color": "green",
                "points": [
                    {
                        "x": d["factor_label"],
                        "y": d["outcome_pp_per_sd"],
                        "n": res["sample_units"],
                        "meta": {"r": d["correlation_r"], "strength": d["signal_strength"], "category": d["category"]},
                    }
                    for d in drivers
                ],
            }],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_restructuring_table(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        cols = [
            {"key": "name", "label": "Bureau", "format": "text"},
            {"key": "headcount", "label": "Active HC", "format": "int"},
            {"key": "net_change_pct", "label": "Net Chg %", "format": "pct"},
            {"key": "drp_takeup_pct", "label": "DRP %", "format": "pct"},
            {"key": "involuntary_rif_pct", "label": "RIF / Invol %", "format": "pct"},
            {"key": "backfill_ratio", "label": "Backfill", "format": "ratio"},
            {"key": "stem_drain_ratio", "label": "STEM Drain", "format": "ratio"},
            {"key": "senior_drain_ratio", "label": "Senior Drain", "format": "ratio"},
            {"key": "restructuring_impact_score", "label": "Impact Score", "format": "score"},
        ]
        return {
            "id": _vis_id("tbl"),
            "kind": "table",
            "title": "Restructuring Impact & Attrition-Adjusted Talent Drain",
            "subtitle": "Bureaus >= 250 employees | Aug 2025 – Sep 2026",
            "columns": cols,
            "rows": [{**r, "name": _short_name(r["name"])} for r in res["rows"]],
            "query_spec": qspec,
        }

    @staticmethod
    def _build_cut_chart(res: dict[str, Any], qspec: dict[str, Any]) -> dict[str, Any]:
        rows = [r for r in res["rows"][:12] if r.get("headcount") is not None]
        return {
            "id": _vis_id("cht"),
            "kind": "chart",
            "chart_type": "horizontal_bar",
            "title": f"Workforce Distribution by {res['dimension'].replace('_', ' ').title()}",
            "subtitle": "Active September 2026 workforce",
            "x_label": "Employees",
            "y_label": "",
            "unit": "count",
            "series": [{
                "name": "Headcount",
                "color": "green",
                "points": [{"x": str(r["name"]), "y": r["headcount"], "n": r["headcount"]} for r in rows],
            }],
            "query_spec": qspec,
        }
