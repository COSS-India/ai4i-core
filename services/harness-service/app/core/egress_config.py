"""Tool egress settings, shared by harness and the Python tool runner
(app/python_runner/): both send tool traffic through the egress guard
(app/gateway/services/egress.py) and refuse to start without its second barrier."""

import logging
from typing import Optional

from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)

LOCAL_ENVIRONMENTS = frozenset({"development", "local", "test"})


class EgressSettings(BaseSettings):
    # Required: a missing ENVIRONMENT must not count as local and skip the egress checks.
    environment: str
    # Comma list of `host` or `host:port` that skip the egress IP check and may
    # use http. Outside a local environment each entry needs a port.
    egress_allow_hosts: str = ""
    # Extra comma list of CIDRs to deny (cluster pod/service ranges).
    egress_deny_cidrs: str = ""
    # Forward proxy for all upstream tool traffic. Required unless ENVIRONMENT is local.
    egress_proxy_url: Optional[str] = None
    # false lets a non-local ENVIRONMENT start without EGRESS_PROXY_URL; tool traffic
    # is then guarded only by the in-process egress check, and EGRESS_DENY_CIDRS must
    # be set. Use until a proxy exists.
    egress_proxy_required: bool = True
    # Hard cap on bytes read from an upstream tool response.
    upstream_max_response_bytes: int = 2 * 1024 * 1024

    @property
    def is_local_environment(self) -> bool:
        return self.environment.strip().lower() in LOCAL_ENVIRONMENTS

    @property
    def requires_egress_proxy(self) -> bool:
        return self.egress_proxy_required and not self.is_local_environment

    @property
    def egress_allow_host_set(self) -> frozenset[str]:
        return frozenset(h.strip().lower() for h in self.egress_allow_hosts.split(",") if h.strip())

    @property
    def egress_deny_cidr_list(self) -> list[str]:
        return [c.strip() for c in self.egress_deny_cidrs.split(",") if c.strip()]


def _has_port(entry: str) -> bool:
    host, _, port = entry.rpartition(":")
    return bool(host) and port.isdigit()


def check_egress_settings(cfg: EgressSettings) -> None:
    """Refuse to start a non-local environment whose tool egress has no second barrier.

    Without EGRESS_PROXY_URL the in-process check is the only guard, and it allows
    cluster addresses that sit in public IP space unless EGRESS_DENY_CIDRS lists them.
    EGRESS_ALLOW_HOSTS (hosts that skip the IP check) must name a port outside a local
    environment, so an entry opens one in-cluster service and not every port on a host.
    """
    allow_hosts = sorted(cfg.egress_allow_host_set)
    if allow_hosts:
        if not cfg.is_local_environment:
            portless = [h for h in allow_hosts if not _has_port(h)]
            if portless:
                raise RuntimeError(
                    f"EGRESS_ALLOW_HOSTS entries need a port when ENVIRONMENT={cfg.environment!r}: "
                    + ", ".join(portless)
                )
        logger.warning("EGRESS_ALLOW_HOSTS bypasses the tool egress IP check for: %s", ", ".join(allow_hosts))
    if cfg.is_local_environment:
        return
    if cfg.egress_proxy_url:
        return
    if cfg.requires_egress_proxy:
        raise RuntimeError(f"EGRESS_PROXY_URL is required when ENVIRONMENT={cfg.environment!r}")
    if not cfg.egress_deny_cidr_list:
        raise RuntimeError(
            f"EGRESS_DENY_CIDRS is required when EGRESS_PROXY_REQUIRED=false and ENVIRONMENT={cfg.environment!r}"
        )
    logger.warning(
        "EGRESS_PROXY_REQUIRED is false and EGRESS_PROXY_URL is unset: tool traffic is guarded only by "
        "the in-process egress check and EGRESS_DENY_CIDRS"
    )
