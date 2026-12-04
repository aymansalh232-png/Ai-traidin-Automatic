import os
import sys
import pandas as pd

from datetime import timedelta


# ==========================================
# AYMAN TRADER BTC
# DATA VALIDATION ENGINE
# ==========================================

SYMBOL = "BITCOIN"

DATA_DIR = "data"

REPORT_FILE = os.path.join(
    DATA_DIR,
    "validation_report.csv"
)

TIMEFRAMES = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "H1": 60,
}

REQUIRED_COLUMNS = [
    "timestamp",
    "open",
    "high",
    "low",
    "close",
]


# ==========================================
# REPORT STORAGE
# ==========================================

reports = []

global_errors = 0


# ==========================================
# PRINT HELPERS
# ==========================================

def title(text):

    print("\n" + "=" * 55)
    print(text)
    print("=" * 55)


def status(label, value):

    print(f"[{label}] {value}")


# ==========================================
# LOAD DATA
# ==========================================

def load_data(tf):

    path = os.path.join(
        DATA_DIR,
        f"{SYMBOL}_{tf}.csv"
    )

    if not os.path.exists(path):

        raise FileNotFoundError(
            f"Missing file: {path}"
        )

    df = pd.read_csv(path)

    missing_columns = [
        column
        for column in REQUIRED_COLUMNS
        if column not in df.columns
    ]

    if missing_columns:

        raise ValueError(
            f"Missing columns: {missing_columns}"
        )

    return df, path


# ==========================================
# VALIDATE TIMESTAMPS
# ==========================================

def validate_timestamps(df):

    result = {
        "invalid_timestamps": 0,
        "duplicates": 0,
        "out_of_order": 0,
        "gaps": 0,
        "estimated_missing": 0,
        "largest_gap_minutes": 0,
    }

    original_count = len(df)

    df["timestamp"] = pd.to_datetime(
        df["timestamp"],
        utc=True,
        errors="coerce"
    )

    invalid = df["timestamp"].isna()

    result["invalid_timestamps"] = int(
        invalid.sum()
    )

    df = df.dropna(
        subset=["timestamp"]
    ).copy()

    result["out_of_order"] = int(
        (
            df["timestamp"].diff().dropna()
            < pd.Timedelta(0)
        ).sum()
    )

    result["duplicates"] = int(
        df["timestamp"].duplicated().sum()
    )

    df = df.drop_duplicates(
        subset=["timestamp"],
        keep="last"
    )

    df = df.sort_values(
        "timestamp"
    ).reset_index(drop=True)

    result["original_count"] = original_count

    result["valid_count"] = len(df)

    return df, result


# ==========================================
# VALIDATE OHLC
# ==========================================

def validate_ohlc(df):

    result = {
        "invalid_prices": 0,
        "null_prices": 0,
        "non_positive_prices": 0,
    }

    prices = [
        "open",
        "high",
        "low",
        "close",
    ]

    for column in prices:

        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )

    null_rows = df[prices].isnull().any(axis=1)

    result["null_prices"] = int(
        null_rows.sum()
    )

    non_positive = (
        (df[prices] <= 0).any(axis=1)
        &
        (~null_rows)
    )

    result["non_positive_prices"] = int(
        non_positive.sum()
    )

    invalid = (
        (df["high"] < df["low"])
        |
        (df["high"] < df["open"])
        |
        (df["high"] < df["close"])
        |
        (df["low"] > df["open"])
        |
        (df["low"] > df["close"])
    )

    result["invalid_prices"] = int(
        (invalid & ~null_rows).sum()
    )

    return result


# ==========================================
# GAP ANALYSIS
# ==========================================

def analyze_gaps(df, tf):

    interval = TIMEFRAMES[tf]

    result = {
        "gaps": 0,
        "estimated_missing": 0,
        "largest_gap_minutes": 0,
        "large_gaps": 0,
    }

    if len(df) < 2:

        return result

    differences = (
        df["timestamp"].diff().dropna()
    )

    expected = pd.Timedelta(
        minutes=interval
    )

    gap_rows = differences[
        differences > expected
    ]

    result["gaps"] = len(gap_rows)

    for gap in gap_rows:

        gap_minutes = (
            gap.total_seconds() / 60
        )

        missing = max(
            0,
            round(gap_minutes / interval) - 1
        )

        result["estimated_missing"] += missing

        result["largest_gap_minutes"] = max(
            result["largest_gap_minutes"],
            int(gap_minutes)
        )

        # Gaps larger than three expected candles
        if gap > expected * 3:

            result["large_gaps"] += 1

    return result


# ==========================================
# COVERAGE ANALYSIS
# ==========================================

def analyze_coverage(df):

    if df.empty:

        return {
            "first": None,
            "last": None,
            "coverage_days": 0,
        }

    first = df["timestamp"].iloc[0]

    last = df["timestamp"].iloc[-1]

    days = (
        last - first
    ).total_seconds() / 86400

    return {
        "first": str(first),
        "last": str(last),
        "coverage_days": round(days, 3),
    }


# ==========================================
# VALIDATE ONE TIMEFRAME
# ==========================================

def validate_timeframe(tf):

    title(f"VALIDATING {SYMBOL} {tf}")

    result = {
        "symbol": SYMBOL,
        "timeframe": tf,
        "status": "FAILED",
    }

    try:

        df, path = load_data(tf)

        status(
            "FILE",
            path
        )

        status(
            "RAW CANDLES",
            len(df)
        )

        if df.empty:

            raise ValueError(
                "CSV file is empty."
            )

        # Timestamp checks
        df, time_result = validate_timestamps(
            df
        )

        # Price checks
        price_result = validate_ohlc(
            df
        )

        # Gap analysis
        gap_result = analyze_gaps(
            df,
            tf
        )

        # Coverage
        coverage = analyze_coverage(
            df
        )

        # Print results
        print("\n--- TIMESTAMPS ---")

        for key, value in time_result.items():

            status(
                key.upper(),
                value
            )

        print("\n--- OHLC ---")

        for key, value in price_result.items():

            status(
                key.upper(),
                value
            )

        print("\n--- GAPS ---")

        for key, value in gap_result.items():

            status(
                key.upper(),
                value
            )

        print("\n--- COVERAGE ---")

        status(
            "FIRST",
            coverage["first"]
        )

        status(
            "LAST",
            coverage["last"]
        )

        status(
            "DAYS",
            coverage["coverage_days"]
        )

        # Structural errors
        structural_errors = (
            time_result["invalid_timestamps"]
            +
            price_result["invalid_prices"]
            +
            price_result["null_prices"]
            +
            price_result["non_positive_prices"]
        )

        result.update({
            "candles": len(df),
            "duplicates": time_result["duplicates"],
            "out_of_order": time_result["out_of_order"],
            "invalid_timestamps": time_result["invalid_timestamps"],
            "invalid_prices": price_result["invalid_prices"],
            "null_prices": price_result["null_prices"],
            "non_positive_prices": price_result["non_positive_prices"],
            "gaps": gap_result["gaps"],
            "estimated_missing": gap_result["estimated_missing"],
            "largest_gap_minutes": gap_result["largest_gap_minutes"],
            "large_gaps": gap_result["large_gaps"],
            "first": coverage["first"],
            "last": coverage["last"],
            "coverage_days": coverage["coverage_days"],
        })

        if structural_errors == 0 and len(df) > 0:

            result["status"] = "VALID"

            status(
                "RESULT",
                "STRUCTURALLY VALID"
            )

        else:

            result["status"] = "FAILED"

            status(
                "RESULT",
                "INVALID DATA DETECTED"
            )

    except Exception as error:

        result["status"] = "FAILED"

        result["error"] = str(error)

        status(
            "ERROR",
            error
        )

    reports.append(result)

    return result["status"] == "VALID"


# ==========================================
# MAIN
# ==========================================

def main():

    title(
        "AYMAN TRADER BTC - DATA VALIDATOR"
    )

    print(
        "[START] Checking historical CSV files..."
    )

    os.makedirs(
        DATA_DIR,
        exist_ok=True
    )

    successful = 0

    for tf in TIMEFRAMES:

        if validate_timeframe(tf):

            successful += 1

    # Save report
    report_df = pd.DataFrame(
        reports
    )

    report_df.to_csv(
        REPORT_FILE,
        index=False
    )

    title(
        "FINAL VALIDATION REPORT"
    )

    print(
        f"VALID TIMEFRAMES: {successful}/{len(TIMEFRAMES)}"
    )

    for result in reports:

        print(
            f"{result['timeframe']}: "
            f"{result['status']}"
        )

    print(
        f"\n[REPORT SAVED] {REPORT_FILE}"
    )

    if successful == len(TIMEFRAMES):

        print(
            "\n[FINAL RESULT] ALL FILES STRUCTURALLY VALID"
        )

        print(
            "[NEXT] Ready for backtest preparation."
        )

        return 0

    print(
        "\n[FINAL RESULT] VALIDATION FAILED"
    )

    return 1


if __name__ == "__main__":

    sys.exit(
        main()
  )
