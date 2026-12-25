"""Centralized, fail-closed enterprise security configuration and startup validation.

Deployment profiles (controlled via ATLAS_ENV or ATLAS_SECURITY_PROFILE):
  - development / local: local dev convenience (registry enforcement optional, private DB endpoints allowed).
  - production / enterprise: fail-closed defaults:
      * ATLAS_ENFORCE_DB_REGISTRY defaults to True
      * ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS defaults to False (explicit ATLAS_APPROVED_PRIVATE_ENDPOINTS allowlist supported)
      * ATLAS_REQUIRE_RLS_CONTEXT defaults to True (on PostgreSQL)
      * Strong APP_SECRET_KEY (>= 32 chars) mandatory

Never silently downgrades security on typos or invalid boolean values.
Never logs or exposes secret values.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import os
import re
from typing import Any

VALID_PROFILES = frozenset({"development", "local", "production", "enterprise"})
STRICT_PROFILES = frozenset({"production", "enterprise"})

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

# Always-blocked networks that may NEVER be added to ATLAS_APPROVED_PRIVATE_ENDPOINTS
_FORBIDDEN_ALLOWLIST_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),   # IPv4 link-local / Cloud IMDS
    ipaddress.ip_network("0.0.0.0/8"),        # Unspecified
    ipaddress.ip_network("224.0.0.0/4"),      # Multicast
    ipaddress.ip_network("240.0.0.0/4"),      # Reserved
    ipaddress.ip_network("fe80::/10"),        # IPv6 link-local
    ipaddress.ip_network("ff00::/8"),         # IPv6 multicast
    ipaddress.ip_network("fd00:ec2::/32"),    # AWS IPv6 IMDS
    ipaddress.ip_network("::/128"),           # IPv6 unspecified
)

_FORBIDDEN_HOST_RE = re.compile(r"[\s/@?#;\"'\x00-\x1f\x7f]|://")


class SecurityConfigError(RuntimeError):
    """Raised when security configuration is invalid, inconsistent, or unsafe for the active profile."""


def parse_strict_bool(name: str, raw: str | None, *, default: bool) -> bool:
    """Strictly parse a boolean environment variable; reject invalid values instead of silently downgrading."""
    if raw is None or raw.strip() == "":
        return default
    norm = raw.strip().lower()
    if norm in _TRUE_VALUES:
        return True
    if norm in _FALSE_VALUES:
        return False
    raise SecurityConfigError(
        f"Invalid boolean value for {name}: expected one of true/false/1/0/yes/no/on/off."
    )


def parse_approved_private_endpoints(raw: str | None) -> tuple[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...], frozenset[str]]:
    """Parse ATLAS_APPROVED_PRIVATE_ENDPOINTS into validated (CIDR networks, exact hostnames).

    Rejects malformed entries and always-blocked cloud metadata / link-local ranges.
    """
    if not raw or not raw.strip():
        return (), frozenset()
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    hosts: set[str] = set()
    for token in raw.split(","):
        item = token.strip()
        if not item:
            continue
        # Try CIDR or single IP first (CIDR contains '/')
        try:
            net = ipaddress.ip_network(item, strict=False)
            for forbidden in _FORBIDDEN_ALLOWLIST_NETWORKS:
                if net.version == forbidden.version and net.overlaps(forbidden):
                    raise SecurityConfigError(
                        "ATLAS_APPROVED_PRIVATE_ENDPOINTS may not include cloud metadata, link-local, or multicast ranges."
                    )
            networks.append(net)
            continue
        except ValueError:
            pass
        if _FORBIDDEN_HOST_RE.search(item):
            raise SecurityConfigError(
                "Invalid entry in ATLAS_APPROVED_PRIVATE_ENDPOINTS: forbidden characters."
            )
        # Otherwise treat as exact lowercase hostname
        clean_host = item.lower().rstrip(".")
        if clean_host in {"metadata.google.internal", "metadata.goog", "metadata", "instance-data", "instance-data.ec2.internal"}:
            raise SecurityConfigError(
                "ATLAS_APPROVED_PRIVATE_ENDPOINTS may not include cloud metadata hostnames."
            )
        hosts.add(clean_host)
    return tuple(networks), frozenset(hosts)


@dataclass(frozen=True)
class SecurityConfig:
    profile: str
    is_strict: bool
    enforce_db_registry: bool
    allow_private_db_endpoints: bool
    approved_private_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]
    approved_private_hosts: frozenset[str]
    require_rls_context: bool
    allow_insecure_defaults: bool
    secret_key_configured: bool


def load_security_config(env: dict[str, str] | None = None) -> SecurityConfig:
    """Load and validate centralized security configuration from environment variables."""
    src = os.environ if env is None else env
    raw_profile = (src.get("ATLAS_SECURITY_PROFILE") or src.get("ATLAS_ENV") or "development").strip().lower()
    if raw_profile not in VALID_PROFILES:
        raise SecurityConfigError(
            f"Invalid ATLAS_ENV / ATLAS_SECURITY_PROFILE '{raw_profile}'. "
            f"Must be one of: {', '.join(sorted(VALID_PROFILES))}."
        )
    is_strict = raw_profile in STRICT_PROFILES

    allow_insecure = parse_strict_bool(
        "ATLAS_ALLOW_INSECURE_DEFAULTS",
        src.get("ATLAS_ALLOW_INSECURE_DEFAULTS"),
        default=False,
    )
    enforce_registry = parse_strict_bool(
        "ATLAS_ENFORCE_DB_REGISTRY",
        src.get("ATLAS_ENFORCE_DB_REGISTRY"),
        default=is_strict,
    )
    allow_private = parse_strict_bool(
        "ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS",
        src.get("ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS"),
        default=(not is_strict),
    )
    require_rls = parse_strict_bool(
        "ATLAS_REQUIRE_RLS_CONTEXT",
        src.get("ATLAS_REQUIRE_RLS_CONTEXT"),
        default=is_strict,
    )
    approved_nets, approved_hosts = parse_approved_private_endpoints(
        src.get("ATLAS_APPROVED_PRIVATE_ENDPOINTS")
    )
    secret_key = (src.get("APP_SECRET_KEY") or "").strip()
    secret_ok = len(secret_key) >= 32

    cfg = SecurityConfig(
        profile=raw_profile,
        is_strict=is_strict,
        enforce_db_registry=enforce_registry,
        allow_private_db_endpoints=allow_private,
        approved_private_networks=approved_nets,
        approved_private_hosts=approved_hosts,
        require_rls_context=require_rls,
        allow_insecure_defaults=allow_insecure,
        secret_key_configured=secret_ok,
    )

    # Fail-closed validation for production/enterprise deployments
    if is_strict and not allow_insecure:
        errors: list[str] = []
        if not secret_ok:
            errors.append("APP_SECRET_KEY must be set to at least 32 characters in production/enterprise mode.")
        if not enforce_registry:
            errors.append("ATLAS_ENFORCE_DB_REGISTRY must be enabled (true) in production/enterprise mode.")
        if allow_private and not (approved_nets or approved_hosts):
            errors.append(
                "ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS=true without ATLAS_APPROVED_PRIVATE_ENDPOINTS is forbidden "
                "in production/enterprise mode. Configure explicit approved CIDRs/hosts instead."
            )
        if errors:
            raise SecurityConfigError("Enterprise security configuration check failed: " + " ".join(errors))

    return cfg
