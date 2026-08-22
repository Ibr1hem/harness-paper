-- Standard non-cached text pricing verified against exact provider model IDs on 2026-08-22.
-- Locked experiment manifests remain immutable and are intentionally not backfilled.
UPDATE models SET input_price_per_1m=0.20, output_price_per_1m=1.25, price_currency='USD',
  price_source='https://developers.openai.com/api/docs/models/gpt-5.4-nano',
  price_effective_date='2026-08-22', price_verified_at='2026-08-22T12:44:48.413929Z',
  notes='Official standard non-cached text rate. Regional processing adds 10%.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='gpt-5.4-nano-2026-03-17' AND provider='openai';

UPDATE models SET input_price_per_1m=0.20, output_price_per_1m=1.20, price_currency='USD',
  price_source='https://developers.openai.com/api/docs/models/gpt-5.6-luna',
  price_effective_date='2026-08-22', price_verified_at='2026-08-22T12:44:48.413929Z',
  notes='Official standard non-cached text rate. Requests above 272K input tokens use 2x input and 1.5x output rates.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='gpt-5.6-luna' AND provider='openai';

UPDATE models SET input_price_per_1m=0.065, output_price_per_1m=0.26, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base non-cached text rate observed in the OpenRouter model catalog.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='qwen/qwen3.5-flash-02-23' AND provider='openrouter';

UPDATE models SET input_price_per_1m=0.03, output_price_per_1m=0.13, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base rate through 32K prompt tokens. Above 32K: $0.10 input/$0.40 output; above 256K: $0.20 input/$0.80 output per 1M.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='qwen/qwen3.7-flash' AND provider='openrouter';

UPDATE models SET input_price_per_1m=0.10, output_price_per_1m=0.40, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base non-cached text rate observed in the OpenRouter model catalog.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='google/gemini-2.5-flash-lite' AND provider='openrouter';

UPDATE models SET input_price_per_1m=0.25, output_price_per_1m=1.50, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base non-cached text rate observed in the OpenRouter model catalog.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='google/gemini-3.1-flash-lite' AND provider='openrouter';

UPDATE models SET input_price_per_1m=0.075, output_price_per_1m=0.20, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base non-cached text rate observed in the OpenRouter model catalog.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='mistralai/mistral-small-3.2-24b-instruct' AND provider='openrouter';

UPDATE models SET input_price_per_1m=0.15, output_price_per_1m=0.60, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base non-cached text rate observed in the OpenRouter model catalog.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='mistralai/mistral-small-2603' AND provider='openrouter';

UPDATE models SET input_price_per_1m=0.25, output_price_per_1m=1.00, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base non-cached text rate observed in the OpenRouter model catalog.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='deepseek/deepseek-chat-v3-0324' AND provider='openrouter';

UPDATE models SET input_price_per_1m=0.26, output_price_per_1m=0.38, price_currency='USD',
  price_source='https://openrouter.ai/api/v1/models', price_effective_date='2026-08-22',
  price_verified_at='2026-08-22T12:44:48.413929Z', notes='Base non-cached text rate observed in the OpenRouter model catalog.',
  updated_at='2026-08-22T12:44:48.413929Z'
WHERE model_id='deepseek/deepseek-v3.2' AND provider='openrouter';
