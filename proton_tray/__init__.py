from __future__ import annotations

from proton_tray.config_cli import (
    DEFAULT_CLI_CONFIG,
    parse_active_proton_connection,
    parse_protonvpn_config,
    validate_dns_list,
)

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_CLI_CONFIG",
    "__version__",
    "parse_active_proton_connection",
    "parse_protonvpn_config",
    "validate_dns_list",
]