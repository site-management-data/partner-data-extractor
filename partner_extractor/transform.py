from __future__ import annotations

from typing import Mapping

import pandas as pd

from .config import Settings


# Explicit Site List allow-list, in the original workbook column order.
# Retain legacy SADD labels as requested; source labels differ at age 60.
SITE_COLUMN_MAPPING = {
    'Site ID': 'Site ID',
    'Site Name': 'Site Name',
    'Url': 'Url',
    'Governorate': 'region_1_name',
    'Region Information/First Level Region ID': 'region_1_id',
    'Neighborhood': 'region_2_name',
    'Region Information/Second Level Region ID': 'region_2_id',
    'Managing Agency': 'site_type',
    'Site Status': 'site_status',
    'Site Name (ar)': 'site_name_arb',
    'Implementing Partner': 'site_agency',
    'Site demographics/Number of MALES of age between 0 - 5 years': 'm_0_5',
    'Site demographics/Number of FEMALES of age between 0 - 5 years': 'f_0_5',
    'Site demographics/Number of MALES of age between 6 - 17 years': 'm_6_17',
    'Site demographics/Number of FEMALES of age between 6 - 17 years': 'f_6_17',
    'Site demographics/Number of MALES of age between 18 - 60 years': 'm_18_59',
    'Site demographics/Number of FEMALES of age between 18 - 60 years': 'f_18_59',
    'Site demographics/Number of MALES of age above 60 years': 'm_60',
    'Site demographics/Number of FEMALES of age above 60 years': 'f_60',
    'Site demographics/total_population': 'population',
    'Site demographics/Please review the below information/Estimated number of households currently accommodated in the site (total population divided by 5 is ${est_hh_existing})': 'household',
    'Displacement Type': 'site_typology',
    'Site Information/Location': 'Site Location',
}
ACTIVITY_COLUMNS_TO_REMOVE = [
    "Location",
    "Submission date (reformatted)",
    "money spent on IEC improvements",
    "voluntary project",
    "labour days paid through CFW",
]
ALERT_LOCATION_COLUMN = "Site Information/Location"

# Referrals use an allow-list so personally identifiable or sensitive fields
# cannot enter the partner extract merely because Zite adds a new column.
REFERRAL_SAFE_COLUMNS = [
    "Referral Type",
    "Site ID",
    "Site Name",
    "Case ID",
    "Url",
    "Submission Date",
    "Referral Date",
    "Last reviewed date",
    "Agency starting referral",
    "Cluster/Sector",
    "Category of Service",
    "Partner Agency",
    "Date of Resolution or Closure",
    "Service Delivered yet?",
    "Was Service Delivered",
    "Agency that resolved it",
    "Site Type",
    "Site Status",
    "Region Name",
]


def normalise_site_id(series: pd.Series) -> pd.Series:
    return series.astype("string").str.strip().str.upper()


def require_columns(df: pd.DataFrame, columns: list[str], dataset: str) -> None:
    missing = [column for column in columns if column not in df.columns]
    if missing:
        raise KeyError(f"{dataset} is missing required column(s): {', '.join(missing)}")


def _partner_match(series: pd.Series, partner_name: str) -> pd.Series:
    return (
        series.astype("string").str.strip().str.casefold()
        == partner_name.strip().casefold()
    )


def create_activity_summary(activities: pd.DataFrame) -> pd.DataFrame:
    if activities.empty:
        return pd.DataFrame(
            columns=[
                "Primary Activity",
                "Sub-Activity",
                "Number of Activities",
                "Achieved",
                "Direct Participants",
                "Indirect Beneficiaries",
                "Unique Sites",
            ]
        )

    activities = activities.copy()
    group_columns = [
        column
        for column in ["Primary Activity", "Sub-Activity"]
        if column in activities.columns
    ]
    if not group_columns:
        group_columns = ["Agency"]

    for column in ["Achieved", "total participants", "total indirect beneficiaries"]:
        if column in activities.columns:
            activities[column] = pd.to_numeric(activities[column], errors="coerce")

    aggregation: dict[str, tuple[str, str]] = {
        "Number of Activities": ("Site ID", "size"),
        "Unique Sites": ("Site ID", "nunique"),
    }
    if "Achieved" in activities.columns:
        aggregation["Achieved"] = ("Achieved", "sum")
    if "total participants" in activities.columns:
        aggregation["Direct Participants"] = ("total participants", "sum")
    if "total indirect beneficiaries" in activities.columns:
        aggregation["Indirect Beneficiaries"] = (
            "total indirect beneficiaries",
            "sum",
        )

    summary = (
        activities.groupby(group_columns, dropna=False)
        .agg(**aggregation)
        .reset_index()
    )

    ordered = group_columns + [
        column
        for column in [
            "Number of Activities",
            "Achieved",
            "Direct Participants",
            "Indirect Beneficiaries",
            "Unique Sites",
        ]
        if column in summary.columns
    ]
    return summary[ordered].sort_values(group_columns).reset_index(drop=True)


def standardise_dates(dataframe: pd.DataFrame) -> pd.DataFrame:
    """Convert date fields to real dates so Excel consistently shows YYYY-MM-DD."""
    dataframe = dataframe.copy()
    for column in dataframe.columns:
        name = str(column).strip().casefold()
        if "date" in name or name == "today":
            converted = pd.to_datetime(dataframe[column], errors="coerce")
            # Only replace the column when at least one actual date was recognised.
            if converted.notna().any():
                dataframe[column] = converted.dt.date
    return dataframe


def filter_partner_data(
    raw: Mapping[str, pd.DataFrame], settings: Settings
) -> dict[str, pd.DataFrame]:
    sites = raw["sites"].copy()
    # Normalise whitespace in API headers, including line breaks.
    sites.columns = [" ".join(str(column).split()) for column in sites.columns]
    if sites.columns.duplicated().any():
        raise ValueError("Site list contains duplicate column names after normalisation.")
    require_columns(sites, [*SITE_COLUMN_MAPPING, "Interview Date"], "Site list")
    sites["Site ID"] = normalise_site_id(sites["Site ID"])
    sites = sites[sites["Site ID"].notna() & sites["Site ID"].ne("")].copy()

    # Select the latest record before filtering by partner, so historical
    # partner assignments cannot bring a reassigned site into the extract.
    sites["_interview_date"] = pd.to_datetime(
        sites["Interview Date"], errors="coerce", format="mixed", utc=True
    )
    sites = sites.sort_values("_interview_date", kind="stable", na_position="first")
    sites = sites.drop_duplicates(subset=["Site ID"], keep="last")
    sites = sites[list(SITE_COLUMN_MAPPING)].rename(columns=SITE_COLUMN_MAPPING)

    # Inclusive rule: managing agency OR implementing partner.
    agency_match = _partner_match(sites["site_agency"], settings.partner_name)
    type_match = _partner_match(sites["site_type"], settings.partner_name)
    partner_sites = sites[agency_match | type_match].copy()
    site_ids = set(partner_sites["Site ID"].dropna())

    if not site_ids:
        raise ValueError(
            f"No sites found for {settings.partner_name!r} using Managing Agency or Implementing Partner."
        )

    activities = raw["activities"].copy()
    require_columns(
        activities,
        ["Site ID", settings.activity_partner_column],
        "Activity report",
    )
    activities["Site ID"] = normalise_site_id(activities["Site ID"])
    activities = activities[
        _partner_match(
            activities[settings.activity_partner_column], settings.partner_name
        )
    ].copy()
    activities = activities.drop(columns=ACTIVITY_COLUMNS_TO_REMOVE, errors="ignore")

    monitoring = raw["monitoring"].copy()
    require_columns(monitoring, ["Site ID", "today"], "Site monitoring")
    monitoring["Site ID"] = normalise_site_id(monitoring["Site ID"])
    monitoring["today"] = pd.to_datetime(monitoring["today"], errors="coerce")
    monitoring = monitoring[monitoring["Site ID"].isin(site_ids)].copy()
    monitoring = monitoring.sort_values(
        ["Site ID", "today"],
        ascending=[True, False],
        na_position="last",
    )
    latest_monitoring = monitoring.drop_duplicates(
        subset=["Site ID"], keep="first"
    ).reset_index(drop=True)

    contacts = raw["contacts"].copy()
    require_columns(contacts, ["Site ID"], "Contacts")
    contacts["Site ID"] = normalise_site_id(contacts["Site ID"])
    contacts = contacts[contacts["Site ID"].isin(site_ids)].copy()

    alerts = raw["alerts"].copy()
    if not alerts.empty:
        reporting_agency_column = "Agency_name"
        require_columns(alerts, ["Site ID", reporting_agency_column], "Site alerts")
        alerts["Site ID"] = normalise_site_id(alerts["Site ID"])

        # Include only alerts submitted by the partner.
        alerts = alerts[
            _partner_match(
                alerts[reporting_agency_column],
                settings.partner_name,
            )
        ].copy()

    # Location now comes directly from the Site List API.
    alerts = alerts.drop(columns=[ALERT_LOCATION_COLUMN], errors="ignore")

    referrals = raw.get("referrals", pd.DataFrame()).copy()

    if settings.include_referrals and not referrals.empty:
        referral_agency_column = "Agency starting referral"

        require_columns(
            referrals,
            ["Site ID", "Referral Type", referral_agency_column],
            "Referrals",
        )

        referrals["Site ID"] = normalise_site_id(referrals["Site ID"])

        # Include only referrals submitted by the partner.
        referrals = referrals[
            _partner_match(
                referrals[referral_agency_column],
                settings.partner_name,
            )
        ].copy()

        # Warn if approved columns are missing.
        missing_columns = [
            column for column in REFERRAL_SAFE_COLUMNS
            if column not in referrals.columns
        ]

        if missing_columns:
            print(
                "WARNING: Approved referral columns missing from API: "
                + ", ".join(missing_columns)
            )

        # Keep only approved operational fields.
        safe_columns = [
            column for column in dict.fromkeys(REFERRAL_SAFE_COLUMNS)
            if column in referrals.columns
        ]

        referrals = referrals[safe_columns]

        # Convert referral date before sorting.
        if "Referral Date" in referrals.columns:
            referrals["Referral Date"] = pd.to_datetime(
                referrals["Referral Date"],
                errors="coerce",
            )

        # Sort by referral type, newest referral date and Site ID.
        sort_order = {
            "Referral Type": True,
            "Referral Date": False,
            "Site ID": True,
        }

        sort_columns = [
            column for column in sort_order
            if column in referrals.columns
        ]

        referrals = referrals.sort_values(
            by=sort_columns,
            ascending=[sort_order[column] for column in sort_columns],
            na_position="last",
        )

    sheets = {
        "Site List": standardise_dates(partner_sites.reset_index(drop=True)),
        "Latest Site Assessment": standardise_dates(latest_monitoring),
        "Activity Report": standardise_dates(activities.reset_index(drop=True)),
        "Activity Summary": create_activity_summary(activities),
        "Service Map": standardise_dates(contacts.reset_index(drop=True)),
    }

    if settings.include_referrals:
        sheets["Referrals"] = standardise_dates(referrals.reset_index(drop=True))

    if settings.include_alerts:
        sheets["Site Alerts"] = standardise_dates(alerts.reset_index(drop=True))

    return sheets
