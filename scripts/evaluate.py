"""Benchmark an isolated FastAPI server over localhost. See README for the protocol."""

import argparse
import asyncio
import hashlib
import json
import math
import socket
import tempfile
from collections import Counter
from pathlib import Path
from time import perf_counter

import httpx
import uvicorn

from app.config import Settings
from app.intent import VERSIONS, DeepSeekClassifier, Prompts
from app.main import create_app
from app.models import GAMES
from app.tools import replies
from scripts.mock import offline_client

ROOT = Path(__file__).resolve().parents[1]


def dataset(split):
    file = ROOT / "eval" / f"{split}.jsonl"
    rows = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]
    size = 7 if split == "dev" else 3
    assert Counter(row["group"] for row in rows) == {
        group: size * (2 if i < 3 else 1)
        for i, group in enumerate(
            ("recommendation", "order", "analytics", "ambiguous", "similar", "multi", "unrelated")
        )
    }
    return rows, hashlib.sha256(file.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def verify_card(case, card):
    if card.get("kind") != case["result"]:
        return False
    tools = case["tools"]
    if not tools:
        return True
    args = next(iter(tools.values()))
    if "order_detail" in tools:
        return case["result"] == "order_unavailable" or card["order"]["code"] == args["order_code"]
    if "spending_history" in tools:
        return card["days"] == args["days"] and (card["completed_count"], card["total_cents"]) == (
            1,
            8400,
        )
    if "companion_detail" in tools:
        return card["profile"]["alias"] == args["alias"]
    if "search_companions" in tools:
        inventory = {
            "valorant": [39, 58, 35, 29],
            "lol": [42, 26],
            "hok": [35, 25],
            "apex": [45, 32],
        }
        expected = [p for p in inventory[args["game"]] if p <= args["budget_yuan"]][:3]
        return (
            card["game"] == GAMES[args["game"]]
            and [x["price_yuan"] for x in card["items"]] == expected
        )
    # Fresh fixture, age in days, completed amount in cents. Other states contribute zero.
    orders = [
        ("valorant", 0, 0),
        ("lol", 3, 8400),
        ("apex", 11, 0),
        ("valorant", 1, 5800),
        ("valorant", 6, 5800),
        ("hok", 8, 3500),
        ("apex", 22, 6400),
        ("hok", 33, 2500),
    ]
    amounts = [v for g, d, v in orders if d < args["days"] and args["game"] in (None, g)]
    return (
        card["days"] == args["days"]
        and card["game"] == GAMES.get(args["game"], "全部游戏")
        and card.get("order_count") == (len(amounts) if "order_count" in tools else None)
        and card.get("completed_amount_cents")
        == (sum(amounts) if "completed_amount" in tools else None)
    )


async def measure(client, token, case, mode):
    start = perf_counter()
    first = done = route = classification = None
    ok = False
    calls = []
    card = {}
    reply = ""
    path = mode
    router_path = mode
    event = ""
    async with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": case["message"]},
        headers={"Authorization": "Bearer " + token},
    ) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if line.startswith("event: "):
                event = line[7:]
            if not line.startswith("data: "):
                continue
            elapsed = round((perf_counter() - start) * 1000, 3)
            data = json.loads(line[6:])
            if event == "status":
                if data.get("mode") == "fallback":
                    path = "fallback"
                if data["stage"] == "routed":
                    route = data["agent"]
                    router_path = path
                    classification = data["classification"] if path != "fallback" else None
                if data["stage"] == "querying":
                    calls.append((data["tool"], data["args"]))
            elif event == "delta":
                if first is None:
                    first = elapsed
                reply += data["text"]
            elif event == "result":
                card = data
            elif event == "done":
                ok = data["ok"]
                done = elapsed
    target = case["tools"]
    route_ok = route == case["route"]
    tools_ok = sorted(name for name, _ in calls) == sorted(target)
    args_ok = tools_ok and dict(calls) == target
    result_ok = verify_card(case, card) and bool(reply) and (not target or reply in replies(card))
    return {
        "id": case["id"],
        "path": path,
        "route": route,
        "classification": classification,
        "calls": calls,
        "result": card.get("kind"),
        "route_ok": route_ok,
        "router_path": router_path,
        "classification_ok": classification == case["route"] if classification else None,
        "tools_ok": tools_ok,
        "args_ok": args_ok if target else None,
        "card_ok": result_ok,
        "success": ok and route_ok and args_ok and result_ok,
        "fallback": path == "fallback",
        "first_ms": first,
        "done_ms": done,
    }


def summarize(rows):
    summary = {"n": len(rows)}
    for metric in ("classification_ok", "route_ok", "tools_ok", "args_ok", "success", "fallback"):
        values = [row[metric] for row in rows if row[metric] is not None]
        summary[metric] = {
            "hits": sum(values),
            "n": len(values),
            "pct": round(100 * sum(values) / len(values), 2) if values else None,
        }
    for metric in ("first_ms", "done_ms"):
        values = sorted(row[metric] for row in rows if row[metric] is not None)
        summary[metric] = {
            "n": len(values),
            **{
                f"p{p}": values[math.ceil(p * len(values) / 100) - 1] if values else None
                for p in (50, 95)
            },
        }
    return summary


async def run(mode, version, split, output):
    cases, digest = dataset(split)
    key = Settings().deepseek_api_key if mode == "deepseek" else ""
    if mode == "deepseek" and not key.get_secret_value().strip():
        raise SystemExit("Missing DEEPSEEK_API_KEY in .env. No model evaluation performed.")
    prompts = Prompts.model_validate_json((ROOT / "app/prompts.json").read_bytes())
    prompts.active = version
    rows = []
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "prompts.json"
        path.write_text(prompts.model_dump_json(), encoding="utf-8")
        config = Settings(
            _env_file=None,
            deepseek_api_key=key,
            database_url="sqlite+aiosqlite:///:memory:",
            analytics_database_url="",
            prompt_file=path,
            analytics_limit=100,
            deepseek_model="deepseek-v4-flash",
            deepseek_timeout=8,
            stream_timeout=45,
        )
        provider = None
        if mode in ("mock", "outage"):
            sdk = (
                offline_client()
                if mode == "mock"
                else offline_client(lambda _: httpx.Response(503))
            )
            provider = DeepSeekClassifier(config, sdk)
        app = create_app(config, provider, trace_args=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Server startup failed")
                    await asyncio.sleep(0.01)
                async with httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{sock.getsockname()[1]}",
                    timeout=55,
                    trust_env=False,
                ) as client:
                    tokens = {}
                    for role in ("player", "admin"):
                        login = await client.post(
                            "/api/auth/login", json={"username": role, "password": "duoqueue-demo"}
                        )
                        tokens[role] = login.raise_for_status().json()["access_token"]
                    for case in cases:
                        row = await measure(client, tokens[case["role"]], case, mode)
                        rows.append(row)
                        if (
                            mode == "deepseek"
                            and len(rows) == 3
                            and all(x["fallback"] for x in rows)
                        ):
                            raise SystemExit(
                                "First three requests all degraded. Stopped to avoid extra calls."
                            )
            finally:
                server.should_exit = True
                await task
                if provider:
                    await provider.close()
    report = {
        "mode": mode,
        "split": split,
        "samples_sha256": digest,
        "version": version if mode != "rules" else None,
        "prompts_sha256": hashlib.sha256(prompts.model_dump_json().encode()).hexdigest(),
        "settings": {
            "model": config.deepseek_model if mode == "deepseek" else None,
            "temperature": 0,
            "thinking": "disabled",
            "max_tokens": 384,
            "timeout_s": 8,
            "database": "SQLite fresh",
        },
        "all": summarize(rows),
        "paths": {
            k: summarize([r for r in rows if r["path"] == k])
            for k in sorted({r["path"] for r in rows})
        },
        "rows": rows,
    }
    output.mkdir(exist_ok=True, parents=True)
    file = output / f"{mode}-{version if mode != 'rules' else 'local'}-{split}.json"
    file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(file, report["all"], "failed:", [r["id"] for r in rows if not r["success"]])
    return report


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["rules", "mock", "outage", "deepseek"], required=True)
    parser.add_argument("--split", choices=["dev", "test"], required=True)
    parser.add_argument("--version", choices=[*VERSIONS, "all"], default="v3")
    parser.add_argument("--output", type=Path, default=ROOT / "reports")
    args = parser.parse_args()
    if args.version == "all" and (args.split != "dev" or args.mode != "deepseek"):
        parser.error("Use --version all only with --mode deepseek --split dev")
    if args.mode == "deepseek" and args.split == "test":
        selection_path = args.output / "selection.json"
        if not selection_path.exists():
            parser.error("First run --mode deepseek --split dev --version all")
        selection = json.loads(selection_path.read_text(encoding="utf-8"))
        args.version = selection["selected"]
        current = Prompts.model_validate_json((ROOT / "app/prompts.json").read_bytes())
        current.active = args.version
        if (
            selection["prompts_sha256"]
            != hashlib.sha256(current.model_dump_json().encode()).hexdigest()
        ):
            parser.error("Prompt changed. Re-evaluate the development split first.")
    reports = []
    for version in VERSIONS if args.version == "all" else (args.version,):
        reports.append(await run(args.mode, version, args.split, args.output))
    if args.version == "all":

        def rank(report):
            classified = report["all"]["classification_ok"]["pct"] or 0
            native = report["paths"].get("deepseek", {}).get("success", {}).get("pct") or 0
            fallback = report["all"]["fallback"]["pct"] or 0
            version_order = -VERSIONS.index(report["version"])
            return (classified, native, -fallback, version_order)

        best = max(reports, key=rank)
        selection = {
            "selected": best["version"],
            "prompts_sha256": best["prompts_sha256"],
            "comparison": {
                r["version"]: {
                    "rank": rank(r),
                    "misclassified": [
                        row["id"] for row in r["rows"] if row["classification_ok"] is False
                    ],
                    "unavailable": [
                        row["id"] for row in r["rows"] if row["classification_ok"] is None
                    ],
                }
                for r in reports
            },
        }
        (args.output / "selection.json").write_text(
            json.dumps(selection, indent=2), encoding="utf-8"
        )
        print(selection)


if __name__ == "__main__":
    asyncio.run(main())
