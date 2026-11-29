"""
Historical USGS Catalog Calibration Script
Fetches multi-year USGS earthquake catalog for a high-seismicity subduction zone,
runs SeismicityBacktester.calibrate_logistic_params(), and saves data/calibrated_params.json.
"""

import os
import sys
from datetime import datetime, timedelta, timezone
import pandas as pd
import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from models.risk_predictor import SeismicityBacktester
from services.usgs_client import USGSEarthquakeCollector


def fetch_multiyear_usgs_catalog(
    bbox=(30.0, 130.0, 42.5, 146.0),  # Japan Trench + Nankai corridor
    years: int = 3,
    min_mag: float = 3.5,
) -> pd.DataFrame:
    end_dt = datetime.now(timezone.utc)
    frames = []
    for y in range(years):
        chunk_end = end_dt - timedelta(days=365 * y)
        chunk_start = end_dt - timedelta(days=365 * (y + 1))
        params = {
            "format": "geojson",
            "starttime": chunk_start.strftime("%Y-%m-%d"),
            "endtime": chunk_end.strftime("%Y-%m-%d"),
            "minmagnitude": min_mag,
            "minlatitude": bbox[0],
            "minlongitude": bbox[1],
            "maxlatitude": bbox[2],
            "maxlongitude": bbox[3],
            "orderby": "time-asc",
            "limit": 20000,
        }
        resp = requests.get(USGSEarthquakeCollector.BASE_QUERY_URL, params=params, timeout=25)
        resp.raise_for_status()
        df_chunk = USGSEarthquakeCollector._parse_geojson(resp.json())
        if not df_chunk.empty:
            frames.append(df_chunk)
            print(f"  Fetched {len(df_chunk):,} events ({params['starttime']} -> {params['endtime']})")

    if not frames:
        return pd.DataFrame()
    df_all = pd.concat(frames).sort_index()
    df_all = df_all[~df_all.index.duplicated(keep="first")]
    return df_all


def main():
    print("Fetching 3-year historical USGS catalog (Japan/Nankai corridor, M3.5+)...")
    df_hist = fetch_multiyear_usgs_catalog(years=3, min_mag=3.5)
    if df_hist.empty:
        print("ERROR: No historical USGS data retrieved.")
        sys.exit(1)

    print(f"Total unique events: {len(df_hist):,} | Max mag: M{df_hist['mag'].max():.1f}")
    save_path = os.path.join(ROOT_DIR, "data", "calibrated_params.json")
    result = SeismicityBacktester.calibrate_logistic_params(
        df_hist,
        lookback_days=60,
        horizon_days=30,
        step_days=10,
        target_mag=6.0,
        save_path=save_path,
    )
    print("Calibration Result:", result)
    print(f"Saved calibrated parameters to: {save_path}")


if __name__ == "__main__":
    main()
