import re
from urllib.parse import urlsplit

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from app.monitoring.config.platform_capabilities import get_capability


class DemoResultRequest(BaseModel):
    result: Literal["healthy", "inventory_risk", "technical_failure"]


class ScanBatchRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    product_ids: list[Annotated[str, Field(min_length=1, max_length=120)]] | None = None
    requested_by: str = Field(default="", max_length=120)
    enqueue_if_busy: bool = False


class ProductBatchDeleteRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    product_ids: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_ids(self):
        if len(set(self.product_ids)) != len(self.product_ids):
            raise ValueError("商品 ID 不能重复")
        return self


def amazon_asin(url: str) -> str:
    result = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)", urlsplit(url).path, re.I)
    return result[1].upper() if result else ""


class ProductEntryFields(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    platform: str = Field(min_length=1, max_length=80)
    store_code: Literal["H1-A1", "H2-A1", "H4-A1"]
    country: str = ""
    asin: str = Field(default="", max_length=10)
    sku: str = Field(min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=255)
    url: str = Field(min_length=1, max_length=4096)

    @model_validator(mode="after")
    def validate_market(self):
        self.platform = self.platform.lower()
        capability = get_capability(self.platform)
        if capability is None or not capability.scannable:
            raise PydanticCustomError("product_unsupported_platform", "该平台暂未开放商品监控")
        if not self.country:
            raise ValueError("请选择站点信息，站点决定配送邮编")
        expected_domain = capability.domains_by_country.get(self.country)
        if self.country not in capability.countries or not expected_domain:
            raise ValueError("请选择有效站点")
        url = urlsplit(self.url)
        host = url.hostname or ""
        if url.scheme != "https" or not host or url.username is not None or url.port is not None:
            raise ValueError("请填写有效的 HTTPS 商品链接")
        if host != expected_domain and not host.endswith("." + expected_domain):
            raise ValueError("链接域名与所选平台或站点不一致")
        if url.path in ("", "/"):
            raise ValueError("请填写商品详情页链接")
        if self.platform == "amazon":
            asin = amazon_asin(self.url)
            if not asin or (self.asin and self.asin.upper() != asin):
                raise ValueError("ASIN 与 Amazon 商品链接不一致")
            self.asin = asin
        return self


ProductAddedBy = Literal["Frank", "Lvy", "Nova", "Drake", "Katie", "Rocky"]


class ProductEntryRequest(ProductEntryFields):
    added_by: ProductAddedBy
