"""
FastAPI Server & REST API / B2B Oracle Backend
"""

import asyncio
from contextlib import asynccontextmanager
import os
import sys
import time

# 프로젝트 루트 디렉터리를 sys.path에 추가하여 직접 실행(python app/main.py) 지원
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import hmac
from fastapi import Depends, FastAPI, Header, Query, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from typing import Any, Optional, Dict, List
import pandas as pd
import numpy as np

from app.bazaar_x402 import mount_bazaar_x402_middleware

from services.usgs_client import USGSEarthquakeCollector
from core.zones import MAJOR_SEISMIC_ZONES, SpatialZoneFilter
from core.physics import SeismicityPhysics
from models.risk_predictor import SeismicityRiskPredictor
from core.commercial_oracle import (
    ParametricInsuranceOracle,
    SupplyChainRiskSentinel,
    CommodityHedgeSignaler,
    TradeSupplyChainOracle,
    CRITICAL_SUPPLY_CHAIN_ASSETS,
    CRITICAL_COMMODITY_ASSETS
)
from core.security_gate import SeismicSecurityGate
from core.storage import OracleStateStore
from core.trade_oracle import (
    TradeSeismicOracle,
    TRADE_HUB_PRESETS,
    UNIFIED_TRADE_HAZARD_SCHEMA,
)

state_store = OracleStateStore()
collector = USGSEarthquakeCollector()
predictor = SeismicityRiskPredictor(default_mc=2.8)
security_gate = SeismicSecurityGate(state_store=state_store)
trade_oracle = TradeSeismicOracle(
    security_gate=security_gate,
    collector=collector,
    predictor=predictor,
    state_store=state_store,
)

MONITOR_INTERVAL_SECONDS = 180


async def _proactive_monitor_loop():
    """주기적으로 글로벌 무역 허브 프리셋을 선제 스캔하여 고위험 시 웹훅 경보 발송"""
    while True:
        try:
            await asyncio.sleep(MONITOR_INTERVAL_SECONDS)
            await asyncio.to_thread(trade_oracle.scan_presets_for_alerts, True)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            print(f"[Proactive Monitor] Scan error: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_proactive_monitor_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(
    title="Global Earthquake Physics-ML Early Warning Agent API",
    description="Statistical Physics (b-value, Benioff Strain) & B2B Commercial Seismic Oracle with Coinbase x402 v2 Bazaar micropayments and Remote MCP.",
    version="1.5.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "WWW-Authenticate",
        "PAYMENT-REQUIRED",
        "PAYMENT-RESPONSE",
        "X-Payment-Required",
    ],
)

BAZAAR_X402_ACTIVE = mount_bazaar_x402_middleware(app)


def verify_admin_key(x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key")) -> None:
    """Enforces X-Admin-Key when ADMIN_API_KEY is configured in production."""
    expected = os.getenv("ADMIN_API_KEY", "").strip()
    if not expected:
        return
    if not x_admin_key or not hmac.compare_digest(x_admin_key, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Key")

# 구역 분석 결과 인메모리 TTL 캐시 (중복 연산 방지)
_zone_bundle_cache: Dict[int, tuple] = {}
ZONE_CACHE_TTL_SECONDS = 120


def _get_zone_analysis_bundle(days_back: int = 60):
    """글로벌 지진 데이터와 모든 주요 단층대 분석 결과를 TTL 캐싱하여 반환"""
    now = time.time()
    cached = _zone_bundle_cache.get(days_back)
    if cached and (now - cached[0] < ZONE_CACHE_TTL_SECONDS):
        return cached[1], cached[2]

    global_df = collector.fetch_recent_earthquakes(min_magnitude=2.5, days_back=days_back)
    zone_results_map = {}
    for zone_id, zone_info in MAJOR_SEISMIC_ZONES.items():
        df_zone = SpatialZoneFilter.filter_by_bbox(global_df, zone_info["bbox"])
        zone_results_map[zone_id] = predictor.analyze_region(
            df_zone, zone_id=zone_id, zone_name=zone_info["name"]
        )

    _zone_bundle_cache[days_back] = (now, global_df, zone_results_map)
    return global_df, zone_results_map


@app.get("/")
def service_root():
    return {
        "system": "Trade-Enabling Seismic Hazard Oracle Subsystem",
        "subsystem": TradeSeismicOracle.SUBSYSTEM_ID,
        "schema_version": UNIFIED_TRADE_HAZARD_SCHEMA["schema_version"],
        "status": "OPERATIONAL",
        "docs": "/docs",
    }


@app.get("/health")
@app.get("/api/health")
def health():
    return {
        "status": "HEALTHY",
        "service": "Earthquake Physics-ML Agent",
        "subsystem": TradeSeismicOracle.SUBSYSTEM_ID,
        "schema_version": UNIFIED_TRADE_HAZARD_SCHEMA["schema_version"],
        "circuit_breaker_active": security_gate.circuit_breaker_active,
    }


@app.get("/api/earthquakes/realtime")
def get_realtime_earthquakes(feed: str = Query("4.5_month", description="USGS Feed type (e.g., 2.5_day, 4.5_week, 4.5_month)")):
    """실시간 글로벌 지진 이벤트 목록 (Leaflet 지도 시각화용)"""
    df = collector.fetch_feed(feed)
    if df.empty:
        df = collector.fetch_recent_earthquakes(min_magnitude=3.0, days_back=30)
    
    events = []
    for idx, row in df.iterrows():
        events.append({
            "id": row.get("id", str(idx)),
            "time": idx.isoformat() if hasattr(idx, "isoformat") else str(idx),
            "mag": row.get("mag"),
            "depth_km": row.get("depth_km"),
            "place": row.get("place"),
            "lat": row.get("latitude"),
            "lon": row.get("longitude"),
            "tsunami": row.get("tsunami", 0)
        })
    return {"count": len(events), "events": events}


@app.get("/api/zones/summary")
def get_zones_summary(days_back: int = 60):
    """전 세계 주요 단층대별 실시간 통계물리 지표 및 위험도 요약"""
    _, zone_results_map = _get_zone_analysis_bundle(days_back=days_back)
    summary_list = []

    for zone_id, zone_info in MAJOR_SEISMIC_ZONES.items():
        analysis = zone_results_map[zone_id]

        summary_list.append({
            "zone_id": zone_id,
            "name": zone_info["name"],
            "center": zone_info["center"],
            "bbox": zone_info["bbox"],
            "tectonic_setting": zone_info["tectonic_setting"],
            "events_count": analysis["events_count"],
            "b_value_historical": analysis["b_value_historical"],
            "b_value_recent": analysis["b_value_recent"],
            "b_drop_pct": analysis["b_drop_pct"],
            "risk_score": analysis["risk_score"],
            "prob_m6_30d_pct": analysis["prob_m6_30d_pct"],
            "risk_level": analysis["risk_level"],
            "risk_level_kr": analysis["risk_level_kr"],
            "max_magnitude": analysis["max_magnitude"]
        })

    return {
        "timestamp": pd.Timestamp.now(tz="UTC").isoformat(),
        "zones_count": len(summary_list),
        "zones": summary_list
    }


@app.get("/api/zones/{zone_id}/detail")
def get_zone_detail(zone_id: str, days_back: int = 90):
    """특정 단층대의 정밀 통계물리 시계열, FMD, 변형률 데이터"""
    if zone_id not in MAJOR_SEISMIC_ZONES:
        raise HTTPException(status_code=404, detail="Zone not found")

    zone_info = MAJOR_SEISMIC_ZONES[zone_id]
    global_df = collector.fetch_recent_earthquakes(min_magnitude=2.2, days_back=days_back)
    df_zone = SpatialZoneFilter.filter_by_bbox(global_df, zone_info["bbox"])
    
    analysis = predictor.analyze_region(df_zone, zone_id=zone_id, zone_name=zone_info["name"])
    return {
        "zone_info": zone_info,
        "analysis": analysis
    }


@app.get("/api/oracle/catbonds")
def get_catbond_oracle(require_reviewed: bool = Query(True, description="Require USGS reviewed status for payout dispatch")):
    """파라메트릭 재해 보험(Cat-Bond) 오라클 트리거 상태"""
    df = collector.fetch_recent_earthquakes(min_magnitude=6.0, days_back=60)
    triggers = ParametricInsuranceOracle.evaluate_cat_bond_triggers(
        df, trigger_mag=6.5, require_reviewed=require_reviewed
    )
    return {
        "oracle_type": "PARAMETRIC_CAT_BOND_EARTHQUAKE",
        "verified_provider": "USGS Real-time Seismic Stream / Aki-Utsu Physics Agent",
        "require_reviewed": require_reviewed,
        "active_triggers_count": len(triggers),
        "triggers": triggers
    }


@app.get("/api/b2b/supply-chain")
def get_supply_chain_sentinel():
    """글로벌 반도체 팹 및 주요 항만 리스크 센티널"""
    global_df, zone_results_map = _get_zone_analysis_bundle(days_back=60)
    audits = SupplyChainRiskSentinel.audit_facilities(
        zone_results_map, global_df=global_df, predictor=predictor
    )
    return {
        "assets_monitored": len(audits),
        "assets": audits
    }


@app.get("/api/b2b/commodity-hedge")
def get_commodity_hedge_signals():
    """글로벌 원자재/운송 선물 퀀트 헷지 시그널"""
    global_df, zone_results_map = _get_zone_analysis_bundle(days_back=60)
    signals = CommodityHedgeSignaler.generate_quant_signals(
        zone_results_map, global_df=global_df, predictor=predictor
    )
    return {
        "signals_count": len(signals),
        "signals": signals
    }


class TradeRouteRiskRequest(BaseModel):
    origin_lat: float = Field(..., ge=-90, le=90)
    origin_lon: float = Field(..., ge=-180, le=180)
    port_lat: float = Field(..., ge=-90, le=90)
    port_lon: float = Field(..., ge=-180, le=180)
    commodity: str = Field(..., min_length=1, max_length=64)
    is_eudr_regulated: bool = False
    radius_km: float = Field(300.0, gt=10, le=1000)


@app.post("/api/b2b/trade-route-risk", deprecated=True)
def assess_trade_route_risk(req: TradeRouteRiskRequest):
    """[Deprecated: /api/trade-oracle/assess-route 사용 권장] EUDR 및 핵심 광물 무역 경로 지진 리스크 평가"""
    global_df, zone_results_map = _get_zone_analysis_bundle(days_back=60)
    return TradeSupplyChainOracle.assess_trade_route(
        origin_lat=req.origin_lat,
        origin_lon=req.origin_lon,
        port_lat=req.port_lat,
        port_lon=req.port_lon,
        commodity=req.commodity,
        zone_risk_map=zone_results_map,
        global_df=global_df,
        predictor=predictor,
        is_eudr_regulated=req.is_eudr_regulated,
        radius_km=req.radius_km,
    )


# --- Unified Trade Hazard Oracle Endpoints (trade-hazard-oracle/1.0) ---
class TradeAssetAssessRequest(BaseModel):
    asset_id: str = Field(..., min_length=1)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    asset_type: str = "PORT"
    commodity: str = "GENERAL"
    region_id: Optional[str] = None
    polygon_id: Optional[str] = None
    canopy_loss_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    use_live_feed: bool = True


class TradeRouteAssessRequest(BaseModel):
    waypoints: List[TradeAssetAssessRequest] = Field(..., min_length=1)
    use_live_feed: bool = True


class EudrAuditRequest(BaseModel):
    region_id: str = Field(..., min_length=1)
    polygon_id: str = Field(..., min_length=1)
    canopy_loss_pct: float = Field(..., ge=0.0, le=100.0)


@app.get("/api/trade-oracle/schema")
def get_trade_oracle_schema():
    """Returns unified Trade Hazard Oracle schema shared with climate-insurance-agent"""
    return UNIFIED_TRADE_HAZARD_SCHEMA


@app.get("/api/trade-oracle/presets")
def get_trade_oracle_presets():
    """Returns global Minerals Oracle mines, maritime corridors, and EUDR export presets"""
    return {"presets": TRADE_HUB_PRESETS}


@app.post("/api/trade-oracle/assess")
def assess_trade_asset(req: TradeAssetAssessRequest):
    """Evaluates seismic disruption, USGS consensus, and EUDR compliance for a trade asset"""
    return trade_oracle.assess_asset(
        asset_id=req.asset_id,
        lat=req.lat,
        lng=req.lng,
        asset_type=req.asset_type,
        commodity=req.commodity,
        region_id=req.region_id,
        polygon_id=req.polygon_id,
        canopy_loss_pct=req.canopy_loss_pct,
        use_live_feed=req.use_live_feed,
    )


@app.post("/api/trade-oracle/assess-route")
def assess_trade_route(req: TradeRouteAssessRequest):
    """Evaluates an end-to-end multi-waypoint supply chain route (e.g., Mine -> Port -> Port)"""
    return trade_oracle.assess_route(
        waypoints=[wp.model_dump() for wp in req.waypoints],
        use_live_feed=req.use_live_feed,
    )


class WebhookRegisterRequest(BaseModel):
    url: str = Field(..., min_length=8)


@app.get("/api/trade-oracle/alerts")
def get_trade_oracle_alerts():
    """Returns recently dispatched high-priority trade warning alerts"""
    return {
        "alerts_count": len(trade_oracle.alert_history),
        "registered_webhooks": len(trade_oracle.webhook_urls),
        "alerts": trade_oracle.alert_history,
    }


@app.post("/api/trade-oracle/alerts/webhook", dependencies=[Depends(verify_admin_key)])
def register_trade_oracle_webhook(req: WebhookRegisterRequest):
    """Registers a webhook URL for immediate push notifications on REROUTE / HOLD_COMPLIANCE"""
    hooks = trade_oracle.register_webhook(req.url)
    return {"registered_webhooks": hooks}


@app.post("/api/trade-oracle/monitor/scan-now", dependencies=[Depends(verify_admin_key)])
def trigger_preset_scan_now(use_live_feed: bool = True):
    """Triggers an immediate proactive scan across all global trade hub presets"""
    return trade_oracle.scan_presets_for_alerts(use_live_feed=use_live_feed)


# --- Security Gate & EUDR Compliance Endpoints ---
@app.get("/api/security-gate/status")
def get_security_gate_status():
    """Returns real-time Security Gate telemetry, audit log, and circuit breaker state"""
    return security_gate.get_security_status()


@app.post("/api/security-gate/trip-circuit-breaker", dependencies=[Depends(verify_admin_key)])
def trip_circuit_breaker(reason: Optional[str] = "Manual Operator Emergency Kill-Switch"):
    """Emergency kill-switch to freeze automated oracle approvals"""
    security_gate.trip_circuit_breaker(reason)
    return {"status": "CIRCUIT_BREAKER_TRIPPED", "gate": security_gate.get_security_status()}


@app.post("/api/security-gate/reset-circuit-breaker", dependencies=[Depends(verify_admin_key)])
def reset_circuit_breaker():
    """Restores system to operational status after operator review"""
    security_gate.reset_circuit_breaker()
    return {"status": "CIRCUIT_BREAKER_RESET", "gate": security_gate.get_security_status()}


@app.post("/api/security/eudr/audit")
def audit_eudr_polygon(req: EudrAuditRequest):
    """Audits farm polygon for EUDR deforestation-free compliance"""
    passed, risk, verdict = security_gate.audit_eudr_compliance(
        region_id=req.region_id,
        farm_polygon_id=req.polygon_id,
        canopy_cover_loss_pct=req.canopy_loss_pct,
    )
    return {
        "is_compliant": passed,
        "risk_score": risk,
        "verdict": verdict,
        "gate_status": security_gate.get_security_status(),
    }


# --- Coinbase x402 v2 Bazaar Paid Endpoints ---
class CatBondTriggerRequest(BaseModel):
    trigger_mag: float = Field(default=6.5, ge=4.0, le=9.5)
    days_back: int = Field(default=60, ge=1, le=365)
    require_reviewed: bool = True


def _bazaar_openapi_extra(amount_usd: str) -> Dict[str, Any]:
    return {
        "x-payment-info": {
            "authMode": "payment-required",
            "protocols": [
                {"x402": {"network": "eip155:8453", "asset": "USDC"}},
                {"x402": {"network": "eip155:137", "asset": "USDC"}},
                {"x402": {"network": "eip155:42161", "asset": "USDC"}},
                {"x402": {"network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "asset": "USDC"}},
            ],
            "price": {"mode": "fixed", "amount": amount_usd, "currency": "USD"},
        }
    }


@app.post("/api/v1/bazaar/assess-asset", tags=["x402 Bazaar"], openapi_extra=_bazaar_openapi_extra("0.005"))
def bazaar_assess_seismic_asset(req: TradeAssetAssessRequest):
    """x402 v2 CDP Bazaar-discoverable USGS seismic & EUDR asset risk assessment ($0.005 USDC)."""
    return trade_oracle.assess_asset(
        asset_id=req.asset_id,
        lat=req.lat,
        lng=req.lng,
        asset_type=req.asset_type,
        commodity=req.commodity,
        region_id=req.region_id,
        polygon_id=req.polygon_id,
        canopy_loss_pct=req.canopy_loss_pct,
        use_live_feed=req.use_live_feed,
    )


@app.post("/api/v1/bazaar/assess-route", tags=["x402 Bazaar"], openapi_extra=_bazaar_openapi_extra("0.015"))
def bazaar_assess_seismic_route(req: TradeRouteAssessRequest):
    """x402 v2 CDP Bazaar-discoverable multi-waypoint supply chain seismic route risk ($0.015 USDC)."""
    return trade_oracle.assess_route(
        waypoints=[wp.model_dump() for wp in req.waypoints],
        use_live_feed=req.use_live_feed,
    )


@app.post("/api/v1/bazaar/catbond-triggers", tags=["x402 Bazaar"], openapi_extra=_bazaar_openapi_extra("0.010"))
def bazaar_catbond_triggers(req: CatBondTriggerRequest):
    """x402 v2 CDP Bazaar-discoverable parametric earthquake cat-bond trigger oracle ($0.010 USDC)."""
    df = collector.fetch_recent_earthquakes(min_magnitude=min(6.0, req.trigger_mag), days_back=req.days_back)
    triggers = ParametricInsuranceOracle.evaluate_cat_bond_triggers(
        df, trigger_mag=req.trigger_mag, require_reviewed=req.require_reviewed
    )
    return {
        "oracle_type": "PARAMETRIC_CAT_BOND_EARTHQUAKE",
        "verified_provider": "USGS Real-time Seismic Stream / Aki-Utsu Physics Agent",
        "trigger_mag": req.trigger_mag,
        "require_reviewed": req.require_reviewed,
        "active_triggers_count": len(triggers),
        "triggers": triggers,
    }


# --- Zero-404 AI Agent & x402 Discovery Standards ---
def _treasury_addresses():
    evm_pay_to = os.getenv(
        "SERVER_WALLET_ADDRESS",
        "0xEbA2821B8E37eb5a231c074345c991Cb1F139920",
    )
    solana_pay_to = (
        os.getenv("SOLANA_WALLET_ADDRESS")
        or os.getenv("SOLANA_SERVER_WALLET_ADDRESS")
        or "G7doJyFj1tw2mTpApCoyeCPqA3QzyuuKwKNAZvzLErsT"
    )
    return evm_pay_to, solana_pay_to


@app.get("/.well-known/x402", tags=["Standards"])
@app.get("/.well-known/x402.json", tags=["Standards"])
def get_x402_manifest(request: Request):
    """Coinbase x402 discovery manifest for Global Earthquake Physics-ML & Cat-Bond Oracle."""
    evm_pay_to, solana_pay_to = _treasury_addresses()
    domain = request.url.hostname or "global-earthquake-agent-7qxtp3324q-du.a.run.app"
    base_url = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else f"https://{domain}"
    return {
        "protocol": "x402",
        "version": "2.0.0",
        "name": "global-earthquake-agent (Seismic Physics-ML & Cat-Bond Oracle)",
        "description": "Real-time USGS seismic disruption, Aki-Utsu b-value & Benioff strain physics, parametric cat-bond triggers, and supply-chain seismic routing oracle.",
        "homepage": base_url,
        "payee": evm_pay_to,
        "solanaTreasury": solana_pay_to,
        "payToProof": "/.well-known/x402-payto.json",
        "receiptDiscovery": "/.well-known/x402-receipt.json",
        "supportedChains": [
            {"network": "base", "chainId": 8453, "currency": "USDC", "currencyAddress": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"},
            {"network": "polygon", "chainId": 137, "currency": "USDC", "currencyAddress": "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359"},
            {"network": "arbitrum", "chainId": 42161, "currency": "USDC", "currencyAddress": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"},
            {"network": "solana", "chainId": 501, "currency": "SPL-USDC", "currencyAddress": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "treasury": solana_pay_to},
        ],
        "capabilities": {
            "bazaarAssessAsset": {"endpoint": "/api/v1/bazaar/assess-asset", "method": "POST", "priceUsdc": "0.005"},
            "bazaarAssessRoute": {"endpoint": "/api/v1/bazaar/assess-route", "method": "POST", "priceUsdc": "0.015"},
            "bazaarCatBondTriggers": {"endpoint": "/api/v1/bazaar/catbond-triggers", "method": "POST", "priceUsdc": "0.010"},
        },
    }


@app.get("/api/v1/federation/cleanweb-intel", tags=["Standards"])
def get_earthquake_cleanweb_intel(refresh: bool = False):
    """Returns CleanWeb's quarantined multi-domain intelligence feed (policy, science) synced for Earthquake Oracle."""
    from app.cleanweb_intel_consumer import CleanWebSisterIntelClient
    global _EARTHQUAKE_CW_CLIENT
    if "_EARTHQUAKE_CW_CLIENT" not in globals():
        _EARTHQUAKE_CW_CLIENT = CleanWebSisterIntelClient("earthquake")
    return _EARTHQUAKE_CW_CLIENT.sync_now() if refresh else _EARTHQUAKE_CW_CLIENT.get_cached()


@app.get("/.well-known/x402-payto.json", tags=["Standards"])
@app.get("/.well-known/x402-payto", tags=["Standards"], include_in_schema=False)
def get_x402_payto_proof(request: Request):
    """Out-of-band x402 payout address verification manifest (x402payto1)."""
    evm_pay_to, solana_pay_to = _treasury_addresses()
    domain = request.url.hostname or "global-earthquake-agent-7qxtp3324q-du.a.run.app"
    solana_caip2 = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
    return {
        "version": "x402payto1",
        "domain": domain,
        "service": "global-earthquake-agent",
        "payTo": evm_pay_to,
        "networks": ["eip155:8453", "eip155:137", "eip155:42161", solana_caip2],
        "entries": [
            {"network": "eip155:8453", "scheme": "exact", "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "currency": "USDC", "payTo": evm_pay_to},
            {"network": "eip155:137", "scheme": "exact", "asset": "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359", "currency": "USDC", "payTo": evm_pay_to},
            {"network": "eip155:42161", "scheme": "exact", "asset": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", "currency": "USDC", "payTo": evm_pay_to},
            {"network": solana_caip2, "scheme": "exact", "asset": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "currency": "USDC", "payTo": solana_pay_to},
        ],
        "manifest": "/.well-known/x402.json",
        "receiptDiscovery": "/.well-known/x402-receipt.json",
    }


@app.get("/.well-known/x402-receipt.json", tags=["Standards"])
@app.get("/.well-known/x402-receipt", tags=["Standards"], include_in_schema=False)
def get_x402_receipt_manifest(request: Request):
    """Cryptographic x402 delivery-receipt and attestation discovery manifest."""
    domain = request.url.hostname or "global-earthquake-agent-7qxtp3324q-du.a.run.app"
    base_url = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else f"https://{domain}"
    return {
        "version": "1.0.0",
        "protocol": "x402-delivery-receipt",
        "issuer": {
            "id": f"did:web:{domain}",
            "name": "Global Earthquake Physics-ML Early Warning Agent",
            "domain": domain,
            "url": base_url,
        },
        "deliveryReceipt": {
            "supported": True,
            "attestationFormat": "sha256-proof+usgs-reviewed",
        },
        "supportedEndpoints": [
            "/api/v1/bazaar/assess-asset",
            "/api/v1/bazaar/assess-route",
            "/api/v1/bazaar/catbond-triggers",
        ],
        "payToProof": "/.well-known/x402-payto.json",
        "x402Manifest": "/.well-known/x402.json",
    }


@app.get("/.well-known/agent.json", tags=["Standards"])
@app.get("/.well-known/agent-card.json", tags=["Standards"])
@app.get("/.well-known/agents.json", tags=["Standards"])
def get_agent_card(request: Request):
    """A2A Agent Card manifest for autonomous agent discovery."""
    domain = request.url.hostname or "global-earthquake-agent-7qxtp3324q-du.a.run.app"
    base_url = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else f"https://{domain}"
    return {
        "name": "Global Earthquake Physics-ML Seismic Oracle",
        "description": "Statistical Physics (Aki-Utsu b-value, Benioff Strain), parametric earthquake cat-bond triggers, and supply-chain seismic hazard oracle.",
        "url": base_url,
        "version": app.version,
        "authentication": {"schemes": ["x402"]},
        "skills": [
            {"id": "assess_seismic_asset", "name": "Seismic Asset Risk Assessment", "endpoint": "/api/v1/bazaar/assess-asset", "price_usdc": "0.005"},
            {"id": "assess_seismic_route", "name": "Supply Chain Seismic Route Risk", "endpoint": "/api/v1/bazaar/assess-route", "price_usdc": "0.015"},
            {"id": "catbond_triggers", "name": "Parametric Cat-Bond Earthquake Oracle", "endpoint": "/api/v1/bazaar/catbond-triggers", "price_usdc": "0.010"},
        ],
    }


@app.get("/llms.txt", response_class=PlainTextResponse, tags=["Standards"])
@app.get("/.well-known/llms.txt", response_class=PlainTextResponse, tags=["Standards"])
@app.get("/docs/llms.txt", response_class=PlainTextResponse, tags=["Standards"], include_in_schema=False)
@app.get("/llms-full.txt", response_class=PlainTextResponse, tags=["Standards"], include_in_schema=False)
@app.get("/docs/llms-full.txt", response_class=PlainTextResponse, tags=["Standards"], include_in_schema=False)
def get_llms_txt():
    """LLM-readable capability and x402 pricing index."""
    return (
        "# Global Earthquake Physics-ML & Cat-Bond Oracle (x402 v2 + MCP)\n\n"
        "Real-time USGS seismic disruption, Aki-Utsu b-value & Benioff strain physics, "
        "parametric cat-bond triggers, and supply-chain seismic routing oracle.\n\n"
        "## x402 Bazaar Endpoints (Base / Polygon / Arbitrum / Solana USDC)\n"
        "- POST /api/v1/bazaar/assess-asset ($0.005 USDC): Single fab/mine/port seismic & EUDR risk\n"
        "- POST /api/v1/bazaar/assess-route ($0.015 USDC): Multi-waypoint supply chain seismic route risk\n"
        "- POST /api/v1/bazaar/catbond-triggers ($0.010 USDC): Parametric earthquake cat-bond trigger oracle\n\n"
        "## Remote MCP Server (Streamable HTTP JSON-RPC 2.0)\n"
        "- POST /mcp (initialize, tools/list, tools/call)\n"
        "- GET /.well-known/mcp/server-card.json\n\n"
        "## Unified A.GRID Earth Physical Infrastructure Risk Hub (Recommended Entrypoint)\n"
        "- Hub: https://geo-oracle-x402-212942243360.asia-northeast3.run.app\n"
        "- Coinbase CDP Bazaar 4-Chain Endpoint: POST https://geo-oracle-x402-212942243360.asia-northeast3.run.app/api/v1/bazaar/assess-infra ($0.005 USDC)\n"
    )


@app.api_route("/robots.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse, include_in_schema=False)
def get_robots_txt():
    return (
        "User-agent: *\n"
        "Allow: /\n"
        "LLMs-Txt: https://global-earthquake-agent-212942243360.asia-northeast3.run.app/llms.txt\n"
        "Hub: https://geo-oracle-x402-212942243360.asia-northeast3.run.app/\n"
    )


@app.api_route("/.well-known/ard.json", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/.well-known/ai-catalog.json", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/.well-known/agent-registration.json", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/.well-known/mcp-server", methods=["GET", "HEAD"], include_in_schema=False)
def get_hub_linked_discovery():
    """Unified machine-readable discovery manifest routing external crawlers to A.GRID Geo Oracle Hub."""
    return {
        "schema": "agrid-suboracle-ard/1.0",
        "service": "global-earthquake-agent",
        "role": "SEISMIC_SUB_ORACLE",
        "status": "active",
        "parent_hub": {
            "name": "A.GRID Earth Physical Infrastructure Risk Hub (geo-oracle-x402)",
            "url": "https://geo-oracle-x402-212942243360.asia-northeast3.run.app",
            "bazaar_endpoint": "https://geo-oracle-x402-212942243360.asia-northeast3.run.app/api/v1/bazaar/assess-infra",
            "price_usdc": "0.005",
            "networks": ["eip155:8453", "eip155:137", "eip155:42161", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"],
            "sdk": "npm install agrid-sdk",
        },
        "mcp_endpoint": "https://global-earthquake-agent-212942243360.asia-northeast3.run.app/mcp",
        "x402_manifest": "https://global-earthquake-agent-212942243360.asia-northeast3.run.app/.well-known/x402.json",
    }


# --- Remote MCP (Model Context Protocol) Streamable HTTP JSON-RPC 2.0 ---
MCP_TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "assess_seismic_asset",
        "title": "Assess Single Trade Asset Seismic Hazard Risk",
        "description": (
            "Read-only evaluation of real-time USGS seismic activity, Aki-Utsu b-value & Benioff strain physics, "
            "and advisory EUDR compliance for a single semiconductor fab, mine, port, or farm. Queries live USGS "
            "feeds (with TTL cache) and causes no side effects. Returns `trade_action` (CLEAR | CAUTION | REROUTE | "
            "HOLD_COMPLIANCE), `hazard_score` (0-1), nearby earthquake telemetry, and SHA-256 `proof_digest`. "
            "Use this for a single facility; call `list_seismic_presets` first to discover preset coordinates, "
            "use `assess_seismic_route` for multi-stop routes, or `get_catbond_triggers` for Cat-Bond payouts."
        ),
        "annotations": {
            "title": "Assess Single Trade Asset Seismic Hazard Risk",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {
                    "type": "string",
                    "description": "Unique facility identifier (e.g., 'FAB-TW-TSMC' or 'MINE-CL-ATACAMA'). Discover presets via `list_seismic_presets`.",
                },
                "lat": {
                    "type": "number",
                    "minimum": -90.0,
                    "maximum": 90.0,
                    "description": "WGS84 decimal latitude in degrees (-90.0 to 90.0, e.g., 24.78 for Hsinchu).",
                },
                "lng": {
                    "type": "number",
                    "minimum": -180.0,
                    "maximum": 180.0,
                    "description": "WGS84 decimal longitude in degrees (-180.0 to 180.0, e.g., 120.99 for Hsinchu).",
                },
                "asset_type": {
                    "type": "string",
                    "default": "PORT",
                    "enum": ["MINE", "PORT", "FARM", "SMELTER", "WAREHOUSE"],
                    "description": "Facility category used to calibrate seismic vulnerability thresholds (default: 'PORT').",
                },
                "commodity": {
                    "type": "string",
                    "default": "GENERAL",
                    "description": "Primary commodity at the facility (e.g., 'SEMICONDUCTOR', 'LITHIUM', 'COPPER', 'SOYBEAN'; default: 'GENERAL').",
                },
            },
            "required": ["asset_id", "lat", "lng"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "description": "Evaluated asset identifier."},
                "trade_action": {"type": "string", "enum": ["CLEAR", "CAUTION", "REROUTE", "HOLD_COMPLIANCE"], "description": "Recommended trade clearance action."},
                "hazard_score": {"type": "number", "description": "Normalized seismic hazard score (0.0 to 1.0)."},
                "proof_digest": {"type": "string", "description": "SHA-256 cryptographic digest of the seismic assessment."},
            },
        },
    },
    {
        "name": "assess_seismic_route",
        "title": "Assess Multi-Waypoint Supply Chain Seismic Route",
        "description": (
            "Read-only evaluation of an ordered multi-waypoint supply chain route (e.g., Mine -> Port -> Semiconductor Fab) "
            "for live USGS seismic disruption and faultline transit risk. Performs no mutations or external alerts. "
            "Returns aggregate `route_action` (worst-case CLEAR | CAUTION | REROUTE | HOLD_COMPLIANCE), waypoint count, "
            "and ordered per-waypoint seismic evaluations. Use this for 2+ stops; use `assess_seismic_asset` for a single site."
        ),
        "annotations": {
            "title": "Assess Multi-Waypoint Supply Chain Seismic Route",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "waypoints": {
                    "type": "array",
                    "minItems": 1,
                    "description": "Ordered list of supply chain stops from origin to destination. Order is preserved in the output.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "asset_id": {"type": "string", "description": "Unique identifier for this waypoint (e.g., 'FAB-TW-TSMC')."},
                            "lat": {"type": "number", "minimum": -90.0, "maximum": 90.0, "description": "WGS84 decimal latitude (-90.0 to 90.0)."},
                            "lng": {"type": "number", "minimum": -180.0, "maximum": 180.0, "description": "WGS84 decimal longitude (-180.0 to 180.0)."},
                            "asset_type": {"type": "string", "default": "PORT", "enum": ["MINE", "PORT", "FARM", "SMELTER", "WAREHOUSE"], "description": "Facility type for seismic calibration (default: 'PORT')."},
                            "commodity": {"type": "string", "default": "GENERAL", "description": "Commodity handled at this stop (default: 'GENERAL')."},
                        },
                        "required": ["asset_id", "lat", "lng"],
                    },
                },
            },
            "required": ["waypoints"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "route_action": {"type": "string", "enum": ["CLEAR", "CAUTION", "REROUTE", "HOLD_COMPLIANCE"], "description": "Aggregate worst-case action across all route stops."},
                "waypoint_count": {"type": "integer", "description": "Number of evaluated waypoints."},
                "waypoints": {"type": "array", "items": {"type": "object"}, "description": "Ordered per-waypoint seismic evaluations."},
            },
        },
    },
    {
        "name": "get_catbond_triggers",
        "title": "Check Parametric Earthquake Cat-Bond Triggers",
        "description": (
            "Read-only query evaluating live USGS earthquakes against parametric Cat-Bond magnitude triggers (Mw scale). "
            "Does NOT execute on-chain payouts or mutate state. Returns `active_triggers_count` and a list of qualifying "
            "`triggers` (event ID, magnitude, location, depth, review status, and parametric payout tier). "
            "Use this for parametric insurance/Cat-Bond monitoring; use `assess_seismic_asset` or `assess_seismic_route` "
            "for facility or supply-chain disruption analysis."
        ),
        "annotations": {
            "title": "Check Parametric Earthquake Cat-Bond Triggers",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "trigger_mag": {
                    "type": "number",
                    "minimum": 4.0,
                    "maximum": 9.5,
                    "default": 6.5,
                    "description": "Minimum earthquake moment magnitude (Mw scale, 4.0 to 9.5, default: 6.5) required to qualify as a Cat-Bond trigger.",
                },
                "days_back": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 365,
                    "default": 60,
                    "description": "Lookback window in days for querying USGS seismic events (1 to 365, default: 60).",
                },
                "require_reviewed": {
                    "type": "boolean",
                    "default": True,
                    "description": "When true (default), excludes preliminary automated USGS events and only evaluates human-reviewed magnitudes.",
                },
            },
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "active_triggers_count": {"type": "integer", "description": "Count of USGS events meeting the parametric trigger threshold."},
                "triggers": {"type": "array", "items": {"type": "object"}, "description": "Qualifying seismic events with magnitude, location, review status, and payout tier."},
            },
        },
    },
    {
        "name": "list_seismic_presets",
        "title": "List Global Seismic Trade Hub Presets",
        "description": (
            "Read-only static catalog returning pre-configured seismically sensitive global hubs (semiconductor fabs, "
            "Andean mines, maritime corridors, and export ports; ~8 entries) with `asset_id`, `name`, `asset_type`, "
            "`commodity`, `lat`, and `lng`. Makes no external API calls and has no side effects. "
            "Call this discovery tool first before `assess_seismic_asset` or `assess_seismic_route` when site coordinates are unknown."
        ),
        "annotations": {
            "title": "List Global Seismic Trade Hub Presets",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {"type": "object", "properties": {}},
        "outputSchema": {
            "type": "object",
            "properties": {
                "presets": {
                    "type": "array",
                    "description": "List of preset seismically monitored hubs with coordinates.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "asset_id": {"type": "string"},
                            "name": {"type": "string"},
                            "asset_type": {"type": "string"},
                            "commodity": {"type": "string"},
                            "lat": {"type": "number"},
                            "lng": {"type": "number"},
                        },
                    },
                }
            },
        },
    },
]


@app.get("/privacy", response_class=PlainTextResponse, tags=["Standards"], include_in_schema=False)
def get_privacy_policy():
    """Public privacy policy for MCP connector directories (Glama / Claude)."""
    return (
        "Privacy Policy - Global Earthquake Physics-ML Seismic Oracle (A.GRID Protocol)\n\n"
        "1. Data Collected: Only request parameters (geospatial coordinates, asset types, and seismic trigger thresholds) "
        "needed to compute real-time seismic hazard and Cat-Bond evaluations.\n"
        "2. No Personal Data: This MCP server does not collect, sell, or store personal user identities or credentials.\n"
        "3. Telemetry & Audit: Operational request logs and SHA-256 oracle proof digests are retained strictly for "
        "uptime monitoring and verifiable attestation.\n"
        "4. Contact: nohosa001@gmail.com\n"
    )


@app.get("/mcp/.well-known/glama.json", tags=["MCP"], include_in_schema=False)
@app.get("/.well-known/glama.json", tags=["MCP"], include_in_schema=False)
def get_glama_connector_claim():
    """Glama MCP Connector domain/endpoint ownership verification manifest."""
    return {
        "$schema": "https://glama.ai/mcp/schemas/connector.json",
        "claim": "glama_claim_Nf5uWf8vqxv9fqBmDDLb-oghyPNSJGgU",
    }


@app.get("/.well-known/mcp/server-card.json", tags=["MCP"])
@app.get("/.well-known/mcp.json", tags=["MCP"])
def get_mcp_server_card(request: Request):
    """Standard Model Context Protocol (MCP) server card for remote discovery."""
    domain = request.url.hostname or "global-earthquake-agent-7qxtp3324q-du.a.run.app"
    base_url = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else f"https://{domain}"
    return {
        "name": "global-earthquake-agent",
        "version": app.version,
        "description": "Global Earthquake Physics-ML, Cat-Bond & Supply-Chain Seismic Oracle (x402 v2 + MCP).",
        "transport": {"type": "streamable-http", "endpoint": f"{base_url}/mcp"},
        "capabilities": {"tools": True, "resources": False, "prompts": False},
        "tools": [t["name"] for t in MCP_TOOLS_SPEC],
        "x402Manifest": f"{base_url}/.well-known/x402.json",
    }


@app.get("/mcp", tags=["MCP"])
def mcp_info(request: Request):
    """MCP Streamable HTTP discovery metadata for uptime monitors and inspectors."""
    domain = request.url.hostname or "global-earthquake-agent-7qxtp3324q-du.a.run.app"
    base_url = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else f"https://{domain}"
    return {
        "protocol": "mcp",
        "protocolVersion": "2025-03-26",
        "serverInfo": {"name": "global-earthquake-agent", "version": app.version},
        "endpoint": f"{base_url}/mcp",
        "tools": [t["name"] for t in MCP_TOOLS_SPEC],
    }


@app.post("/mcp", tags=["MCP"])
async def mcp_jsonrpc_handler(request: Request):
    """Streamable HTTP JSON-RPC 2.0 handler for Model Context Protocol (MCP) clients."""
    import json as _json

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
        )

    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "global-earthquake-agent", "version": app.version},
            },
        }
    if method in ("notifications/initialized", "initialized"):
        return JSONResponse(status_code=202, content={"status": "accepted"})
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS_SPEC}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        args = params.get("arguments") or {}
        try:
            if tool_name == "list_seismic_presets":
                result_obj = {"presets": TRADE_HUB_PRESETS}
            elif tool_name == "assess_seismic_asset":
                result_obj = trade_oracle.assess_asset(
                    asset_id=str(args.get("asset_id", "ASSET-1")),
                    lat=float(args["lat"]),
                    lng=float(args["lng"]),
                    asset_type=str(args.get("asset_type", "PORT")),
                    commodity=str(args.get("commodity", "GENERAL")),
                    use_live_feed=bool(args.get("use_live_feed", True)),
                )
            elif tool_name == "assess_seismic_route":
                result_obj = trade_oracle.assess_route(
                    waypoints=list(args.get("waypoints") or []),
                    use_live_feed=bool(args.get("use_live_feed", True)),
                )
            elif tool_name == "get_catbond_triggers":
                mag = float(args.get("trigger_mag", 6.5))
                days = int(args.get("days_back", 60))
                req_rev = bool(args.get("require_reviewed", True))
                df = collector.fetch_recent_earthquakes(min_magnitude=min(6.0, mag), days_back=days)
                triggers = ParametricInsuranceOracle.evaluate_cat_bond_triggers(
                    df, trigger_mag=mag, require_reviewed=req_rev
                )
                result_obj = {"active_triggers_count": len(triggers), "triggers": triggers}
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"}}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": _json.dumps(result_obj, ensure_ascii=False, default=str)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"Tool execution error: {exc}"}], "isError": True},
            }

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8080")), reload=True)
