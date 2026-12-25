import hashlib
import json
import logging
from pathlib import Path
from typing import Annotated, Literal, Protocol

from openai import AsyncOpenAI
from pydantic import StringConstraints, ValidationError

from app.config import Settings
from app.models import Route, StrictModel
from app.tools import Call, schemas

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=8192)]
VERSIONS = ("v1", "v2", "v3")


class Prompts(StrictModel):
    active: Literal["v1", "v2", "v3"]
    v1: Text
    v2: Text
    v3: Text
    recommendation: Text
    order: Text
    analytics: Text
    protocol: Text

    def router(self):
        return "\n".join(getattr(self, key) for key in VERSIONS[: VERSIONS.index(self.active) + 1])

    def business(self, agent):
        return getattr(self, agent) + "\n" + self.protocol


class PromptStore:
    def __init__(self, path: Path):
        self.path = path
        self.current = Prompts.model_validate_json(
            Path(__file__).with_name("prompts.json").read_bytes()
        )
        self.observed = None
        self.load()

    def load(self) -> Prompts:
        try:
            data = self.path.read_bytes()
        except OSError:
            return self.current
        digest = hashlib.sha256(data).digest()
        if digest != self.observed:
            self.observed = digest
            try:
                self.current = Prompts.model_validate_json(data)
            except ValidationError:
                logging.getLogger(__name__).warning("Invalid prompts. Keeping last valid version.")
        return self.current


class Classifier(Protocol):
    async def classify(self, message: str) -> Route: ...
    async def decide(
        self, agent: str, messages: list[dict], remaining: int
    ) -> str | list[Call]: ...


class DeepSeekClassifier:
    def __init__(self, settings: Settings, client: AsyncOpenAI | None = None):
        self.model = settings.deepseek_model
        self.prompts = PromptStore(settings.prompt_file)
        self.client = client or AsyncOpenAI(
            api_key=settings.deepseek_api_key.get_secret_value(),
            base_url="https://api.deepseek.com",
            timeout=settings.deepseek_timeout,
            max_retries=0,
        )

    async def complete(self, messages, **options):
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            extra_body={"thinking": {"type": "disabled"}},
            temperature=0,
            max_tokens=384,
            **options,
        )
        if not response.choices or response.choices[0].finish_reason not in ("stop", "tool_calls"):
            raise ValueError("incomplete response")
        return response.choices[0].message

    async def classify(self, message: str) -> Route:
        result = await self.complete(
            [
                {"role": "system", "content": self.prompts.load().router()},
                {"role": "user", "content": message},
            ],
            response_format={"type": "json_object"},
        )
        return Route.model_validate_json(result.content or "")

    async def decide(self, agent: str, messages: list[dict], remaining: int) -> str | list[Call]:
        result = await self.complete(
            [{"role": "system", "content": self.prompts.current.business(agent)}, *messages],
            tools=schemas(agent),
            tool_choice="auto" if remaining else "none",
        )
        if not result.tool_calls:
            return (result.content or "").strip()
        calls = []
        for tool in result.tool_calls:
            if tool.type != "function" or not tool.id:
                raise ValueError("unsupported call")
            calls.append(Call(tool.function.name, json.loads(tool.function.arguments), tool.id))
        return calls

    async def close(self):
        await self.client.close()
