from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Role = Literal["player", "admin"]
Game = Literal["valorant", "lol", "apex", "hok"]
RouteName = Literal["recommendation", "order", "analytics", "help", "clarify"]
Metric = Literal["order_count", "completed_amount", "both"]
Money = Annotated[int, Field(ge=1, le=10000, strict=True)]
OrderCode = Annotated[str, StringConstraints(pattern=r"^DQ-[0-9]{4}$")]

GAMES: dict[Game, str] = {
    "valorant": "无畏契约",
    "lol": "英雄联盟",
    "apex": "Apex 英雄",
    "hok": "王者荣耀",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Identity(StrictModel):
    id: int
    username: str
    display_name: str
    role: Role


class Login(StrictModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]


class ChatInput(StrictModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class Route(StrictModel):
    route: RouteName


class Search(StrictModel):
    game: Game
    budget_yuan: Money


class Profile(StrictModel):
    alias: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9一-龥]{1,32}$")]


class OrderLookup(StrictModel):
    order_code: OrderCode


class Spending(StrictModel):
    days: Literal[7, 30] | None = None


class Window(StrictModel):
    days: Literal[7, 30]
    game: Game | None = None


class Analytics(Window):
    metric: Metric
