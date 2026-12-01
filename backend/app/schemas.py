"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    """动作回执：旧字段不变，交接/领取上下文平铺在顶层，旧客户端可忽略。"""

    model_config = ConfigDict(extra="allow")

    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    """动作请求：只认 action 的旧调用照常可用，新调用可带交接批号与柜位等字段。

    额外字段保留原名（含中文键），由领域服务按别名读取，路由层不做业务判断。
    """

    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None


class CustodyPayload(BaseModel):
    """交接/领取专用请求：不需要 action，交接批号、柜位、凭据都按别名读取。"""

    model_config = ConfigDict(extra="allow")

    action: str | None = None
    remark: str | None = None
