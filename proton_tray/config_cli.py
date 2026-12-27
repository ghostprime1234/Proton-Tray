from __future__ import annotations

import ipaddress
import re

DEFAULT_CLI_CONFIG: dict[str, str] = {
    "netshield": "off",
    "kill-switch": "off",
    "port-forwarding": "off",
    "custom-dns": "off",
    "vpn-accelerator": "on",
    "moderate-nat": "off",
    "ipv6": "on",
    "anonymous-crash-reports": "on",
}

_TABLE_LINE_RE = re.compile(r"^\s*([a-z0-9-]+)\s{2,}(.+?)\s*$")


def parse_protonvpn_config(output: str) -> dict[str, str]:
    """Parse `protonvpn config list` tabular output into a settings dict."""
    parsed: dict[str, str] = {}
    for line in output.splitlines():
        if not line.strip() or line.lstrip().startswith(("Setting", "---", "Use ")):
            continue
        match = _TABLE_LINE_RE.match(line)
        if not match:
            continue
        key, value = match.group(1).strip(), match.group(2).strip()
        if key in DEFAULT_CLI_CONFIG:
            parsed[key] = value
    return parsed


def parse_active_proton_connection(nmcli_output: str) -> str | None:
    """Return the active ProtonVPN connection name from `nmcli -t ... connection show --active`."""
    for line in nmcli_output.splitlines():
        parts = line.split(":")
        if len(parts) < 4:
            continue
        name, conn_type, _device, state = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
        if state == "activated" and conn_type == "wireguard" and "proton" in name.lower():
            return name
    return None


def validate_dns_list(raw: str) -> tuple[bool, list[str], str]:
    """Validate comma- or whitespace-separated IPv4/IPv6 DNS server addresses."""
    tokens = [tok.strip() for tok in re.split(r"[,\s]+", raw.strip()) if tok.strip()]
    if not tokens:
        return False, [], "Enter at least one DNS server IP address."

    validated: list[str] = []
    for token in tokens:
        try:
            addr = ipaddress.ip_address(token)
        except ValueError:
            return False, [], f"Invalid IP address: {token}"
        if addr.is_unspecified or addr.is_multicast:
            return False, [], f"Unsupported DNS IP address: {token}"
        validated.append(str(addr))

    return True, validated, ""