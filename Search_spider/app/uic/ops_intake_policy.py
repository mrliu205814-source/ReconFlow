"""Fail-closed OPS automatic intake policy; direct transport peer is authoritative."""
from __future__ import annotations
import ipaddress
import os
from dataclasses import dataclass
from typing import Mapping

@dataclass(frozen=True)
class OpsIntakePolicy:
    enabled: bool = False
    allowed_sources: tuple = ()
    trusted_proxies: tuple = ()
    source_mode: str = "restricted"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "OpsIntakePolicy":
        env = os.environ if env is None else env
        enabled = env.get("UIC_OPS_AUTO_CREATE_ENABLED", "").lower() in {"1", "true", "yes"}
        mode = env.get("UIC_OPS_SOURCE_MODE", "restricted").strip().lower()
        if mode == "any":
            return cls(enabled=enabled, source_mode=mode)
        if mode != "restricted":
            return cls()
        try:
            networks = lambda key: tuple(ipaddress.ip_network(value.strip(), strict=False)
                                         for value in env.get(key, "").split(",") if value.strip())
            return cls(env.get("UIC_OPS_AUTO_CREATE_ENABLED", "").lower() in {"1", "true", "yes"},
                       networks("UIC_OPS_ALLOWED_SOURCE_CIDRS"), networks("UIC_OPS_TRUSTED_PROXY_CIDRS"))
        except ValueError:
            return cls()

    def allows(self, peer: str | None, headers: Mapping[str, str]) -> bool:
        if self.enabled and self.source_mode == "any":
            return True
        if not self.enabled or not self.allowed_sources:
            return False
        try:
            address = ipaddress.ip_address(peer or "")
            trusted = lambda ip: any(ip in network for network in self.trusted_proxies)
            if trusted(address):
                forwarded = headers.get("X-Forwarded-For", "")
                if not forwarded:
                    return False
                hops = [ipaddress.ip_address(value.strip()) for value in forwarded.split(",")]
                for hop in reversed(hops):
                    if not trusted(address):
                        break
                    address = hop
                if trusted(address):
                    return False
            return any(address in network for network in self.allowed_sources)
        except ValueError:
            return False

    def allows_request(self, request) -> bool:
        transport = request.transport
        peer = transport.get_extra_info("peername") if transport is not None else None
        return self.allows(peer[0] if isinstance(peer, tuple) and peer else None, request.headers)
