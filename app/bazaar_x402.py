"""Coinbase x402 Bazaar (Agentic Market / x402.new) discovery middleware for Global Earthquake Seismic Oracle."""

import logging
import os
from fastapi import FastAPI

logger = logging.getLogger("earthquake_oracle.bazaar_x402")

SOLANA_MAINNET_CAIP2 = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"


def mount_bazaar_x402_middleware(app: FastAPI) -> bool:
    """Mount official x402 v2 CDP Facilitator + Bazaar discovery middleware on /api/v1/bazaar/* routes."""
    if not (os.getenv("CDP_API_KEY_ID") and os.getenv("CDP_API_KEY_SECRET")):
        return False

    try:
        from cdp.x402 import create_facilitator_config
        from x402.extensions.bazaar import (
            OutputConfig,
            bazaar_resource_server_extension,
            declare_discovery_extension,
        )
        from x402.http import HTTPFacilitatorClient, PaymentOption
        from x402.http.middleware.fastapi import PaymentMiddlewareASGI
        from x402.http.types import RouteConfig
        from x402.mechanisms.evm.exact import ExactEvmServerScheme
        from x402.mechanisms.svm.exact import ExactSvmServerScheme
        from x402.server import x402ResourceServer

        pay_to = os.getenv(
            "SERVER_WALLET_ADDRESS",
            "0xEbA2821B8E37eb5a231c074345c991Cb1F139920",
        )
        solana_pay_to = (
            os.getenv("SOLANA_WALLET_ADDRESS")
            or os.getenv("SOLANA_SERVER_WALLET_ADDRESS")
            or "G7doJyFj1tw2mTpApCoyeCPqA3QzyuuKwKNAZvzLErsT"
        )
        server = x402ResourceServer(HTTPFacilitatorClient(create_facilitator_config()))
        for evm_net in ("eip155:8453", "eip155:137", "eip155:42161"):
            server.register(evm_net, ExactEvmServerScheme())
        server.register(SOLANA_MAINNET_CAIP2, ExactSvmServerScheme())
        server.register_extension(bazaar_resource_server_extension)

        def _accepts(price: str):
            return [
                PaymentOption(scheme="exact", price=price, network="eip155:8453", pay_to=pay_to),
                PaymentOption(scheme="exact", price=price, network="eip155:137", pay_to=pay_to),
                PaymentOption(scheme="exact", price=price, network="eip155:42161", pay_to=pay_to),
                PaymentOption(scheme="exact", price=price, network=SOLANA_MAINNET_CAIP2, pay_to=solana_pay_to),
            ]

        routes = {
            "POST /api/v1/bazaar/assess-asset": RouteConfig(
                accepts=_accepts("$0.005"),
                description=(
                    "Evaluates real-time USGS seismic disruption, Aki-Utsu b-value & Benioff strain physics, "
                    "and EUDR compliance for a semiconductor fab, mine, port, or farm."
                ),
                mime_type="application/json",
                extensions=declare_discovery_extension(
                    input={
                        "asset_id": "FAB-TW-TSMC",
                        "lat": 24.78,
                        "lng": 120.99,
                        "asset_type": "SMELTER",
                        "commodity": "SEMICONDUCTOR",
                    },
                    body_type="json",
                    output=OutputConfig(
                        example={
                            "asset_id": "FAB-TW-TSMC",
                            "trade_action": "CLEAR",
                            "hazard_score": 0.14,
                        }
                    ),
                ),
            ),
            "POST /api/v1/bazaar/assess-route": RouteConfig(
                accepts=_accepts("$0.015"),
                description=(
                    "Evaluates an end-to-end multi-waypoint supply chain route (Mine -> Port -> Fab) "
                    "for seismic hazard disruption and tsunami/faultline transit risk."
                ),
                mime_type="application/json",
                extensions=declare_discovery_extension(
                    input={
                        "waypoints": [
                            {"asset_id": "MINE-CL-ATACAMA", "lat": -23.50, "lng": -68.25, "asset_type": "MINE", "commodity": "LITHIUM"},
                            {"asset_id": "FAB-TW-TSMC", "lat": 24.78, "lng": 120.99, "asset_type": "SMELTER", "commodity": "SEMICONDUCTOR"},
                        ]
                    },
                    body_type="json",
                    output=OutputConfig(
                        example={
                            "route_action": "CLEAR",
                            "waypoint_count": 2,
                        }
                    ),
                ),
            ),
            "POST /api/v1/bazaar/catbond-triggers": RouteConfig(
                accepts=_accepts("$0.010"),
                description=(
                    "Parametric Earthquake Cat-Bond Oracle: evaluates USGS real-time reviewed seismic events "
                    "against parametric payout magnitude triggers."
                ),
                mime_type="application/json",
                extensions=declare_discovery_extension(
                    input={"trigger_mag": 6.5, "days_back": 60, "require_reviewed": True},
                    body_type="json",
                    output=OutputConfig(
                        example={
                            "oracle_type": "PARAMETRIC_CAT_BOND_EARTHQUAKE",
                            "active_triggers_count": 0,
                            "triggers": [],
                        }
                    ),
                ),
            ),
        }
        app.add_middleware(PaymentMiddlewareASGI, routes=routes, server=server)
        return True
    except Exception as exc:
        logger.warning("Skipping Bazaar x402 middleware setup: %s", exc)
        return False
