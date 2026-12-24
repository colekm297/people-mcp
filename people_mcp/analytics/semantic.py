"""Layer 3: Rich Semantic Layer — Outcome Catalog, Definitions, Caveats & Playbooks.

Provides authoritative plain-English definitions, exact formulas/denominators,
real public data caveats, 8 agency mission profiles, and driver-to-action
playbooks for executive and HRBP conversations.
"""
from __future__ import annotations

from typing import Any

from .registry import filter_window_options, filter_workforce_cut_options, registry_catalog_metadata
from .taxonomy import MAJOR_FUNCTIONS

DEPARTMENTS_META: dict[str, dict[str, Any]] = {
    "DOD": {
        "name": "Department of Defense",
        "short_name": "Defense",
        "mission": "National defense civilian workforce across Army, Navy, Air Force, and Defense-wide agencies (logistics, health, R&D, acquisition, engineering).",
        "notable_bureaus": ["Army Corps of Engineers", "Naval Sea Systems Command", "Air Force Materiel Command", "Defense Health Agency", "Defense Logistics Agency"],
        "pay_caveat": "OPM redacts 100% of Defense civilian pay in public snapshots; headcount, attrition, DRP, org structure, skills, AI exposure, and 181K FEVS survey responses are fully available.",
    },
    "HS": {
        "name": "Department of Homeland Security",
        "short_name": "Homeland Security",
        "mission": "Border security, aviation security, immigration services, cybersecurity (CISA), emergency management (FEMA), Coast Guard, and Secret Service.",
        "notable_bureaus": ["Customs and Border Protection", "TSA", "ICE", "USCIS", "FEMA", "CISA", "Secret Service"],
        "pay_caveat": "OPM reports pay for ~23% of DHS employees (redacting most law-enforcement and security pay records); pay statistics cover non-redacted roles only and note exact pay coverage.",
    },
    "TR": {
        "name": "Department of the Treasury",
        "short_name": "Treasury",
        "mission": "Federal revenue collection (IRS), fiscal operations, currency/mint production, bank supervision (OCC), and financial intelligence.",
        "notable_bureaus": ["Internal Revenue Service", "Bureau of the Fiscal Service", "Office of the Comptroller of the Currency", "U.S. Mint"],
        "pay_caveat": "83% public pay coverage. Experienced a major -24% workforce contraction across 2025–2026 driven heavily by Deferred Resignation take-up at the IRS.",
    },
    "HE": {
        "name": "Department of Health and Human Services",
        "short_name": "Health & Human Services",
        "mission": "Biomedical research (NIH), drug and food regulation (FDA), public health (CDC), Medicare/Medicaid (CMS), and Indian Health Service.",
        "notable_bureaus": ["FDA", "NIH", "CDC", "CMS", "Indian Health Service", "HRSA"],
        "pay_caveat": "98% public pay coverage with deep clinical, scientific, and regulatory talent density.",
    },
    "AG": {
        "name": "Department of Agriculture",
        "short_name": "Agriculture",
        "mission": "Forest management (Forest Service), food safety inspection, agricultural science, rural development, and conservation.",
        "notable_bureaus": ["Forest Service", "Food Safety and Inspection Service", "NRCS", "APHIS", "Agricultural Research Service"],
        "pay_caveat": "99% public pay coverage; significant seasonal workforce and -17% 14-month contraction led by Deferred Resignations.",
    },
    "CM": {
        "name": "Department of Commerce",
        "short_name": "Commerce",
        "mission": "Economic statistics (Census), weather and ocean science (NOAA), intellectual property (USPTO), and measurement standards (NIST).",
        "notable_bureaus": ["U.S. Patent and Trademark Office", "U.S. Census Bureau", "NOAA", "NIST", "International Trade Administration"],
        "pay_caveat": "98% public pay coverage across highly distinct bureau missions (high-pay specialized USPTO/NIST vs. field-heavy Census).",
    },
    "DL": {
        "name": "Department of Labor",
        "short_name": "Labor",
        "mission": "Workplace safety (OSHA, MSHA), labor statistics (BLS), wage-and-hour enforcement, and employment/benefits administration.",
        "notable_bureaus": ["Bureau of Labor Statistics", "OSHA", "MSHA", "Wage and Hour Division"],
        "pay_caveat": "91% public pay coverage; -19% 14-month contraction with heavy DRP participation.",
    },
    "NN": {
        "name": "National Aeronautics and Space Administration",
        "short_name": "NASA",
        "mission": "Human spaceflight, launch operations, aeronautics research, and space and earth science, run from headquarters and nine field centers.",
        "notable_bureaus": ["Johnson Space Center", "Kennedy Space Center", "Marshall Space Flight Center", "Goddard Space Flight Center", "Langley Research Center"],
        "pay_caveat": "Over 99% public pay coverage. NASA is not named in OPM's public survey file, so it has no engagement scores. Many engineers hired since July 2026 are on file with a high school education, so its degree counts are off.",
    },
}

DATA_CAVEATS: dict[str, str] = {
    "drp_accounting": (
        "Separations from September 2025 through September 2026 include Deferred Resignation Program (DRP) "
        "exits flagged explicitly by OPM. We separate Core Voluntary Attrition (non-DRP quits) from DRP take-up "
        "so restructuring waves do not distort underlying retention trends."
    ),
    "dod_dhs_pay_redaction": (
        "OPM redacts public salary records for 100% of Department of Defense civilians and ~77% of Homeland Security "
        "employees. Pay benchmarks reflect employees with reported pay only, and pay coverage is reported alongside every figure."
    ),
    "fevs_2024_final_baseline": (
        "OPM FEVS 2024 is the final centralized government-wide federal employee survey (OPM canceled 2025 and "
        "decentralized agency surveys in late 2026). All scores use official survey post-stratification weights and "
        "were collected before the 2025 restructuring, so they come before the exits they are compared with."
    ),
    "deidentified_progression_proxy": (
        "Public OPM microdata is fully de-identified with no individual employee IDs. Career progression is measured "
        "through real grade-mix shifts, senior-band concentration, and pay-by-tenure trajectories rather than individual promotion tracking."
    ),
    "soc_crosswalk_precision": (
        "Skills (O*NET 31.1, Dec 2026) and real-world observed AI task exposure (Anthropic Economic Index, Dec 2026) "
        "join to federal job series via the official EEOC OPM-to-SOC crosswalk plus post-2022 series (Data Science, Wildland Fire), "
        "with minor/major SOC group rollups where EEOC specifies broad codes."
    ),
    "fevs_momentum_2022_2024": (
        "Climate momentum is the change in a bureau's OPM FEVS score between the 2022 and 2024 surveys (2023 adds the "
        "department and agency trend lines). Only bureaus that match exactly across survey years carry a momentum score, "
        "and momentum describes the climate trajectory before the 2025 restructuring, not what changed during it."
    ),
    "ai_automation_vs_augmentation": (
        "Automation share is the part of an occupation's observed Claude task usage where the AI performs the task directly; "
        "augmentation share is where it works alongside the person (Anthropic Economic Index, Dec 2026). Both describe how "
        "AI is used on a role's tasks today, not whether jobs will be replaced, and they reach federal series through the "
        "EEOC OPM-to-SOC crosswalk."
    ),
    "model_validation_honesty": (
        "The factor model compares up to 86 bureaus, not people. It is judged on bureaus it has not seen: 5-fold cross-validation "
        "over 40 seeded shuffles, the same again without the most extreme bureau, and whole departments held out. Factors are listed "
        "only when all three beat guessing the average. Otherwise the app shows each score's own correlation with a 95% range and says "
        "how many hold up after testing all of them. The ranges come from 1,000 resamples of bureaus. In the model itself, ridge "
        "shrinks effects toward zero, so a range there describes the shrunken estimate and can be too narrow."
    ),
    "bureau_diagnostics_association": (
        "Factor models, quartile comparisons and bureau comparisons describe what goes together across bureaus. They do not show causes "
        "and say nothing about individual employees. Each quartile holds only a handful of bureaus, and a few large ones carry most of its weight."
    ),
    "small_cell_suppression": (
        "Every answer hides counts, rates and pay that rest on fewer than 5 people, plus a second cell when only one "
        "is hidden, so a total in the same answer cannot be subtracted back. Hidden cells are blank or marked suppressed, and the app does not say which is which. "
        "Each answer is checked on its own: comparing several differently filtered answers can still narrow down a small group."
    ),
    "drp_payroll_caveat": (
        "Payroll impact figures measure annualized base + locality pay from non-redacted OPM records only. "
        "They do NOT include federal benefits (FERS, FEHB, TSP matching — typically ~30–35% on top of base pay) "
        "and do NOT subtract short-term paid administrative leave paid to Deferred Resignation (DRP) participants "
        "prior to their final separation date, nor do they estimate redacted DoD or DHS salaries."
    ),
}

METRIC_CATALOG: list[dict[str, Any]] = [
    {
        "id": "attrition_retention",
        "name": "Attrition & Retention",
        "description": "Separations across arbitrary time windows, cleanly isolating core voluntary quits from Deferred Resignations, retirements, and layoffs.",
        "metrics": [
            {
                "id": "total_separation_rate",
                "name": "Total Separation Rate",
                "source": "OPM Separations & Employment",
                "definition": "All employee exits over the selected time window divided by average active headcount.",
                "denominator": "Average of the window's opening and closing headcount (driver models use the monthly average)",
                "caveats": ["drp_accounting"],
            },
            {
                "id": "core_voluntary_attrition_rate",
                "name": "Core Voluntary Attrition Rate",
                "source": "OPM Separations & Employment",
                "definition": "Standard voluntary employee quits excluding Deferred Resignations (DRP) and retirements.",
                "denominator": "Average of the window's opening and closing headcount (driver models use the monthly average)",
                "caveats": ["drp_accounting"],
            },
            {
                "id": "drp_takeup_rate",
                "name": "Deferred Resignation (DRP) Take-Up Rate",
                "source": "OPM Separations & Employment",
                "definition": "Share of workforce exiting specifically through the 2025–2026 Deferred Resignation Program (split by quit vs. retirement pathways).",
                "denominator": "Average of the window's opening and closing headcount (driver models use the monthly average)",
                "caveats": ["drp_accounting"],
            },
            {
                "id": "involuntary_rif_rate",
                "name": "Involuntary & RIF Separation Rate",
                "source": "OPM Separations & Employment",
                "definition": "Terminations, expired appointments and Reductions in Force (layoffs) divided by average headcount. Layoffs are a small part: 380 of 16,051 across the eight agencies here from September 2025 to September 2026.",
                "denominator": "Average of the window's opening and closing headcount (driver models use the monthly average)",
                "caveats": [],
            },
            {
                "id": "retirement_exposure",
                "name": "Retirement & Retirement-Cliff Exposure",
                "source": "OPM Separations & Employment",
                "definition": "Actual non-DRP retirement rate paired with forward-looking share of active employees age 55+ or with 20+ years of service.",
                "denominator": "Active headcount (latest snapshot) / average headcount (rate)",
                "caveats": [],
            },
        ],
    },
    {
        "id": "hiring_mobility",
        "name": "Hiring, Mobility & Workforce Growth",
        "description": "Net headcount velocity, hiring channel mix, backfill replacement, early-career intake, and inter-agency talent flows.",
        "metrics": [
            {
                "id": "net_headcount_change",
                "name": "Net Headcount Change",
                "source": "OPM Employment Snapshots",
                "definition": "Absolute and percentage change in active headcount between the start and end of any chosen window.",
                "denominator": "Starting period headcount",
                "caveats": [],
            },
            {
                "id": "hiring_rate_channel_mix",
                "name": "Hiring Rate & Channel Mix",
                "source": "OPM Accessions & Employment",
                "definition": "Total hires broken down by Competitive Service, Excepted Service, Senior Executive appointments, and Transfers-In.",
                "denominator": "Average of the window's opening and closing headcount (driver models use the monthly average)",
                "caveats": [],
            },
            {
                "id": "backfill_ratio",
                "name": "Backfill / Replacement Ratio",
                "source": "OPM Accessions & Separations",
                "definition": "Total new hires divided by total separations; values below 1.0 mean fewer recorded hires than exits. Headcount can still move differently, because the two come from separate OPM files.",
                "denominator": "Total separations over the selected period window",
                "caveats": ["drp_accounting"],
            },
            {
                "id": "early_career_pipeline_share",
                "name": "Early-Career Pipeline Share",
                "source": "OPM Accessions",
                "definition": "Share of new hires entering via federal Pathways programs (Interns, Student Trainees, Recent Graduates, Presidential Management Fellows).",
                "denominator": "Total accessions over the selected period window",
                "caveats": [],
            },
            {
                "id": "net_transfer_flow",
                "name": "Inter-Agency Net Talent Flow",
                "source": "OPM Accessions & Separations",
                "definition": "Transfers into an organization minus transfers out, revealing net federal talent importers vs. exporters.",
                "denominator": "Count (and rate per 1,000 employees)",
                "caveats": [],
            },
        ],
    },
    {
        "id": "org_structure",
        "name": "Org Structure, Span of Control & Stability",
        "description": "Manager spans, leadership layers, restructuring compression, permanent vs. contingent mix, and union coverage.",
        "metrics": [
            {
                "id": "span_of_control",
                "name": "Manager Span of Control",
                "source": "OPM Employment Snapshots",
                "definition": "Average number of individual contributors per supervisor or manager.",
                "denominator": "Active supervisors and managers (including senior executives)",
                "caveats": [],
            },
            {
                "id": "leadership_layer_mix",
                "name": "Leadership Layer Mix",
                "source": "OPM Employment Snapshots",
                "definition": "Share of workforce across Senior Executives, Managers/Supervisors, Team Leaders, and Individual Contributors.",
                "denominator": "Total active headcount",
                "caveats": [],
            },
            {
                "id": "manager_ratio_shift",
                "name": "Manager-to-Staff Ratio Shift",
                "source": "OPM Employment Snapshots (Aug 2025 vs. Sep 2026)",
                "definition": "Change in manager share and span of control over the 14-month restructuring window.",
                "denominator": "Comparison of start vs. end snapshot",
                "caveats": [],
            },
            {
                "id": "workforce_stability",
                "name": "Workforce Stability & Contingent Share",
                "source": "OPM Employment Snapshots",
                "definition": "Permanent career staff vs. temporary/term appointments and full-time vs. part-time/seasonal schedules.",
                "denominator": "Total active headcount",
                "caveats": [],
            },
            {
                "id": "bargaining_unit_coverage",
                "name": "Bargaining Unit Coverage",
                "source": "OPM Employment Snapshots",
                "definition": "Share of bargaining-eligible employees represented by a union.",
                "denominator": "Total bargaining-eligible employees (excluding OPM-redacted records)",
                "caveats": [],
            },
        ],
    },
    {
        "id": "compensation_progression",
        "name": "Compensation & Career Progression",
        "description": "Real salary distributions, pay compression, senior-band concentration, pay-by-tenure trajectories, and locality footprints.",
        "metrics": [
            {
                "id": "pay_benchmarks",
                "name": "Pay Distribution Benchmarks",
                "source": "OPM Employment Snapshots",
                "definition": "Median, 25th, 75th, and 90th percentile annualized adjusted basic pay, respecting role permissions and OPM agency redactions.",
                "denominator": "Employees with non-redacted annualized pay",
                "caveats": ["dod_dhs_pay_redaction"],
            },
            {
                "id": "pay_compression",
                "name": "Pay Compression & Supervisor Premium",
                "source": "OPM Employment Snapshots",
                "definition": "90th-to-25th percentile pay ratio and percentage premium of median supervisor pay over median individual-contributor pay.",
                "denominator": "Employees with reported pay inside the selected scope",
                "caveats": ["dod_dhs_pay_redaction"],
            },
            {
                "id": "senior_band_concentration",
                "name": "Senior-Band Concentration (GS-14/15 & SES)",
                "source": "OPM Employment Snapshots",
                "definition": "Share of workforce in senior grades (GS-14/15 and Senior Executive Service) and 14-month shift.",
                "denominator": "Total active headcount",
                "caveats": ["deidentified_progression_proxy"],
            },
            {
                "id": "tenure_pay_trajectory",
                "name": "Tenure-to-Pay Trajectory",
                "source": "OPM Employment Snapshots",
                "definition": "Median pay across tenure bands (under 1 yr through 20+ yrs) serving as a de-identified career progression benchmark.",
                "denominator": "Employees with reported pay per tenure band",
                "caveats": ["dod_dhs_pay_redaction", "deidentified_progression_proxy"],
            },
            {
                "id": "geographic_pay_footprint",
                "name": "Geographic & Locality Pay Footprint",
                "source": "OPM Employment Snapshots",
                "definition": "Headcount concentration and median pay differentials across states and federal locality pay areas.",
                "denominator": "Employees per state / locality pay area",
                "caveats": ["dod_dhs_pay_redaction"],
            },
        ],
    },
    {
        "id": "skills_ai_readiness",
        "name": "Skills, Talent Density & AI Exposure",
        "description": "Real-world observed AI task exposure (Anthropic Economic Index Dec 2026) combined with O*NET 31.1 role complexity and skill footprints.",
        "metrics": [
            {
                "id": "observed_ai_exposure",
                "name": "Observed AI Task Exposure",
                "source": "Anthropic Economic Index (Dec 2026) + EEOC Crosswalk + OPM",
                "definition": "Headcount-weighted observed AI exposure score (0–100%) and share of workforce in high-exposure roles (>=40% task exposure).",
                "denominator": "Employees mapped via EEOC OPM-to-SOC crosswalk",
                "caveats": ["soc_crosswalk_precision"],
            },
            {
                "id": "role_complexity_job_zone",
                "name": "Role Complexity Index (O*NET Job Zone)",
                "source": "O*NET 31.1 + EEOC Crosswalk + OPM",
                "definition": "Headcount-weighted O*NET Job Zone (1–5 scale measuring required preparation, education, and analytical complexity).",
                "denominator": "Mapped employees",
                "caveats": ["soc_crosswalk_precision"],
            },
            {
                "id": "stem_degree_density",
                "name": "STEM & Advanced-Degree Density",
                "source": "OPM Employment Snapshots",
                "definition": "Share of employees in Science, Technology, Engineering, Math, and Health occupations alongside Master's/Doctoral degree density.",
                "denominator": "Total active headcount",
                "caveats": [],
            },
            {
                "id": "essential_software_skills",
                "name": "Top Essential & Software Skill Footprints",
                "source": "O*NET 31.1 + OPM",
                "definition": "Most concentrated core workplace skills and in-demand software/technical tools across a bureau or function's occupation mix.",
                "denominator": "Mapped sub-functions weighted by active headcount",
                "caveats": ["soc_crosswalk_precision"],
            },
            {
                "id": "ai_automation_vs_augmentation",
                "name": "Task-Level AI Automation vs. Augmentation",
                "source": "Anthropic Economic Index (Dec 2026) + EEOC Crosswalk + OPM",
                "definition": "For each occupation's most-penetrated tasks, the share of observed AI usage that automates the task versus augments the person doing it, rolled up to bureau and function by headcount. High automation share with high exposure marks roles where work is being absorbed by AI; high augmentation share marks roles where AI is a copilot.",
                "denominator": "Employees mapped via EEOC OPM-to-SOC crosswalk",
                "caveats": ["ai_automation_vs_augmentation", "soc_crosswalk_precision"],
            },
            {
                "id": "ai_exposed_attrition_gap",
                "name": "AI-Exposed Attrition & Hiring Gap",
                "source": "OPM Dynamics + Anthropic Economic Index",
                "definition": "Compares voluntary quits, DRP take-up, and hiring rates in high-AI-exposure roles vs. moderate- and low-exposure roles.",
                "denominator": "Average headcount per AI exposure tier",
                "caveats": ["soc_crosswalk_precision", "drp_accounting"],
            },
        ],
    },
    {
        "id": "engagement_culture",
        "name": "Engagement, Leadership & Culture",
        "description": "Official POSTWT-weighted OPM Federal Employee Viewpoint Survey indices: 2024 levels joined across 86 exactly matched bureaus, plus the 2022 → 2023 → 2024 climate trajectory.",
        "metrics": [
            {
                "id": "employee_engagement_index",
                "name": "Employee Engagement Index (EEI & 3 Sub-Indices)",
                "source": "OPM FEVS 2024 (Weighted)",
                "definition": "Official 15-item engagement composite plus Leaders Lead (senior leadership trust), Supervisors (immediate manager effectiveness), and Intrinsic Work Experience.",
                "denominator": "Weighted valid survey respondents (% positive)",
                "caveats": ["fevs_2024_final_baseline"],
            },
            {
                "id": "global_pay_satisfaction",
                "name": "Global Satisfaction & Pay Satisfaction",
                "source": "OPM FEVS 2024 (Weighted)",
                "definition": "Four-item satisfaction composite (job, pay, organization, recommend as a good workplace) plus standalone pay satisfaction.",
                "denominator": "Weighted valid survey respondents (% positive)",
                "caveats": ["fevs_2024_final_baseline"],
            },
            {
                "id": "performance_confidence_innovation",
                "name": "Performance Confidence, Innovation & Autonomy",
                "source": "OPM FEVS 2024 (Weighted)",
                "definition": "Work-unit quality and adaptability index paired with Innovation Climate (resources for new ideas) and Job Autonomy.",
                "denominator": "Weighted valid survey respondents (% positive)",
                "caveats": ["fevs_2024_final_baseline"],
            },
            {
                "id": "workload_learning_climate",
                "name": "Workload Sustainability & Learning Climate",
                "source": "OPM FEVS 2024 (Weighted)",
                "definition": "Reasonable workload and work-life support scores alongside real skill-building and training opportunity scores.",
                "denominator": "Weighted valid survey respondents (% positive)",
                "caveats": ["fevs_2024_final_baseline"],
            },
            {
                "id": "fevs_climate_momentum",
                "name": "3-Year Climate Momentum (FEVS 2022 → 2023 → 2024)",
                "source": "OPM FEVS 2022, 2023 & 2024 (Weighted)",
                "definition": "Change from 2022 to 2024 in engagement (EEI), leadership trust, workload sustainability and intent to leave, per exact-matched bureau, with 2022 → 2023 → 2024 trend lines at department and agency level. Shows whether a bureau was already deteriorating before the 2025 restructuring.",
                "denominator": "Weighted valid survey respondents (% positive), percentage-point change",
                "caveats": ["fevs_momentum_2022_2024", "fevs_2024_final_baseline"],
            },
            {
                "id": "stated_intent_to_leave",
                "name": "Stated Intent to Leave",
                "source": "OPM FEVS 2024 (Weighted)",
                "definition": "Share of employees planning to leave within 12 months, split between leaving government entirely vs. transferring to another federal agency.",
                "denominator": "Weighted valid survey respondents",
                "caveats": ["fevs_2024_final_baseline"],
            },
        ],
    },
    {
        "id": "org_change_drivers",
        "name": "Org Change, Restructuring & Climate",
        "description": "Restructuring measures, and tests of whether 2024 survey scores and workforce traits line up with 2025–2026 exits.",
        "metrics": [
            {
                "id": "restructuring_impact_score",
                "name": "Restructuring Impact Score",
                "source": "OPM Employment + Separations + Accessions",
                "definition": "Composite severity view combining 14-month net contraction, DRP take-up rate, RIF rate, and hiring slowdown per bureau or function.",
                "denominator": "Normalized across all scoped bureaus",
                "caveats": ["drp_accounting"],
            },
            {
                "id": "climate_attrition_drivers",
                "name": "Survey Scores and Exits: Bureau Factor Model",
                "source": "OPM FEVS 2024 + OPM Dynamics + O*NET + Anthropic AI Index",
                "definition": "Ridge regression, weighted by the square root of headcount, asking whether 2024 survey scores, their 2022 → 2024 change and opening-month workforce traits line up with quits, deferred resignations, all exits or headcount change across bureaus. It lists factors only when it beats guessing the average on bureaus and departments it has not seen. In this data the government-wide model does not, for any outcome. It can run for all bureaus, one department or one job function, and falls back to the parent group when a cut is too small.",
                "denominator": "Matched bureaus (minimum 10 units & 100 avg employees per bureau; 12 cells & 35 avg employees per function cell)",
                "caveats": ["fevs_2024_final_baseline", "fevs_momentum_2022_2024", "drp_accounting", "model_validation_honesty"],
            },
            {
                "id": "driver_model_validation",
                "name": "Held-Out Fit & 95% Ranges",
                "source": "OPM FEVS + OPM Dynamics (model diagnostics)",
                "definition": "Cross-validated R² is measured three ways on bureaus the model has not seen, and the lowest one sets the tier (Strong, Moderate, Weak or Not predictive). Zero means no better than guessing the average. In-sample R² is shown only for contrast. 95% ranges come from 1,000 resamples of bureaus. A factor whose range includes zero is not a finding.",
                "denominator": "Matched bureaus in the fitted model",
                "caveats": ["model_validation_honesty"],
            },
            {
                "id": "bureau_outlier_diagnostics",
                "name": "Bureau Comparison",
                "source": "OPM FEVS + OPM Dynamics + O*NET + Anthropic AI Index",
                "definition": "One bureau's rate against the average of matched bureaus, its rank, and where its workforce and survey scores differ most from the average bureau. An expected rate and a factor split appear only when the factor model holds up on bureaus it has not seen. The differences are not reasons.",
                "denominator": "Matched bureaus in the Enterprise model",
                "caveats": ["bureau_diagnostics_association", "model_validation_honesty"],
            },
            {
                "id": "non_linear_threshold_analysis",
                "name": "Quartile Comparison (Tipping-Point Check)",
                "source": "OPM FEVS + OPM Dynamics + O*NET + Anthropic AI Index",
                "definition": "Bureaus ranked on one score and cut into four groups of equal headcount, with the pooled rate in each, a 95% range on the lowest-to-highest gap, and how often shuffled bureaus give groups that far apart. Four groups always have a largest step, so a step alone is never called a tipping point.",
                "denominator": "Headcount-weighted matched bureaus per bin",
                "caveats": ["bureau_diagnostics_association"],
            },
            {
                "id": "talent_drain_index",
                "name": "Attrition-Adjusted Talent Drain",
                "source": "OPM Separations & Employment",
                "definition": "Compares the STEM, senior-grade, and high-AI-exposure share of departing employees against the active workforce baseline (>1.0x indicates disproportionate talent drain).",
                "denominator": "Active workforce share vs. separation share",
                "caveats": ["drp_accounting"],
            },
        ],
    },
]

DRIVER_PLAYBOOKS: dict[str, list[str]] = {
    "eei_leaders_lead": [
        "Institute bi-weekly transparent leadership Q&As linking restructuring decisions directly to bureau mission priorities.",
        "Publish clear 90-day organizational roadmaps so senior and mid-career staff know what is planned.",
        "Hold skip-level listening sessions in the bottom-quartile bureaus where senior-leader trust trails immediate-supervisor trust.",
    ],
    "eei_supervisors": [
        "Target first-line manager enablement in bureaus with high voluntary quits: regular 1:1s, workload triage, and career development check-ins.",
        "Audit overloaded managers (span of control above 12:1) who cannot realistically coach or retain flight-risk ICs.",
    ],
    "eei_intrinsic_work": [
        "Re-anchor day-to-day role clarity and project ownership after reorganizations so surviving teams know what stopped vs. what still matters.",
        "Reassign under-utilized specialists onto high-priority mission bottlenecks rather than leaving talent stranded in shrinking units.",
    ],
    "workload_reasonable": [
        "Re-scope low-value deliverables after DRP/attrition exits instead of silently redistributing departed headcount onto remaining staff.",
        "Deploy targeted AI workflow tooling in high-exposure administrative functions to relieve repetitive workload spikes.",
    ],
    "pay_satisfaction": [
        "Audit pay compression between senior ICs and first-line supervisors, especially in STEM, IT, and regulatory series competing with private-sector wages.",
        "Use targeted retention incentives, special salary rates, or non-monetary flexibility where statutory base pay bands are capped.",
    ],
    "innovation_climate": [
        "Protect dedicated time and small pilot budgets for process modernization so top builders feel agency to improve legacy workflows.",
        "Streamline multi-layer sign-off bottlenecks in bureaus showing low autonomy and slow approval perception.",
    ],
    "learning_development": [
        "Launch structured AI-augmentation and technical upskilling cohorts focused on roles with >=40% observed AI task exposure.",
        "Create internal detail/rotation marketplaces so high-potential staff can build new skills without leaving the agency.",
    ],
    "intent_to_leave_pct": [
        "Use high 2024 intent to leave to choose where to ask questions, not to forecast exits: in this data it does not line up with later quits. Start with stay interviews for critical STEM and GS-14/15 staff.",
        "Separate internal federal transfer intent (fixable via internal mobility) from external exit intent (staff may cite pay, workload or burnout).",
    ],
    "eei_delta_22_24": [
        "Where engagement fell from 2022 to 2024, ask staff why and fix the top two items they name. The drop alone does not forecast exits in this data.",
        "Where engagement rose through 2024, protect what worked (manager cadence, recognition, clear priorities) from being disrupted by consolidation.",
    ],
    "leaders_delta_22_24": [
        "In bureaus where senior-leadership trust slid 2022 → 2024, rebuild credibility before the next change announcement: plain explanations of decisions, named owners and dates for commitments, and follow-through reports.",
        "Use skip-level sessions to hear why trust moved, and publish what leadership changed in response within 30 days.",
    ],
    "workload_delta_22_24": [
        "Where workload scores were already falling from 2022 to 2024, re-scope or retire work before passing departed colleagues' tasks to remaining staff.",
        "Add surge capacity (details, term hires, contractors for peaks) in units with a declining workload trend and high exit exposure.",
    ],
    "intent_delta_22_24": [
        "Where intent to leave rose from 2022 to 2024, hold stay interviews with critical-skill and senior-band staff. The rise alone does not forecast exits in this data.",
        "Split rising intent into leave-government versus transfer, and answer transfer intent with internal mobility and detail opportunities.",
    ],
    "avg_automation_pct": [
        "Where observed AI use mostly automates tasks, redesign the role around the remaining judgment work and tell staff what the new job is before they infer it.",
        "Pair automation-heavy functions with reskilling pathways into the adjacent roles where AI is augmenting rather than absorbing work.",
    ],
    "avg_augmentation_pct": [
        "Where AI mostly augments the person, invest in tooling, prompt practice and review norms so productivity gains show up as capacity rather than as unmanaged workload.",
    ],
    "span_of_control": [
        "Rebalance spans after restructuring exits: consolidate overly narrow layers (<4:1) and relieve stretched operational spans (>14:1).",
        "Pair high-span field managers with dedicated team leads or administrative coordinators.",
    ],
    "retirement_risk_pct": [
        "Build immediate knowledge-transfer and phased-retirement plans in units where >35% of staff are age 55+ or past 20 years of tenure.",
        "Pair senior specialists with Pathways early-career hires or mid-level deputies 12–18 months ahead of projected retirement cliffs.",
    ],
    "avg_ai_exposure": [
        "Prioritize human-in-the-loop AI augmentation pilots in high-exposure knowledge functions (Legal/Regulatory, Finance, Data/IT, Admin) rather than reactive headcount cuts.",
        "Track hiring velocity vs. attrition in high-AI-exposure roles before reading anything into a shrinking headcount.",
    ],
    "avg_job_zone": [
        "Protect deep specialist pipelines (Job Zone 4–5 roles like research scientists, patent examiners, engineers) where external backfill takes 6–12 months.",
    ],
    "permanent_pct": [
        "Monitor term and seasonal conversion pathways carefully so temporary appointment expirations do not hollow out frontline seasonal operations.",
    ],
    "senior_band_pct": [
        "Audit succession benches in top-heavy units where GS-14/15 and SES exits carry disproportionate institutional knowledge loss.",
    ],
}

SUGGESTED_PROMPTS: list[dict[str, str]] = [
    {
        "label": "DRP vs. regular voluntary quits",
        "prompt": "Which departments saw the biggest Deferred Resignation wave versus regular voluntary quits since September 2025?",
    },
    {
        "label": "Did 2024 survey scores predict quits?",
        "prompt": "Did 2024 leadership trust, supervisor effectiveness and workload scores predict 2025–2026 voluntary quits across bureaus?",
    },
    {
        "label": "Climate momentum 2022 → 2024",
        "prompt": "Which bureaus' engagement, leadership trust and workload scores were already falling from 2022 to 2024, and did they lose more people in 2025–2026?",
    },
    {
        "label": "Why is this bureau an outlier?",
        "prompt": "How far is the Census Bureau's voluntary quit rate from the average bureau, and how does its workforce differ?",
    },
    {
        "label": "Is there a workload tipping point?",
        "prompt": "Is there a workload score below which voluntary attrition is higher? Compare bureau quartiles.",
    },
    {
        "label": "AI automation vs. augmentation",
        "prompt": "Which functions have the highest AI task automation share versus augmentation share, and how do their attrition and hiring compare?",
    },
    {
        "label": "How far can we trust the factor model?",
        "prompt": "How well does the factor model predict attrition for bureaus it hasn't seen?",
    },
    {
        "label": "AI task exposure & pay by function",
        "prompt": "Compare observed AI task exposure, role complexity, and median pay across the 12 major functions.",
    },
    {
        "label": "Manager span of control & restructuring",
        "prompt": "Show how manager span of control and headcount shifted across departments from August 2025 to September 2026.",
    },
    {
        "label": "Test governance & pay access",
        "prompt": "Compare median pay and attrition across Commerce bureaus like USPTO, NOAA, NIST, and Census.",
    },
]


def get_playbook_for_driver(driver_key: str) -> list[str]:
    return DRIVER_PLAYBOOKS.get(driver_key, [])


def get_relevant_caveats(
    datasets: list[str] | None = None,
    departments: list[str] | None = None,
    include_suppression: bool = True,
) -> list[str]:
    out: list[str] = []
    ds_lower = " ".join(datasets or []).lower()
    depts = set(departments or [])
    if "separation" in ds_lower or "drp" in ds_lower or "opm" in ds_lower:
        out.append(DATA_CAVEATS["drp_accounting"])
    if not depts or ("DOD" in depts) or ("HS" in depts):
        if "pay" in ds_lower or "comp" in ds_lower:
            out.append(DATA_CAVEATS["dod_dhs_pay_redaction"])
    if "payroll_impact" in ds_lower:
        out.append(DATA_CAVEATS["drp_payroll_caveat"])
    if "fevs" in ds_lower or "driver" in ds_lower:
        out.append(DATA_CAVEATS["fevs_2024_final_baseline"])
    if "momentum" in ds_lower or "2022" in ds_lower:
        out.append(DATA_CAVEATS["fevs_momentum_2022_2024"])
    if "driver" in ds_lower or "diagnos" in ds_lower or "threshold" in ds_lower:
        out.append(DATA_CAVEATS["model_validation_honesty"])
    if "diagnos" in ds_lower or "threshold" in ds_lower or "outlier" in ds_lower:
        out.append(DATA_CAVEATS["bureau_diagnostics_association"])
    if "automation" in ds_lower or "augmentation" in ds_lower:
        out.append(DATA_CAVEATS["ai_automation_vs_augmentation"])
    if "o*net" in ds_lower or "onet" in ds_lower or "anthropic" in ds_lower or "ai" in ds_lower:
        out.append(DATA_CAVEATS["soc_crosswalk_precision"])
    if include_suppression:
        out.append(DATA_CAVEATS["small_cell_suppression"])
    return out


def lookup_metric(query: str) -> list[dict[str, Any]]:
    q = query.lower().strip()
    hits: list[dict[str, Any]] = []
    for cat in METRIC_CATALOG:
        for m in cat["metrics"]:
            hay = f"{cat['name']} {m['name']} {m['id']} {m['definition']} {m['source']}".lower()
            if not q or any(tok in hay for tok in q.split() if len(tok) > 2):
                hits.append({**m, "category": cat["name"]})
    return hits[:10]


PROMPT_LIBRARY: list[dict[str, Any]] = [
    {
        "id": "basics",
        "label": "Basics",
        "prompts": [
            {"title": "Workforce overview", "prompt": "How many total federal employees are in this dataset, and how did headcount shift across all departments?"},
            {"title": "Largest bureaus", "prompt": "Which 10 federal bureaus have the largest active workforce, and how did each change since August 2025?"},
            {"title": "Major function footprint", "prompt": "Break down the active workforce across the 12 major functions in a table."},
            {"title": "Executive briefing", "prompt": "Give me a quick 3-bullet executive summary of the biggest workforce shifts across all departments."},
        ],
    },
    {
        "id": "attrition_retention",
        "label": "Attrition",
        "prompts": [
            {"title": "DRP vs. regular quits", "prompt": "Compare Deferred Resignation take-up versus regular voluntary quits across all departments."},
            {"title": "Monthly attrition trend", "prompt": "Chart the 12-month monthly separation rate trend comparing Defense and Treasury."},
            {"title": "Exit channel breakdown", "prompt": "Break down separations by reason (DRP, regular quits, retirements, and involuntary/RIF) across departments."},
            {"title": "How Census stands out", "prompt": "Diagnose how the Census Bureau stands out on core voluntary attrition and how its workforce differs from the average bureau."},
        ],
    },
    {
        "id": "hiring_mobility",
        "label": "Hiring",
        "prompts": [
            {"title": "Hiring backfill ratios", "prompt": "Which departments and major functions are backfilling departures versus letting headcount shrink?"},
            {"title": "Early-career hiring", "prompt": "Compare hiring rates and early-career Pathways hiring share across all departments."},
            {"title": "Monthly hiring vs. exits", "prompt": "Chart monthly hiring against total separations over the past 12 months."},
            {"title": "Fastest-growing bureaus", "prompt": "Which bureaus had positive net headcount growth from August 2025 to September 2026?"},
        ],
    },
    {
        "id": "org_structure",
        "label": "Structure",
        "prompts": [
            {"title": "Manager span of control", "prompt": "Show how manager span of control shifted across departments from August 2025 to September 2026."},
            {"title": "STEM vs. non-STEM mix", "prompt": "Break down active headcount by STEM versus non-STEM across all departments."},
            {"title": "Seniority & grade bands", "prompt": "Compare senior-band (GS-14/15 and SES) share and average tenure across major functions."},
            {"title": "Retirement risk pockets", "prompt": "Which bureaus and functions carry the highest estimated retirement-risk share (age 55+ or 20+ years of service)?"},
        ],
    },
    {
        "id": "compensation_progression",
        "label": "Pay",
        "prompts": [
            {"title": "DRP buyout payroll impact", "prompt": "How much annualized payroll left through Deferred Resignation (DRP) buyouts across departments, and how does exiting pay compare to new hires?"},
            {"title": "Active payroll shift", "prompt": "How did total reported active payroll change across departments from August 2025 to September 2026?"},
            {"title": "Pay across Commerce bureaus", "prompt": "Compare median pay, 90th percentile pay, and P90/P25 spread across Commerce bureaus like USPTO, NOAA, NIST, and Census."},
            {"title": "Pay by major function", "prompt": "Compare median annual pay across the 12 major functions (noting departments with public pay reporting)."},
            {"title": "Supervisor pay premium", "prompt": "Where is the pay gap between supervisors and individual contributors widest?"},
            {"title": "Pay by education & tenure", "prompt": "Compare median reported pay across education tiers and tenure bands."},
        ],
    },
    {
        "id": "skills_ai",
        "label": "Skills & AI",
        "prompts": [
            {"title": "AI exposure by function", "prompt": "Compare observed AI task exposure and automation versus augmentation share across the 12 major functions."},
            {"title": "Automated vs. augmented IT tasks", "prompt": "Which AI-exposed tasks in Data, Math & IT are mostly automated versus mostly augmented?"},
            {"title": "AI exposure & attrition", "prompt": "Are high-AI-exposure roles seeing different voluntary quit, DRP, or hiring rates than low-exposure roles?"},
            {"title": "Highest complexity roles", "prompt": "Which major functions combine the highest O*NET role complexity with the highest AI task exposure?"},
        ],
    },
    {
        "id": "engagement_culture",
        "label": "Engagement",
        "prompts": [
            {"title": "3-year engagement trends", "prompt": "Chart how Employee Engagement Index scores moved from 2022 to 2024 across all departments."},
            {"title": "Leadership trust vs. attrition", "prompt": "Plot 2024 leadership trust against 2025–2026 core voluntary attrition across all 86 matched bureaus."},
            {"title": "Do surveys predict quits?", "prompt": "Do 2024 survey scores and workforce traits predict voluntary quits at bureaus the model has not seen?"},
            {"title": "Workload tipping point check", "prompt": "Do workload sustainability scores show a tipping point for voluntary attrition across bureau quartiles?"},
        ],
    },
    {
        "id": "org_change_drivers",
        "label": "Org Change",
        "prompts": [
            {"title": "Hardest-hit bureaus", "prompt": "Rank the federal bureaus with the highest overall restructuring impact, including DRP, RIF, and backfill ratios."},
            {"title": "STEM & senior talent drain", "prompt": "Which bureaus lost a disproportionate share of STEM or senior-band employees relative to their overall exits?"},
            {"title": "Do surveys predict DRP take-up?", "prompt": "Do 2024 survey scores and workforce traits predict which bureaus had higher Deferred Resignation take-up?"},
            {"title": "Pre-2025 climate momentum", "prompt": "Which departments were already losing engagement or leadership trust between 2022 and 2024 before restructuring hit?"},
        ],
    },
]

FILTER_OPTIONS: dict[str, Any] = {
    "windows": filter_window_options(),
    "workforce_cuts": filter_workforce_cut_options(),
}


GLOSSARY_AND_FORMULAS: dict[str, dict[str, str]] = {
    "headcount_change": {
        "term": "Active Headcount & Net Change",
        "meaning": "Total active civilian employees on federal payroll in the ending snapshot (September 2026) compared to the starting snapshot (August 2025 for the full 13-month window).",
        "formula": "Net Change (%) = (Ending Employees − Starting Employees) ÷ Starting Employees × 100. This compares two month-end head counts, so it does not equal recorded hires minus recorded exits.",
    },
    "drp": {
        "term": "Deferred Resignation Program (DRP)",
        "meaning": "The 2025 federal voluntary buyout program ('Fork in the Road') allowing employees to resign while remaining on paid administrative leave through their separation date. Tracked separately from regular quits so restructuring buyouts are not confused with normal turnover.",
        "formula": "DRP Take-Up Rate (%) = DRP Exits ÷ Average Headcount × 100",
    },
    "core_voluntary_quits": {
        "term": "Core Voluntary Quits (Attrition)",
        "meaning": "Standard employee-initiated resignations, explicitly excluding Deferred Resignation (DRP) buyouts, retirements, transfers, and involuntary layoffs (RIFs).",
        "formula": "Core Voluntary Quit Rate (%) = Non-DRP Voluntary Quits ÷ Average Headcount × 100",
    },
    "hiring_backfill": {
        "term": "Hiring Rate & Backfill Ratio",
        "meaning": "Measures how fast an organization is bringing in new hires compared to total departures. A backfill ratio of 1.0x means 1 recorded hire for every 1 recorded exit. It does not predict the headcount change, which comes from a separate OPM file.",
        "formula": "Backfill Ratio = New Hires ÷ Total Separations | Hiring Rate (%) = New Hires ÷ Average Headcount × 100",
    },
    "span_of_control": {
        "term": "Manager Span of Control",
        "meaning": "Average number of individual contributors (non-supervisors) per manager or supervisor in active headcount.",
        "formula": "Span of Control = Individual Contributors ÷ (Supervisors + Managers + Executives)",
    },
    "ai_exposure": {
        "term": "Observed AI Task Exposure",
        "meaning": "Real-world share of an occupation's work tasks observed being performed with AI in the Anthropic Economic Index (Dec 2026), mapped to federal jobs through O*NET 31.1 and the official EEOC occupation crosswalk.",
        "formula": "AI Exposure (%) = Headcount-weighted average of occupation-level observed AI task exposure (0–100%)",
    },
    "ai_automation_augmentation": {
        "term": "Automation vs. Augmentation Share",
        "meaning": "Among tasks where AI is used, Automation means AI completing a task directly with minimal human back-and-forth, while Augmentation means AI assisting a human who iterates, validates, or learns.",
        "formula": "Automation Share (%) = Automated AI Usage ÷ Total Observed AI Usage × 100 (Augmentation = 100% − Automation)",
    },
    "pay_benchmarks": {
        "term": "Reported Annual Pay Benchmarks",
        "meaning": "Distribution of annualized base + locality pay (25th percentile, median, 75th, and 90th percentile) across employees with publicly reported pay. OPM redacts public salary records for 100% of Defense civilians and ~77% of Homeland Security staff.",
        "formula": "Median = 50th percentile of reported annual pay | P90/P25 Spread = 90th Percentile Pay ÷ 25th Percentile Pay",
    },
    "payroll_impact": {
        "term": "DRP & Workforce Payroll Impact (Reported Base Pay)",
        "meaning": "Annualized base + locality salary leaving via Deferred Resignation (DRP) buyouts and all separations compared against incoming new-hire annualized pay and snapshot-to-snapshot active payroll. Covers non-redacted OPM salaries only (excludes benefits and short-term DRP administrative-leave payout costs).",
        "formula": "DRP Reported Payroll ($M) = Sum of annual_pay across non-redacted DRP exits ÷ 1,000,000 | Net Payroll Flow = Exiting Payroll − New-Hire Payroll",
    },
    "fevs_climate": {
        "term": "Employee Engagement & Climate (OPM FEVS)",
        "meaning": "Official survey-weighted percent-positive scores from the 2022–2024 Federal Employee Viewpoint Survey across 86 matched federal bureaus (engagement, leadership trust, supervisor effectiveness, workload, pay satisfaction, and leave intent).",
        "formula": "Score (% Positive) = Survey-weighted (POSTWT) share of respondents answering 'Agree' or 'Strongly Agree'",
    },
    "driver_model": {
        "term": "Factor Model and Held-Out Fit",
        "meaning": "A ridge regression across up to 86 bureaus comparing 2024 survey scores and workforce traits with later exits. Each data point is a bureau, so it says nothing about which people quit. It is judged on bureaus it has not seen, and factors are listed only when it beats guessing the average there.",
        "formula": "Cross-validated R² = 1 − (squared error on held-out bureaus ÷ squared error from guessing the average). Zero or below means no better than the average | r = correlation across bureaus, one score at a time, with a 95% range from resampling them",
    },
    "small_cell_suppression": {
        "term": "Values Hidden to Protect Small Groups",
        "meaning": "Any count, rate or pay figure that rests on 1 to 4 people is hidden, along with a second cell when only one is hidden, so it cannot be recovered by subtracting from a total in the same answer. A hidden cell is therefore not always a small one, and the app does not say which is which.",
        "formula": "Hidden = any value resting on 1 to 4 people, plus a second value whenever only one would be hidden",
    },
}


def get_formulas_for_turn(
    tools_called: list[str],
    text: str,
    cells_suppressed: int = 0,
    *,
    base_label: str | None = None,
    end_label: str | None = None,
    window_label: str | None = None,
) -> list[dict[str, str]]:
    """Select the relevant plain-English formulas and term definitions for one answer."""
    keys: list[str] = []
    tset = set(tools_called or [])
    low = (text or "").lower()

    if "query_workforce_summary" in tset or "query_monthly_trend" in tset or "query_workforce_cut" in tset:
        if any(w in low for w in ("headcount", "employee", "shift", "net ", "shrink", "grew", "decrease", "gain", "change")):
            keys.append("headcount_change")
        if any(w in low for w in ("drp", "deferred resignation", "buyout")):
            keys.append("drp")
        if any(w in low for w in ("quit", "voluntary", "attrition", "separation")):
            keys.append("core_voluntary_quits")
        if any(w in low for w in ("hire", "hiring", "backfill")):
            keys.append("hiring_backfill")
        if any(w in low for w in ("span", "supervisor", "manager")):
            keys.append("span_of_control")
    if "query_skills_ai" in tset or "query_ai_tasks" in tset or "ai exposure" in low or "automation" in low:
        keys.append("ai_exposure")
        if any(w in low for w in ("automation", "augmentation", "automate", "augment")):
            keys.append("ai_automation_augmentation")
    if "query_payroll_impact" in tset or any(w in low for w in ("payroll", "cost saving", "save", "buyout cost", "budget")):
        keys.append("payroll_impact")
    if "query_pay_analysis" in tset or "median pay" in low or "salary" in low:
        keys.append("pay_benchmarks")
    if "query_fevs_climate" in tset or "query_fevs_history" in tset or "fevs" in low or "engagement" in low:
        keys.append("fevs_climate")
    if any(t in tset for t in ("run_driver_attribution", "run_bureau_diagnostic", "run_threshold_analysis", "query_bureau_scatter")):
        keys.append("driver_model")
        if "fevs_climate" not in keys:
            keys.append("fevs_climate")
    if "query_restructuring_impact" in tset:
        for k in ("drp", "core_voluntary_quits", "hiring_backfill"):
            if k not in keys:
                keys.append(k)
    if "run_governed_sql" in tset and not keys:
        keys.append("headcount_change")
    if cells_suppressed > 0 or "suppressed" in low:
        keys.append("small_cell_suppression")
    if not keys:
        keys.append("headcount_change")

    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for k in keys:
        if k not in seen and k in GLOSSARY_AND_FORMULAS:
            seen.add(k)
            entry = dict(GLOSSARY_AND_FORMULAS[k])
            if k == "headcount_change" and base_label and end_label:
                win_bit = f" for {window_label}" if window_label else ""
                entry["meaning"] = (
                    f"Total active civilian employees on federal payroll in the ending snapshot ({end_label}) "
                    f"compared to the starting baseline snapshot ({base_label}){win_bit}."
                )
            out.append(entry)
    return out


def get_catalog_payload() -> dict[str, Any]:
    return {
        "categories": METRIC_CATALOG,
        "functions": list(MAJOR_FUNCTIONS),
        "departments": [{"code": k, **v} for k, v in DEPARTMENTS_META.items()],
        "caveats": DATA_CAVEATS,
        "suggested_prompts": SUGGESTED_PROMPTS,
        "prompt_library": PROMPT_LIBRARY,
        "filter_options": FILTER_OPTIONS,
        **registry_catalog_metadata(),
    }
