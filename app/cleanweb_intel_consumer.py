"""
Lightweight 15-min TTL Consumer for CleanWeb Autonomous Multi-Domain Intelligence (`sister-feed`).
Allows any A.GRID sister oracle (Geo, Minerals, EUDR, Climate, Earthquake) to reference
CleanWeb's quarantined, fidelity-scored real-world Science/Economics/Policy/Tech signals with zero latency impact.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Optional


class CleanWebSisterIntelClient:
    def __init__(self, sister_id: str, ttl_sec: float = 900.0):
        self.sister_id = sister_id
        self.feed_url = os.getenv(
            "CLEANWEB_SISTER_FEED_URL",
            f"https://x402-cleanweb-agent-7qxtp3324q-du.a.run.app/api/v1/evolution/sister-feed/{sister_id}",
        )
        self.ttl_sec = ttl_sec
        self._lock = threading.Lock()
        self._last_ts: float = 0.0
        self._cached: Dict[str, Any] = {
            "sister_id": sister_id,
            "evolution_generation": 0,
            "matched_intel_count": 0,
            "intel_items": [],
            "last_sync_utc": None,
        }

    def sync_now(self, timeout_sec: float = 3.5) -> Dict[str, Any]:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return self.get_cached()
        try:
            req = urllib.request.Request(
                self.feed_url,
                headers={"User-Agent": f"AGRID-Sister-Consumer/{self.sister_id}"},
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and "intel_items" in data:
                data["last_sync_utc"] = datetime.now(timezone.utc).isoformat()
                with self._lock:
                    self._cached = data
                    self._last_ts = time.time()
        except Exception as exc:
            with self._lock:
                self._cached["last_error"] = str(exc)[:140]
        return self.get_cached()

    def get_cached(self, auto_refresh: bool = True) -> Dict[str, Any]:
        now = time.time()
        if auto_refresh and not os.getenv("PYTEST_CURRENT_TEST") and (now - self._last_ts) > self.ttl_sec:
            if self._last_ts == 0.0:
                self.sync_now()
            else:
                threading.Thread(target=self.sync_now, daemon=True).start()
        with self._lock:
            return dict(self._cached)


GEO_CLEANWEB_INTEL = CleanWebSisterIntelClient("geo")
