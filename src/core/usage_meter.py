"""Session token and cost metering with an optional token budget.

Cost is only estimated for models that declare a price in the registry
(``input_usd_per_mtok`` / ``output_usd_per_mtok``). Local models have no price
configured, so their tokens are counted but never shown as a dollar amount.
"""

from __future__ import annotations

from dataclasses import dataclass, field


WARN_FRACTION = 0.8


@dataclass
class ModelUsage:
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    priced: bool = False

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class UsageMeter:
    by_model: dict[str, ModelUsage] = field(default_factory=dict)
    budget_tokens: int = 0

    @property
    def prompt_tokens(self) -> int:
        return sum(item.prompt_tokens for item in self.by_model.values())

    @property
    def completion_tokens(self) -> int:
        return sum(item.completion_tokens for item in self.by_model.values())

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def estimated_cost_usd(self) -> float:
        return round(sum(item.estimated_cost_usd for item in self.by_model.values()), 6)

    @property
    def unpriced_tokens(self) -> int:
        return sum(item.total_tokens for item in self.by_model.values() if not item.priced)

    def record(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        *,
        input_usd_per_mtok: float = 0.0,
        output_usd_per_mtok: float = 0.0,
    ) -> None:
        prompt = max(0, int(prompt_tokens or 0))
        completion = max(0, int(completion_tokens or 0))
        priced = input_usd_per_mtok > 0 or output_usd_per_mtok > 0
        usage = self.by_model.setdefault(model, ModelUsage(model=model))
        usage.prompt_tokens += prompt
        usage.completion_tokens += completion
        if priced:
            usage.priced = True
            usage.estimated_cost_usd += (
                prompt * float(input_usd_per_mtok) + completion * float(output_usd_per_mtok)
            ) / 1_000_000

    def budget_status(self) -> dict[str, object]:
        budget = max(0, int(self.budget_tokens or 0))
        used = self.total_tokens
        if budget <= 0:
            return {"budget_tokens": 0, "used_tokens": used, "fraction": 0.0, "level": "off"}
        fraction = used / budget
        if fraction >= 1.0:
            level = "over"
        elif fraction >= WARN_FRACTION:
            level = "warn"
        else:
            level = "ok"
        return {
            "budget_tokens": budget,
            "used_tokens": used,
            "fraction": round(fraction, 4),
            "level": level,
        }

    def to_state(self) -> dict[str, object]:
        """Serializable form persisted in session state updates for resume."""
        return {
            model: {
                "prompt_tokens": item.prompt_tokens,
                "completion_tokens": item.completion_tokens,
                "estimated_cost_usd": item.estimated_cost_usd,
                "priced": item.priced,
            }
            for model, item in self.by_model.items()
        }

    def load_state(self, raw: object) -> None:
        """Replace per-model totals from a persisted ``to_state`` payload.

        Malformed entries are skipped so one bad record cannot block a resume.
        """
        if not isinstance(raw, dict):
            return
        restored: dict[str, ModelUsage] = {}
        for model, values in raw.items():
            if not isinstance(values, dict):
                continue
            try:
                restored[str(model)] = ModelUsage(
                    model=str(model),
                    prompt_tokens=max(0, int(values.get("prompt_tokens", 0))),
                    completion_tokens=max(0, int(values.get("completion_tokens", 0))),
                    estimated_cost_usd=max(0.0, float(values.get("estimated_cost_usd", 0.0))),
                    priced=bool(values.get("priced", False)),
                )
            except (TypeError, ValueError):
                continue
        self.by_model = restored

    def snapshot(self) -> dict[str, object]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "estimated_cost_usd": self.estimated_cost_usd,
            "unpriced_tokens": self.unpriced_tokens,
            "budget": self.budget_status(),
            "by_model": [
                {
                    "model": item.model,
                    "total_tokens": item.total_tokens,
                    "estimated_cost_usd": round(item.estimated_cost_usd, 6),
                    "priced": item.priced,
                }
                for item in sorted(self.by_model.values(), key=lambda m: -m.total_tokens)
            ],
        }
