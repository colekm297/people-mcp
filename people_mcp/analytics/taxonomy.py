"""Canonical workforce taxonomy, 12 executive functions, and official crosswalks.

Maps all 60 OPM occupational groups into 12 clean executive Major Functions,
links OPM FEVS 2024 sub-agency codes (`level1`) to OPM EHRI `sub_agency_code`s,
and provides standardized SQL classification expressions for non-sensitive cuts.
"""
from __future__ import annotations

# The departments this app loads: seven cabinet departments, and NASA since December 24, 2026.
# Parameterized in build_db.py so scaling to all 123 departments is a single flag.
DEFAULT_DEPARTMENTS: tuple[str, ...] = ("DOD", "HS", "TR", "HE", "AG", "CM", "DL", "NN")

DEPARTMENT_LABELS: dict[str, str] = {
    "DOD": "Department of Defense",
    "HS": "Department of Homeland Security",
    "TR": "Department of the Treasury",
    "HE": "Department of Health and Human Services",
    "AG": "Department of Agriculture",
    "CM": "Department of Commerce",
    "DL": "Department of Labor",
    "NN": "National Aeronautics and Space Administration",
}

# Maps OPM department_code to FEVS agency code(s)
DEPARTMENT_TO_FEVS_AGENCIES: dict[str, tuple[str, ...]] = {
    "DOD": ("AR", "NV", "AF", "DD"),
    "HS": ("HS",),
    "TR": ("TR",),
    "HE": ("HE",),
    "AG": ("AG",),
    "CM": ("CM",),
    "DL": ("DL",),
}

FEVS_AGENCY_TO_DEPARTMENT: dict[str, str] = {
    fevs_ag: dept
    for dept, fevs_ags in DEPARTMENT_TO_FEVS_AGENCIES.items()
    for fevs_ag in fevs_ags
}

# 12 Clean Executive Major Functions rolling up all 60 OPM occupational groups.
MAJOR_FUNCTIONS: tuple[str, ...] = (
    "Healthcare & Clinical",
    "Science & Research",
    "Engineering & Architecture",
    "Data, Math & Information Technology",
    "Legal, Regulatory & Compliance",
    "Safety, Security & Law Enforcement",
    "Finance, Accounting & Economics",
    "General Operations & Administration",
    "Human Resources & Talent",
    "Supply Chain, Logistics & Transportation",
    "Communications, Education & Public Affairs",
    "Facilities, Maintenance & Skilled Trades",
)

# Exhaustive mapping from OPM 2-digit occupational_group_code -> Executive Major Function.
OCCUPATIONAL_GROUP_TO_FUNCTION: dict[str, str] = {
    # 1. Healthcare & Clinical
    "06": "Healthcare & Clinical",
    "07": "Healthcare & Clinical",
    # 2. Science & Research
    "01": "Science & Research",
    "04": "Science & Research",
    "13": "Science & Research",
    # 3. Engineering & Architecture
    "08": "Engineering & Architecture",
    # 4. Data, Math & Information Technology
    "15": "Data, Math & Information Technology",
    "22": "Data, Math & Information Technology",
    # 5. Legal, Regulatory & Compliance
    "09": "Legal, Regulatory & Compliance",
    "12": "Legal, Regulatory & Compliance",
    "19": "Legal, Regulatory & Compliance",
    # 6. Safety, Security & Law Enforcement
    "18": "Safety, Security & Law Enforcement",
    # 7. Finance, Accounting & Economics
    "05": "Finance, Accounting & Economics",
    "11": "Finance, Accounting & Economics",
    # 8. General Operations & Administration
    "00": "General Operations & Administration",
    "03": "General Operations & Administration",
    # 9. Human Resources & Talent
    "02": "Human Resources & Talent",
    # 10. Supply Chain, Logistics & Transportation
    "20": "Supply Chain, Logistics & Transportation",
    "21": "Supply Chain, Logistics & Transportation",
    "57": "Supply Chain, Logistics & Transportation",
    "69": "Supply Chain, Logistics & Transportation",
    "70": "Supply Chain, Logistics & Transportation",
    "99": "Supply Chain, Logistics & Transportation",
    # 11. Communications, Education & Public Affairs
    "10": "Communications, Education & Public Affairs",
    "14": "Communications, Education & Public Affairs",
    "17": "Communications, Education & Public Affairs",
    "39": "Communications, Education & Public Affairs",
    "44": "Communications, Education & Public Affairs",
    # 12. Facilities, Maintenance & Skilled Trades (Federal Wage System & facilities)
    "16": "Facilities, Maintenance & Skilled Trades",
    "25": "Facilities, Maintenance & Skilled Trades",
    "26": "Facilities, Maintenance & Skilled Trades",
    "28": "Facilities, Maintenance & Skilled Trades",
    "31": "Facilities, Maintenance & Skilled Trades",
    "33": "Facilities, Maintenance & Skilled Trades",
    "34": "Facilities, Maintenance & Skilled Trades",
    "35": "Facilities, Maintenance & Skilled Trades",
    "36": "Facilities, Maintenance & Skilled Trades",
    "37": "Facilities, Maintenance & Skilled Trades",
    "38": "Facilities, Maintenance & Skilled Trades",
    "40": "Facilities, Maintenance & Skilled Trades",
    "41": "Facilities, Maintenance & Skilled Trades",
    "42": "Facilities, Maintenance & Skilled Trades",
    "43": "Facilities, Maintenance & Skilled Trades",
    "46": "Facilities, Maintenance & Skilled Trades",
    "47": "Facilities, Maintenance & Skilled Trades",
    "48": "Facilities, Maintenance & Skilled Trades",
    "50": "Facilities, Maintenance & Skilled Trades",
    "52": "Facilities, Maintenance & Skilled Trades",
    "53": "Facilities, Maintenance & Skilled Trades",
    "54": "Facilities, Maintenance & Skilled Trades",
    "58": "Facilities, Maintenance & Skilled Trades",
    "65": "Facilities, Maintenance & Skilled Trades",
    "66": "Facilities, Maintenance & Skilled Trades",
    "73": "Facilities, Maintenance & Skilled Trades",
    "74": "Facilities, Maintenance & Skilled Trades",
    "76": "Facilities, Maintenance & Skilled Trades",
    "82": "Facilities, Maintenance & Skilled Trades",
    "86": "Facilities, Maintenance & Skilled Trades",
    "88": "Facilities, Maintenance & Skilled Trades",
}

# Series-level overrides inside Group 00 (Miscellaneous) that clearly belong in
# Safety, Security & Law Enforcement (e.g., Police, Firefighters, Security Guards, Corrections).
SERIES_FUNCTION_OVERRIDES: dict[str, str] = {
    "0006": "Safety, Security & Law Enforcement",
    "0007": "Safety, Security & Law Enforcement",
    "0017": "Safety, Security & Law Enforcement",
    "0018": "Safety, Security & Law Enforcement",
    "0019": "Safety, Security & Law Enforcement",
    "0080": "Safety, Security & Law Enforcement",
    "0081": "Safety, Security & Law Enforcement",
    "0082": "Safety, Security & Law Enforcement",
    "0083": "Safety, Security & Law Enforcement",
    "0084": "Safety, Security & Law Enforcement",
    "0085": "Safety, Security & Law Enforcement",
    "0086": "Safety, Security & Law Enforcement",
    "0089": "Safety, Security & Law Enforcement",
    "0090": "Safety, Security & Law Enforcement",
    "0456": "Safety, Security & Law Enforcement",  # Wildland Fire Management
}

# Verified 1-to-1 crosswalk from OPM EHRI sub_agency_code -> FEVS 2024 level1 code.
# Verified directly against 2024_OPM_FEVS_PRDF_Codebook.xlsx (Sheet 4: LEVEL1 Variable)
# and OPM September 2026 employment parquet agency_subelement_code values.
OPM_SUBAGENCY_TO_FEVS_LEVEL1: dict[str, str] = {
    # --- Department of Commerce (CM) ---
    "CM63": "CM03",  # U.S. Census Bureau
    "CM55": "CM06",  # International Trade Administration
    "CM57": "CM08",  # National Institute of Standards and Technology (NIST)
    "CM54": "CM09",  # National Oceanic and Atmospheric Administration (NOAA)
    "CM56": "CM14",  # U.S. Patent and Trademark Office (USPTO)
    # --- Department of Labor (DL) ---
    "DLLS": "DL03",  # Bureau of Labor Statistics
    "DLMS": "DL04",  # Mine Safety and Health Administration
    "DLSH": "DL06",  # Occupational Safety and Health Administration (OSHA)
    # --- Department of the Treasury (TR) ---
    "TR91": "TR91",  # Departmental Offices
    "TR93": "TR93",  # Internal Revenue Service (IRS)
    "TRAJ": "TRAJ",  # Office of the Comptroller of the Currency
    "TRFD": "TRFD",  # Bureau of the Fiscal Service
    # --- Department of Health and Human Services (HE) ---
    "HE90": "HE02",  # Administration for Children and Families
    "HE39": "HE04",  # Centers for Disease Control and Prevention (CDC)
    "HE70": "HE05",  # Centers for Medicare & Medicaid Services (CMS)
    "HE36": "HE06",  # Food and Drug Administration (FDA)
    "HE34": "HE07",  # Health Resources and Services Administration
    "HE37": "HE08",  # Indian Health Service
    "HE38": "HE09",  # National Institutes of Health (NIH)
    "HE10": "HE10",  # Office of the Secretary of HHS
    "HE13": "HE12",  # Office of Inspector General
    # --- Department of Agriculture (AG) ---
    "AG37": "AG04",  # Food Safety and Inspection Service
    "AG11": "AG05",  # Forest Service
    "AG07": "AG09",  # Rural Development
    "AG03": "AG10",  # Agricultural Research Service -> Research, Education, and Economics
    "AG30": "AGFN",  # Food and Nutrition Service
    "AGFA": "AGFP",  # Farm Service Agency -> FPAC
    "AG16": "AGFP",  # Natural Resources Conservation Service -> FPAC
    "AG02": "AGMR",  # Agricultural Marketing Service -> Marketing & Regulatory Programs
    "AG34": "AGMR",  # Animal and Plant Health Inspection Service -> Marketing & Regulatory Programs
    # --- Department of Homeland Security (HS) ---
    "HSAB": "HS01",  # Citizenship and Immigration Services (USCIS)
    "HSBD": "HS02",  # Customs and Border Protection (CBP)
    "HSAC": "HS03",  # U.S. Coast Guard
    "HSCB": "HS04",  # Federal Emergency Management Agency (FEMA)
    "HSBB": "HS06",  # Immigration and Customs Enforcement (ICE)
    "HSAA": "HS09",  # DHS Headquarters -> Under Secretary for Management
    "HSAD": "HS12",  # U.S. Secret Service
    "HSBC": "HS14",  # Transportation Security Administration (TSA)
    "HSCA": "HSCI",  # Cybersecurity and Infrastructure Security Agency (CISA)
    # --- Department of Defense: Army (AR) ---
    "AR2A": "AR2A",  # Army Cyber Command
    "ARAE": "ARAE",  # U.S. Army Acquisition Support Center
    "ARAT": "ARAT",  # U.S. Army Test and Evaluation Command
    "ARCE": "ARCE",  # U.S. Army Corps of Engineers
    "ARCH": "ARCH",  # Civilian Human Resources Agency
    "ARHR": "ARHR",  # U.S. Army Reserve Command
    "ART2": "ARTC",  # Army Transformation & Training Command (successor to TRADOC)
    "ARX7": "ARX2",  # TACOM (under Army Materiel Command)
    "ARX6": "ARX2",  # AMCOM (under Army Materiel Command)
    "ARX8": "ARX2",  # CECOM (under Army Materiel Command)
    "ARXC": "ARX2",  # ASC (under Army Materiel Command)
    "ARXD": "ARX2",  # ACC (under Army Materiel Command)
    "ARXQ": "ARX2",  # JMC (under Army Materiel Command)
    "ARXA": "ARX2",  # IMCOM (under Army Materiel Command)
    # --- Department of Defense: Navy (NV) ---
    "NV12": "NV12",  # Secretary of the Navy Offices / DALO
    "NV19": "NV19",  # Naval Air Systems Command
    "NV23": "NV23",  # Naval Supply Systems Command
    "NV24": "NV24",  # Naval Sea Systems Command
    "NV25": "NV25",  # Naval Facilities Engineering Systems Command
    "NV27": "NV27",  # U.S. Marine Corps (FEVS NV27)
    "NV39": "NV39",  # Naval Information Warfare Systems Command
    "NV52": "NV52",  # Commander, Navy Installations Command
    "NV60": "NV60",  # U.S. Fleet Forces Command
    "NV70": "NV70",  # U.S. Pacific Fleet Command
    "NV22": "NVMP",  # Bureau of Naval Personnel -> BUPERS_NETC
    "NV76": "NVMP",  # Naval Education and Training Command -> BUPERS_NETC
    # --- Department of Defense: Air Force (AF) ---
    "AF0J": "AF0J",  # Air Education and Training Command
    "AF0M": "AF0M",  # Air Force Reserve Command
    "AF1C": "AF1C",  # Air Combat Command
    "AF1L": "AF1L",  # Air Mobility Command
    "AF1M": "AF1M",  # Air Force Materiel Command
    "AF4G": "AF4G",  # U.S. Space Force
    "AFGS": "AFGS",  # Air Force Global Strike Command
    # --- Department of Defense: Defense-Wide (DD) ---
    "DD01": "DD01",  # Office of the Secretary of Defense / WHS
    "DD21": "DD01",  # Washington Headquarters Services
    "DD04": "DD04",  # Defense Information Systems Agency (DISA)
    "DD07": "DD07",  # Defense Logistics Agency (DLA)
    "DD10": "DD10",  # Defense Contract Audit Agency
    "DD12": "DD12",  # Defense Counterintelligence and Security Agency
    "DD16": "DD16",  # DoD Education Activity
    "DD26": "DD26",  # DoD Office of Inspector General
    "DD27": "DD27",  # Missile Defense Agency
    "DD34": "DD34",  # Defense Commissary Agency
    "DD35": "DD35",  # Defense Finance and Accounting Service (DFAS)
    "DD60": "DD60",  # Defense Health Agency (DHA)
    "DD83": "DD60",  # Military Treatment Facilities under DHA
    "DD63": "DD63",  # Defense Contract Management Agency
}

# Post-Feb-2022 OPM occupational series added after the EEOC MD-715 Feb 2022 crosswalk.
POST_2022_OPM_SERIES_SOC: dict[str, tuple[str, str]] = {
    "1560": ("15-2051", "Data Scientists"),
    "0456": ("33-2011", "Firefighters"),
}


def major_function_sql(group_col: str = "occupational_group_code", series_col: str = "occupational_series_code") -> str:
    """Return deterministic SQL CASE mapping OPM series/group codes -> 12 Major Functions."""
    lines = ["CASE"]
    for series, fn in sorted(SERIES_FUNCTION_OVERRIDES.items()):
        lines.append(f"  WHEN lpad(trim({series_col}), 4, '0') = '{series}' THEN '{fn}'")
    for grp, fn in sorted(OCCUPATIONAL_GROUP_TO_FUNCTION.items()):
        lines.append(f"  WHEN lpad(trim({group_col}), 2, '0') = '{grp}' THEN '{fn}'")
    lines.append("  ELSE 'General Operations & Administration'")
    lines.append("END")
    return "\n".join(lines)


SENIORITY_TIER_SQL = """
CASE
  WHEN pay_plan_code IN ('ES', 'EX', 'SL', 'ST', 'AL', 'EF', 'EI') THEN 'Executive (SES / Senior Level)'
  WHEN pay_plan_code IN ('GS', 'GG', 'GM', 'GL', 'GW', 'GP') AND try_cast(grade as integer) >= 14 THEN 'Senior (GS-14 / GS-15)'
  WHEN pay_plan_code IN ('GS', 'GG', 'GM', 'GL', 'GW', 'GP') AND try_cast(grade as integer) IN (12, 13) THEN 'Mid-Senior (GS-12 / GS-13)'
  WHEN pay_plan_code IN ('GS', 'GG', 'GM', 'GL', 'GW', 'GP') AND try_cast(grade as integer) BETWEEN 9 AND 11 THEN 'Mid-Level (GS-9 to GS-11)'
  WHEN pay_plan_code IN ('GS', 'GG', 'GM', 'GL', 'GW', 'GP') AND try_cast(grade as integer) BETWEEN 1 AND 8 THEN 'Early Career (GS-1 to GS-8)'
  WHEN pay_plan_code IN ('WG', 'WL', 'WS', 'WD', 'WN') THEN 'Federal Wage System'
  ELSE 'Specialized / Banded Pay Plan'
END
""".strip()

SUPERVISORY_TIER_SQL = """
CASE
  WHEN pay_plan_code IN ('ES', 'EX', 'SL', 'ST') THEN 'Senior Executive'
  WHEN supervisory_status_code IN ('2', '4', '5') THEN 'Manager / Supervisor'
  WHEN supervisory_status_code IN ('6', '7') THEN 'Team Leader'
  ELSE 'Individual Contributor'
END
""".strip()

TENURE_BAND_SQL = """
CASE
  WHEN service_years IS NULL THEN 'Unknown'
  WHEN service_years < 1 THEN 'Under 1 yr'
  WHEN service_years < 3 THEN '1-3 yrs'
  WHEN service_years < 5 THEN '3-5 yrs'
  WHEN service_years < 10 THEN '5-10 yrs'
  WHEN service_years < 20 THEN '10-20 yrs'
  ELSE '20+ yrs'
END
""".strip()

WORK_SCHEDULE_GROUP_SQL = """
CASE
  WHEN work_schedule_code = 'F' THEN 'Full-Time'
  WHEN work_schedule_code IN ('P', 'S') THEN 'Part-Time'
  WHEN work_schedule_code IN ('G', 'Q', 'J', 'T', 'I') THEN 'Seasonal / Intermittent'
  ELSE 'Other'
END
""".strip()

APPOINTMENT_STABILITY_SQL = """
CASE
  WHEN appointment_type_code IN ('10', '15', '30', '32', '35', '36', '38', '50', '55', '67') THEN 'Permanent'
  WHEN appointment_type_code IN ('20', '40', '42', '44', '45', '46', '48', '60', '68') THEN 'Term / Non-Permanent'
  ELSE 'Other / Unspecified'
END
""".strip()

RETIREMENT_RISK_SQL = """
(age_bracket IN ('55-59', '60-64', '65 OR MORE') OR COALESCE(service_years, 0) >= 20)
""".strip()

SEPARATION_BUCKET_SQL = """
CASE
  WHEN drp_indicator = 'Y' THEN 'Deferred Resignation (DRP)'
  WHEN separation_category_code = 'SC' THEN 'Core Voluntary Quit'
  WHEN separation_category_code IN ('SD', 'SE', 'SG') THEN 'Core Retirement'
  WHEN separation_category_code IN ('SH', 'SJ') THEN 'Involuntary / RIF'
  WHEN separation_category_code IN ('SA', 'SB') THEN 'Transfer Out'
  ELSE 'Other Separation'
END
""".strip()

ACCESSION_BUCKET_SQL = """
CASE
  WHEN accession_category_code = 'AC' THEN 'Competitive New Hire'
  WHEN accession_category_code = 'AD' THEN 'Excepted New Hire'
  WHEN accession_category_code = 'AE' THEN 'Senior Executive Hire'
  WHEN accession_category_code IN ('AA', 'AB') THEN 'Transfer In'
  ELSE 'Other Accession'
END
""".strip()
