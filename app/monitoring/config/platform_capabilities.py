from dataclasses import dataclass
from typing import Mapping

from .markets import AMAZON_DOMAINS, ENTRY_COUNTRIES


@dataclass(frozen=True)
class PlatformCapability:
    name: str
    scannable: bool
    countries: tuple[str, ...]
    domains_by_country: Mapping[str, str]


PLATFORM_CAPABILITIES = {
    "amazon": PlatformCapability("Amazon", True, ENTRY_COUNTRIES, AMAZON_DOMAINS),
}

# 保留已知域名，等相应平台的扫描能力落地后再登记。
UNREGISTERED_PLATFORM_DOMAINS = {
    "tiktok": ("tiktok.com",),
    "temu": ("temu.com",),
    "ebay": ("ebay.com", "ebay.de", "ebay.it", "ebay.fr", "ebay.es", "ebay.co.uk", "ebay.pl", "ebay.be"),
    "shein": ("shein.com",),
}


def get_capability(platform: str) -> PlatformCapability | None:
    return PLATFORM_CAPABILITIES.get(platform.strip().lower())
