"""
EIP-712 / ECDSA On-Chain Oracle Attestation Signer
Produces verifiable EVM-compatible typed-data signatures for TradeHazardAttestation
so smart contracts and external trade/EUDR/Cat-Bond systems can verify authenticity.
"""

import os
from typing import Any, Dict, Optional
from eth_account import Account
from eth_account.messages import encode_typed_data


EIP712_DOMAIN = {
    "name": "TradeHazardSeismicOracle",
    "version": "1.0",
    "chainId": 42161,
}

EIP712_TYPES = {
    "TradeHazardAttestation": [
        {"name": "subsystem", "type": "string"},
        {"name": "assetId", "type": "string"},
        {"name": "hazardType", "type": "string"},
        {"name": "severityScoreX10", "type": "uint256"},
        {"name": "tradeAction", "type": "string"},
        {"name": "forceMajeure", "type": "bool"},
        {"name": "eudrCompliant", "type": "bool"},
        {"name": "payloadHash", "type": "string"},
        {"name": "timestamp", "type": "string"},
    ]
}


class EIP712OracleSigner:
    """Signs and verifies TradeHazardAttestation payloads using EIP-712."""

    def __init__(self, private_key: Optional[str] = None):
        env_key = private_key or os.getenv("ORACLE_SIGNER_PRIVATE_KEY")
        if env_key:
            self._account = Account.from_key(env_key)
            self.signer_mode = "ENV_PRIVATE_KEY"
        else:
            self._account = Account.create()
            self.signer_mode = "EPHEMERAL_DEV_KEY"

    @property
    def address(self) -> str:
        return self._account.address

    @staticmethod
    def build_message(
        subsystem: str,
        asset_id: str,
        hazard_type: str,
        severity_score: float,
        trade_action: str,
        force_majeure: bool,
        eudr_compliant: bool,
        payload_hash: str,
        timestamp: str,
    ) -> Dict[str, Any]:
        return {
            "subsystem": subsystem,
            "assetId": asset_id,
            "hazardType": hazard_type,
            "severityScoreX10": int(round(float(severity_score) * 10)),
            "tradeAction": trade_action,
            "forceMajeure": bool(force_majeure),
            "eudrCompliant": bool(eudr_compliant),
            "payloadHash": payload_hash,
            "timestamp": timestamp,
        }

    def sign_attestation(
        self,
        subsystem: str,
        asset_id: str,
        hazard_type: str,
        severity_score: float,
        trade_action: str,
        force_majeure: bool,
        eudr_compliant: bool,
        payload_hash: str,
        timestamp: str,
    ) -> Dict[str, Any]:
        message = self.build_message(
            subsystem=subsystem,
            asset_id=asset_id,
            hazard_type=hazard_type,
            severity_score=severity_score,
            trade_action=trade_action,
            force_majeure=force_majeure,
            eudr_compliant=eudr_compliant,
            payload_hash=payload_hash,
            timestamp=timestamp,
        )
        signable = encode_typed_data(
            domain_data=EIP712_DOMAIN,
            message_types=EIP712_TYPES,
            message_data=message,
        )
        signed = self._account.sign_message(signable)
        sig_hex = signed.signature.hex()
        if not sig_hex.startswith("0x"):
            sig_hex = "0x" + sig_hex

        return {
            "standard": "EIP-712",
            "signer_address": self._account.address,
            "signature": sig_hex,
            "chain_id": EIP712_DOMAIN["chainId"],
            "signer_mode": self.signer_mode,
        }

    @classmethod
    def verify_attestation(
        cls,
        message: Dict[str, Any],
        signature: str,
        expected_signer: str,
    ) -> bool:
        try:
            signable = encode_typed_data(
                domain_data=EIP712_DOMAIN,
                message_types=EIP712_TYPES,
                message_data=message,
            )
            recovered = Account.recover_message(signable, signature=signature)
            return recovered.lower() == expected_signer.lower()
        except Exception:
            return False
