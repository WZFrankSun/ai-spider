import json
import re
from dataclasses import dataclass, field
from ipaddress import ip_address
from secrets import compare_digest
from typing import get_args

from fastapi import Header

from .errors import ErrorCode, api_error
from .schemas import ProductAddedBy


PREFIX = "/api/workbuddy/v1"


@dataclass(frozen=True)
class PilotOperator:
    id: str
    added_by: str
    token: str = field(repr=False)

    @property
    def requested_by(self) -> str:
        return "workbuddy:" + self.id


class PilotAccess:
    def __init__(self, raw_operators: str, allowed_ips: tuple[str, ...]):
        try:
            data = json.loads(raw_operators)
            self.allowed_ips = {ip_address(ip) for ip in allowed_ips}
            self.operators = [PilotOperator(id, value["added_by"], value["token"]) for id, value in data.items()]
            if not self.operators or len({row.token for row in self.operators}) != len(self.operators):
                raise ValueError
            # 与录入接口使用同一份名单，避免账号通过鉴权后无法确认录入。
            allowed_names = get_args(ProductAddedBy)
            for row in self.operators:
                if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", row.id)
                        or row.added_by not in allowed_names
                        or not re.fullmatch(r"[a-zA-Z0-9_-]{24,128}", row.token)):
                    raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError("Invalid WorkBuddy pilot operators or device IPs") from None

    def permits(self, host: str, path: str) -> bool:
        try:
            ip = ip_address(host)
        except ValueError:
            return False
        return ip.is_loopback or (ip in self.allowed_ips and path.startswith(PREFIX + "/"))

    async def require(self, authorization: str = Header(default="")) -> PilotOperator:
        scheme, _, supplied = authorization.partition(" ")
        if scheme.lower() == "bearer":
            for operator in self.operators:
                if compare_digest(supplied.encode(), operator.token.encode()):
                    return operator
        raise api_error(401, ErrorCode.UNAUTHORIZED, "缺少或无效的试用凭据")
