"""Network endpoint validation, SSRF protection, and canonical database identity resolution."""
from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
from typing import Any

from config import (
    ACTIVE_SQL_SOURCE_TYPES,
    ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS,
    ATLAS_APPROVED_PRIVATE_HOSTS,
    ATLAS_APPROVED_PRIVATE_NETWORKS,
)
from connectors.sqlalchemy_connector import DATABASE_TYPES

# Always-blocked dangerous / cloud-metadata networks (AWS/GCP/Azure IMDS, unspecified, multicast)
_ALWAYS_BLOCKED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),   # IPv4 link-local & cloud IMDS (169.254.169.254)
    ipaddress.ip_network("0.0.0.0/8"),        # Unspecified / current network
    ipaddress.ip_network("224.0.0.0/4"),      # IPv4 multicast
    ipaddress.ip_network("240.0.0.0/4"),      # Reserved
    ipaddress.ip_network("fe80::/10"),        # IPv6 link-local
    ipaddress.ip_network("ff00::/8"),         # IPv6 multicast
    ipaddress.ip_network("fd00:ec2::/32"),    # AWS IPv6 IMDS
    ipaddress.ip_network("::/128"),           # IPv6 unspecified
)

_FORBIDDEN_HOST_RE = re.compile(r"[\s/@?#;\"'\x00-\x1f\x7f]|://")
_BLOCKED_METADATA_HOSTNAMES = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
    "instance-data.ec2.internal",
})


class EndpointSecurityError(ValueError):
    """Raised when a database endpoint violates SSRF or protocol security policies."""


def _unwrap_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Unwrap IPv4-mapped IPv6 addresses (e.g. ::ffff:169.254.169.254) so IPv4 rules always apply."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _is_always_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    unwrapped = _unwrap_ip(ip_obj)
    return any(unwrapped.version == net.version and unwrapped in net for net in _ALWAYS_BLOCKED_NETWORKS)


def _is_private_or_loopback_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    unwrapped = _unwrap_ip(ip_obj)
    return bool(unwrapped.is_private or unwrapped.is_loopback)


def _is_ip_in_approved_networks(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    approved_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    unwrapped = _unwrap_ip(ip_obj)
    return any(unwrapped.version == net.version and unwrapped in net for net in approved_networks)


def _extract_hostname_for_ip_check(host: str, dialect: str) -> str:
    raw = (host or "").strip()
    if dialect == "mssql":
        # Strip SQL Server named instance suffix (e.g. "server\SQLEXPRESS" or "localhost\MSSQLSERVER")
        if raw.casefold().startswith(("lpc:", "np:", "tcp:")):
            raw = raw.split(":", 1)[1]
        if "\\" in raw:
            raw = raw.split("\\", 1)[0]
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    return raw.strip()


def validate_database_endpoint(
    dialect: str,
    host: str,
    port: int,
    database_name: str,
    *,
    allow_private_endpoints: bool | None = None,
    allowed_protocols: set[str] | frozenset[str] | None = None,
    approved_private_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] | None = None,
    approved_private_hosts: frozenset[str] | None = None,
    resolve_dns: bool = True,
) -> dict[str, Any]:
    """Validate database protocol, host, port, and resolved IPv4/IPv6 addresses against SSRF policies.

    - Always blocks cloud metadata (IPv4 & IPv6 IMDS), link-local, multicast, and unspecified ranges.
    - Unwraps IPv4-mapped IPv6 addresses (e.g. ::ffff:169.254.169.254) to prevent bypasses.
    - Supports explicit administrator-approved private CIDRs/hostnames even when global private
      endpoints are disabled.
    - Never logs or returns credentials.
    """
    clean_dialect = (dialect or "").strip().lower()
    if clean_dialect == "postgres":
        clean_dialect = "postgresql"
    default_network_protocols = frozenset(
        k for k, v in DATABASE_TYPES.items() if v.get("host")
    )
    protocols = allowed_protocols if allowed_protocols is not None else default_network_protocols
    if clean_dialect not in DATABASE_TYPES or clean_dialect not in protocols:
        raise EndpointSecurityError("Unsupported or disabled database protocol.")

    kind = DATABASE_TYPES[clean_dialect]
    clean_db = (database_name or "").strip()
    if not clean_db or any(ord(c) < 32 or ord(c) == 127 for c in clean_db):
        raise EndpointSecurityError("Invalid database name.")

    try:
        port_int = int(port or 0)
    except (TypeError, ValueError) as exc:
        raise EndpointSecurityError("Database port must be a valid integer.") from exc
    if not (0 <= port_int <= 65535):
        raise EndpointSecurityError("Database port must be between 0 and 65535.")

    clean_host = (host or "").strip()
    if not kind["host"]:
        # Local file-based dialect (sqlite/duckdb) is already bounded by ATLAS_LOCAL_DATABASE_ROOTS.
        return {
            "dialect": clean_dialect,
            "host": "",
            "port": 0,
            "database_name": clean_db,
            "resolved_ips": [],
        }

    if not clean_host:
        raise EndpointSecurityError("Database host is required.")
    if _FORBIDDEN_HOST_RE.search(clean_host):
        raise EndpointSecurityError("Database host contains forbidden characters or URL schemes.")

    host_only = _extract_hostname_for_ip_check(clean_host, clean_dialect)
    if not host_only:
        raise EndpointSecurityError("Database host is invalid.")
    if host_only.casefold() in _BLOCKED_METADATA_HOSTNAMES:
        raise EndpointSecurityError("Target database host is blocked by security policy.")

    allow_private = (
        ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS
        if allow_private_endpoints is None
        else bool(allow_private_endpoints)
    )
    eff_approved_nets = (
        ATLAS_APPROVED_PRIVATE_NETWORKS
        if approved_private_networks is None
        else approved_private_networks
    )
    eff_approved_hosts = (
        ATLAS_APPROVED_PRIVATE_HOSTS
        if approved_private_hosts is None
        else approved_private_hosts
    )
    host_is_approved = host_only.lower().rstrip(".") in eff_approved_hosts

    resolved_ips: list[str] = []
    # Check literal IP (IPv4, IPv6, or IPv4-mapped IPv6) first
    literal_ip = None
    try:
        literal_ip = ipaddress.ip_address(host_only)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_always_blocked_ip(literal_ip):
            raise EndpointSecurityError("Target database IP address is blocked by security policy.")
        if not allow_private and _is_private_or_loopback_ip(literal_ip):
            if not (host_is_approved or _is_ip_in_approved_networks(literal_ip, eff_approved_nets)):
                raise EndpointSecurityError("Private or loopback database endpoints are not permitted.")
        resolved_ips.append(str(_unwrap_ip(literal_ip)))
    elif resolve_dns:
        # Resolve DNS to inspect ALL destination IPv4/IPv6 addresses (prevents DNS rebinding / dual-stack bypass).
        if not allow_private and not host_is_approved and host_only.casefold() in {"localhost", "localhost.localdomain"}:
            raise EndpointSecurityError("Private or loopback database endpoints are not permitted.")
        try:
            infos = socket.getaddrinfo(host_only, port_int or kind["port"] or None, type=socket.SOCK_STREAM)
            for info in infos:
                ip_str = info[4][0]
                ip_obj = ipaddress.ip_address(ip_str.split("%", 1)[0])
                if _is_always_blocked_ip(ip_obj):
                    raise EndpointSecurityError("Resolved database IP address is blocked by security policy.")
                if not allow_private and _is_private_or_loopback_ip(ip_obj):
                    if not (host_is_approved or _is_ip_in_approved_networks(ip_obj, eff_approved_nets)):
                        raise EndpointSecurityError("Resolved private or loopback database IP is not permitted.")
                norm_ip = str(_unwrap_ip(ip_obj))
                if norm_ip not in resolved_ips:
                    resolved_ips.append(norm_ip)
        except EndpointSecurityError:
            raise
        except OSError:
            # Unresolvable host will fail cleanly at connection time; do not leak DNS details.
            pass

    effective_port = port_int or int(kind["port"] or 0)
    return {
        "dialect": clean_dialect,
        "host": clean_host,
        "port": effective_port,
        "database_name": clean_db,
        "resolved_ips": resolved_ips,
    }


def _normalize_canonical_host(host: str, dialect: str) -> str:
    raw = str(host or "").strip().lower()
    if not raw:
        return ""
    if dialect == "mssql" and raw.startswith(("lpc:", "np:", "tcp:")):
        raw = raw.split(":", 1)[1]
    instance_suffix = ""
    if dialect == "mssql" and "\\" in raw:
        raw, inst = raw.split("\\", 1)
        instance_suffix = f"\\{inst.strip()}"
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    raw = raw.rstrip(".")
    if raw in {"localhost", "127.0.0.1", "::1"} or (dialect == "mssql" and raw in {".", "(local)", "(localdb)"}):
        raw = "127.0.0.1"
    return f"{raw}{instance_suffix}"


def _normalize_canonical_schema(schema_name: str, dialect: str, db_name: str) -> str:
    clean = str(schema_name or "").strip().lower()
    if not clean:
        return ""
    if dialect == "mssql" and clean == "dbo":
        return ""
    if dialect == "postgresql" and clean == "public":
        return ""
    if dialect in {"mysql", "mariadb"} and clean == db_name:
        return ""
    return clean


def compute_canonical_db_id(
    org_id: str | None,
    dialect: str,
    host: str,
    port: int | None,
    database_name: str,
    schema_name: str = "",
    *,
    server_identity: str = "",
) -> tuple[str, bool]:
    """Compute a stable, credential-free canonical physical database identifier.

    Returns ``(canonical_db_id, verified_identity)``.
    - Never includes user_id, credentials, or editable display labels.
    - Never relies on database_name alone for remote databases.
    - Normalizes loopback host aliases (localhost/127.0.0.1/::1), dialect aliases,
      and default schema aliases so formatting differences never split cache identity.
    - Sets ``verified_identity=False`` whenever identity cannot be reliably established,
      which automatically disables cross-user schema reuse.
    """
    clean_org = str(org_id or "").strip()
    clean_dialect = str(dialect or "").strip().lower()
    if clean_dialect == "postgres":
        clean_dialect = "postgresql"
    clean_db = str(database_name or "").strip().lower()
    clean_schema = _normalize_canonical_schema(schema_name, clean_dialect, clean_db)
    clean_server = str(server_identity or "").strip().lower()
    clean_host = _normalize_canonical_host(host, clean_dialect)

    if not clean_dialect or not clean_db:
        return "", False

    kind = DATABASE_TYPES.get(clean_dialect)
    requires_host = bool(kind["host"]) if kind else True
    default_port = int(kind["port"] or 0) if kind else 0
    effective_port = int(port or 0) or default_port

    if requires_host:
        if not clean_host and not clean_server:
            return "", False
        endpoint_token = clean_server or f"{clean_host}:{effective_port}"
    else:
        # File-backed SQLite / DuckDB: require resolved non-memory path
        if clean_db in {":memory:", ""}:
            return "", False
        endpoint_token = f"local:{clean_db}"

    # Cross-user reuse requires a concrete organization scope and verified endpoint identity.
    verified = bool(clean_org and endpoint_token)
    raw = "|".join([
        clean_org or "unscoped",
        clean_dialect,
        endpoint_token,
        clean_db,
        clean_schema,
    ])
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"db_{digest}", verified


FILE_PARSER_VERSION = "1.0.0"


def compute_file_content_hash(raw_bytes: bytes) -> str:
    """Compute canonical SHA-256 content hash for uploaded Excel/CSV bytes."""
    return hashlib.sha256(raw_bytes or b"").hexdigest()


def compute_canonical_file_id(
    org_id: str | None,
    file_ext: str,
    file_hash: str,
    *,
    parser_version: str = FILE_PARSER_VERSION,
) -> tuple[str, bool]:
    """Compute a stable, filename- and user-independent canonical file datasource identity.

    Returns ``(canonical_file_id, verified_identity)``.
    - Uses SHA-256 file content hash + normalized extension + parser version + org_id.
    - Never includes filename, upload UUID, local file path, mtime, or employee user_id.
    - Different organizations always produce different canonical identities.
    - Same filename with different content always produces a different canonical identity.
    """
    clean_org = str(org_id or "").strip()
    clean_ext = str(file_ext or "").strip().lower()
    if clean_ext and not clean_ext.startswith("."):
        clean_ext = f".{clean_ext}"
    clean_hash = str(file_hash or "").strip().lower()
    clean_parser = str(parser_version or FILE_PARSER_VERSION).strip()

    if not clean_ext or not clean_hash:
        return "", False

    verified = bool(clean_org and clean_ext in {".xlsx", ".xls", ".csv"} and len(clean_hash) >= 16)
    raw = "|".join([
        clean_org or "unscoped",
        "file",
        clean_ext,
        clean_hash,
        f"parser:{clean_parser}",
    ])
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"file_{digest}", verified
