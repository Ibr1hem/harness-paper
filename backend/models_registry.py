from __future__ import annotations

OPENAI_LUNA_PRICING = "https://developers.openai.com/api/docs/models/gpt-5.6-luna"
OPENAI_NANO_PRICING = "https://developers.openai.com/api/docs/models/gpt-5.4-nano"
OPENROUTER_PRICING = "https://openrouter.ai/api/v1/models"
PRICING_VERIFIED_AT = "2026-08-22T12:44:48.413929Z"
PRICING_EFFECTIVE_DATE = "2026-08-22"


def _model(
    *,
    provider: str,
    model_id: str,
    display_name: str,
    family: str,
    generation: str,
    input_price: float,
    output_price: float,
    price_source: str,
    notes: str,
) -> dict[str, object]:
    return {
        "provider": provider,
        "model_id": model_id,
        "display_name": display_name,
        "family": family,
        "generation": generation,
        "tool_support": True,
        "context_limit": None,
        "input_price_per_1m": input_price,
        "output_price_per_1m": output_price,
        "price_currency": "USD",
        "price_source": price_source,
        "price_effective_date": PRICING_EFFECTIVE_DATE,
        "price_verified_at": PRICING_VERIFIED_AT,
        "notes": notes,
    }


# Standard, non-cached text rates in USD per 1,000,000 tokens. A locked experiment
# freezes these values; later registry changes never rewrite historical manifests.
FROZEN_MODELS = [
    _model(
        provider="openai", model_id="gpt-5.4-nano-2026-03-17",
        display_name="GPT 5.4 Nano", family="OpenAI", generation="previous",
        input_price=0.20, output_price=1.25, price_source=OPENAI_NANO_PRICING,
        notes="Official standard non-cached text rate. Regional processing adds 10%.",
    ),
    _model(
        provider="openai", model_id="gpt-5.6-luna",
        display_name="GPT 5.6 Luna", family="OpenAI", generation="new",
        input_price=0.20, output_price=1.20, price_source=OPENAI_LUNA_PRICING,
        notes="Official standard non-cached text rate. Requests above 272K input tokens use 2x input and 1.5x output rates.",
    ),
    _model(
        provider="openrouter", model_id="qwen/qwen3.5-flash-02-23",
        display_name="Qwen 3.5 Flash", family="Qwen", generation="previous",
        input_price=0.065, output_price=0.26, price_source=OPENROUTER_PRICING,
        notes="Base non-cached text rate observed in the OpenRouter model catalog.",
    ),
    _model(
        provider="openrouter", model_id="qwen/qwen3.7-flash",
        display_name="Qwen 3.7 Flash", family="Qwen", generation="new",
        input_price=0.03, output_price=0.13, price_source=OPENROUTER_PRICING,
        notes="Base rate through 32K prompt tokens. Above 32K: $0.10 input/$0.40 output; above 256K: $0.20 input/$0.80 output per 1M.",
    ),
    _model(
        provider="openrouter", model_id="google/gemini-2.5-flash-lite",
        display_name="Gemini 2.5 Flash Lite", family="Gemini", generation="previous",
        input_price=0.10, output_price=0.40, price_source=OPENROUTER_PRICING,
        notes="Base non-cached text rate observed in the OpenRouter model catalog.",
    ),
    _model(
        provider="openrouter", model_id="google/gemini-3.1-flash-lite",
        display_name="Gemini 3.1 Flash Lite", family="Gemini", generation="new",
        input_price=0.25, output_price=1.50, price_source=OPENROUTER_PRICING,
        notes="Base non-cached text rate observed in the OpenRouter model catalog.",
    ),
    _model(
        provider="openrouter", model_id="mistralai/mistral-small-3.2-24b-instruct",
        display_name="Mistral Small 3.2", family="Mistral", generation="previous",
        input_price=0.075, output_price=0.20, price_source=OPENROUTER_PRICING,
        notes="Base non-cached text rate observed in the OpenRouter model catalog.",
    ),
    _model(
        provider="openrouter", model_id="mistralai/mistral-small-2603",
        display_name="Mistral Small 2603", family="Mistral", generation="new",
        input_price=0.15, output_price=0.60, price_source=OPENROUTER_PRICING,
        notes="Base non-cached text rate observed in the OpenRouter model catalog.",
    ),
    _model(
        provider="openrouter", model_id="deepseek/deepseek-chat-v3-0324",
        display_name="DeepSeek Chat V3", family="DeepSeek", generation="previous",
        input_price=0.25, output_price=1.00, price_source=OPENROUTER_PRICING,
        notes="Base non-cached text rate observed in the OpenRouter model catalog.",
    ),
    _model(
        provider="openrouter", model_id="deepseek/deepseek-v3.2",
        display_name="DeepSeek V3.2", family="DeepSeek", generation="new",
        input_price=0.26, output_price=0.38, price_source=OPENROUTER_PRICING,
        notes="Base non-cached text rate observed in the OpenRouter model catalog.",
    ),
]
