"""Refuses cloud-metadata / link-local targets. Used when an application is registered AND again when a task starts (DNS can change)."""
from __future__ import annotations

import ipaddress
import socket

EXTRA_BLOCKED = {"100.100.100.200", "192.0.0.192"}  # Alibaba and Oracle metadata endpoints
_IMDS_V6 = ipaddress.ip_network("fd00:ec2::/32")  # AWS IPv6 metadata


def _is_ip(v: str) -> bool:
    try:
        ipaddress.ip_address(v.split("%")[0])
        return True
    except ValueError:
        return False


def refuse_metadata_host(host: str) -> None:
    """Local apps (localhost, LAN) are legitimate targets; cloud metadata and link-local ranges are never."""
    h = host.strip("[]").rstrip(".").lower()
    bad = False
    candidates: list[str] = []
    try:
        candidates.append(h if ":" in h else socket.inet_ntoa(socket.inet_aton(h)))  # decimal / hex / short forms of IPv4
    except (OSError, ValueError):
        candidates.append(h)
    if not any(c.replace(".", "").replace(":", "").isalnum() and _is_ip(c) for c in candidates):
        if h in {"metadata.google.internal", "metadata"}:
            bad = True
        else:  # a name that resolves to a link-local address is just as bad (DNS pointing at the metadata service)
            try:
                candidates = [str(i[4][0]) for i in socket.getaddrinfo(h, None)]
            except OSError:
                candidates = []
    for c in candidates:
        if _is_ip(c):
            ip = ipaddress.ip_address(c.split("%")[0])
            bad = bad or ip.is_link_local or ip.is_unspecified or ip.is_multicast or str(ip) in EXTRA_BLOCKED or ip in _IMDS_V6
    if bad:
        raise ValueError("link-local, metadata and unspecified addresses are not allowed")
