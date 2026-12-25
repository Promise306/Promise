import re
import unicodedata
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from app.models import Game, RouteName
from app.tools import Call

GAME_ALIASES: dict[Game, str] = {
    "valorant": r"无畏契约|(?<![a-z])(?:valorant|瓦)(?![a-z])",
    "lol": r"英雄联盟|(?<![a-z])lol(?![a-z])",
    "apex": r"(?<![a-z])apex(?![a-z])",
    "hok": r"王者荣耀|王者|(?<![a-z])hok(?![a-z])",
}
ORDER_CODE = re.compile(r"(?<![a-z\d])dq[-\s]?(\d{4})(?![a-z\d])", re.ASCII)
BUDGET = re.compile(
    r"(?P<bound>低于|小于|不超过|不高于|最多|上限|预算(?:在|为|是)?|¥)"
    r"\s*(?:¥\s*)?(?P<explicit>\d{1,5}(?:\.\d+)?)(?![\d.])|"
    r"(?<![\d.])(?P<amount>\d{1,5}(?:\.\d+)?)\s*(?:元|块)"
)
COUNT = re.compile(r"订单(?:量|数|总数|有多少)|多少(?:笔|单|个订单)|几[笔单]|单量")
AMOUNT = re.compile(
    r"已完成(?:的)?(?:订单|单子)?(?:总)?(?:金额|流水|成交额)|"
    r"完成(?:的)?订单(?:总)?(?:金额|流水)|(?:完单|结单)(?:总)?(?:金额|流水)"
)
RECOMMEND = re.compile(r"找|推荐|陪玩|陪练|双排|三排|队友|开黑|上分|预算")
ORDER = re.compile(r"订单|单号|预约状态")


def parse_budget(message: str) -> int | None:
    match = BUDGET.search(message)
    if match is None:
        return None
    amount = Decimal(match["explicit"] or match["amount"])
    if match["bound"] in {"低于", "小于"}:
        limit = int(amount.to_integral_value(rounding=ROUND_CEILING)) - 1
    else:
        limit = int(amount.to_integral_value(rounding=ROUND_FLOOR))
    return limit if 1 <= limit <= 10000 else None


ALIASES = ("小满", "Echo", "阿洛", "Rookie芽", "小鲸", "Zeta", "蓝羽", "小柚", "十六", "North")
SPEND = re.compile(r"消费|花费|账单|支出|花了多少(?!.*dq)|总共花|我的.*(?:多少单|几单|几笔|订单量)")
PLATFORM = re.compile(r"平台|全站|运营|报表|营收|流水|成交额")
RECOMMEND_ACTION = re.compile(r"推荐|陪练|开黑|双排|找.*(?:陪玩|搭子|队友)|预算")
AMBIGUOUS = re.compile(
    r"查|帮我看看|多少|看一看|看下|看看|那[单个]|上次|这个|来一个|多少钱|那个|历史记录"
)
RANGE = re.compile(
    r"(\d+)\s*天|七天|三十天|一周|这周|上周|本月|月内|昨天|今天|个月|去年|今年|最近|近期"
)


def normalize(message: str) -> str:
    return unicodedata.normalize("NFKC", message).lower()


def is_mixed(message: str) -> bool:
    text = normalize(message)
    single = bool(
        ORDER_CODE.search(text)
        or re.search(
            r"订单详情|(?:看|查|查一下|查询)(?:我的)?订单(?![数总量])|订单状态|单号|预约状态", text
        )
    )
    spend = bool(SPEND.search(text) and not ORDER_CODE.search(text)) or bool(
        re.search(r"(?:再|和|顺便|同时|以及).*?(?:消费|账单)", text)
    )
    stats = bool(PLATFORM.search(text) or AMOUNT.search(text) or COUNT.search(text) and not spend)
    rec = bool(RECOMMEND_ACTION.search(text) or re.search(r"陪玩资料|陪玩详情|看.*段位", text))
    if rec and re.search(r"上次|历史订单|我的订单", text):
        return True
    return (
        sum([single, spend, stats, rec]) > 1
        or len(ORDER_CODE.findall(text)) > 1
        or len([a for a in ALIASES if a.lower() in text]) > 1
        or len([g for g, pattern in GAME_ALIASES.items() if re.search(pattern, text)]) > 1
        or bool(re.search(r"7\s*天.*30\s*天|30\s*天.*7\s*天", text))
    )


def rule_route(message: str) -> RouteName:
    text = normalize(message)
    if is_mixed(text):
        return "clarify"
    if ORDER_CODE.search(text) or (SPEND.search(text) and not PLATFORM.search(text)):
        return "order"
    if COUNT.search(text) or AMOUNT.search(text) or PLATFORM.search(text) or "统计" in text:
        return "analytics"
    if ORDER.search(text):
        return "order"
    if (
        RECOMMEND.search(text)
        or "搭子" in text
        or any(re.search(p, text) for p in GAME_ALIASES.values())
        or any(a.lower() in text for a in ALIASES)
    ):
        return "recommendation"
    return "clarify" if AMBIGUOUS.search(text) else "help"


def rule_calls(agent: str, message: str) -> list[Call]:
    text = normalize(message)
    game = next((g for g, p in GAME_ALIASES.items() if re.search(p, text)), None)
    week = bool(re.search(r"(?<!\d)7\s*天|七天|一周", text))
    month = bool(re.search(r"(?<!\d)30\s*天|三十天", text))
    days = (7 if week else 30) if week ^ month else None
    if agent == "recommendation":
        alias = next((a for a in ALIASES if a.lower() in text), None)
        if alias and not RECOMMEND_ACTION.search(text):
            return [Call("companion_detail", {"alias": alias})]
        budget = parse_budget(text)
        if game and budget:
            return [Call("search_companions", {"game": game, "budget_yuan": budget})]
    if agent == "order":
        if order := ORDER_CODE.search(text):
            return [Call("order_detail", {"order_code": f"DQ-{order[1]}"})]
        if SPEND.search(text) and (days or not RANGE.search(text)):
            return [Call("spending_history", {"days": days})]
    if agent == "analytics" and days:
        return [
            Call(name, {"days": days, "game": game})
            for name, pattern in (("order_count", COUNT), ("completed_amount", AMOUNT))
            if pattern.search(text)
        ]
    return []


def validate_grounding(agent: str, message: str, call: Call) -> None:
    """Reject syntactically valid arguments the user did not provide."""
    text = normalize(message)
    if agent == "recommendation":
        alias = next((name for name in ALIASES if name.lower() in text), None)
        if call.name == "companion_detail":
            if alias is None or call.args.get("alias", "").casefold() != alias.casefold():
                raise ValueError("profile alias not grounded")
            return
        games = [game for game, pattern in GAME_ALIASES.items() if re.search(pattern, text)]
        budget = parse_budget(text)
        if (
            len(games) != 1
            or budget is None
            or call.args.get("game") != games[0]
            or call.args.get("budget_yuan") != budget
        ):
            raise ValueError("search filters not grounded")
        return
    if agent == "order":
        codes = [f"DQ-{match[1]}" for match in ORDER_CODE.finditer(text)]
        if call.name == "order_detail":
            if len(codes) != 1 or call.args.get("order_code") != codes[0]:
                raise ValueError("order code not grounded")
            return
        valid_spending = bool(SPEND.search(text)) and not PLATFORM.search(text)
        if re.search(r"上周|昨天|今天|本月|这个月|上个月|近期|最近消费", text):
            valid_spending = False
        if len(codes) > 0 or not valid_spending:
            raise ValueError("spending intent not grounded")
        days = (
            7
            if re.search(r"近7天|最近7天|过去7天|前七日|近七天|最近七天|过去七天", text)
            else 30
            if re.search(r"近30天|最近30天|过去30天|近三十天", text)
            else None
        )
        if call.args.get("days") != days or (
            days is None and RANGE.search(text) and not re.search(r"全部|所有|历史|至今|累计", text)
        ):
            raise ValueError("spending window not grounded")
        return
    if agent == "analytics":
        days = (
            7
            if re.search(
                r"近\s*7\s*天|最近\s*7\s*天|过去\s*7\s*天|前七日|近七天|最近七天|过去七天|一周",
                text,
            )
            else 30
            if re.search(r"近\s*30\s*天|最近\s*30\s*天|过去\s*30\s*天|三十天", text)
            else None
        )
        games = [game for game, pattern in GAME_ALIASES.items() if re.search(pattern, text)]
        count = bool(COUNT.search(text))
        amount = bool(AMOUNT.search(text))
        if re.search(r"营收|流水|成交额", text):
            amount = False
        if days not in (7, 30) or len(games) > 1 or not (count or amount):
            raise ValueError("analytics scope not grounded")
        if (
            call.name == "order_count"
            and not count
            or call.name == "completed_amount"
            and not amount
        ):
            raise ValueError("metric not grounded")
        expected_game = games[0] if games else None
        if call.args != {"days": days, "game": expected_game}:
            raise ValueError("analytics arguments not grounded")
        return
    raise ValueError("unknown agent")
