# ADR 0002 — Gemini 3.5 Flash-Lite as default model, Groq as second provider

**Status:** accepted · 2026-11-30

## Context
The owner prefers free or low-cost providers. Research on 2026-11-30 (sources in README):
- Gemini API free tier covers Flash/Flash-Lite models; 3.5 Flash-Lite lists $0.30/$2.50 per 1M
  tokens and a 1,048,576-token input limit; free-tier prompts may be used to improve Google products.
  Third-party reports put free quotas at ~20 RPD for 3.8/3.6 Flash and ~500 RPD for Flash-Lite.
- Groq free plan: openai/gpt-oss-120b at 30 RPM, 1K RPD, 8K TPM, 200K TPD — fast, but 8K
  tokens/minute is too small for context-heavy reviews.
- OpenRouter free models: 20 RPM, 50 RPD (1,000 after a $10 lifetime purchase); rotating catalogue.
- Cerebras: trial credit only. GitHub Models: retired 2026-07-30.

## Decision
Default `gemini` / `gemini-3.5-flash-lite`; `groq` / `openai/gpt-oss-120b` supported via the
OpenAI-compatible adapter. Model and provider are Action inputs. The benchmark uses one fixed
model for all ablations.

## Consequences
+ Zero-cost to start; paid tier is cheap if the benchmark needs it (owner approval required).
− Free-tier quotas make large benchmark runs slow; runs are resumable/shardable.
− Free-tier data use is acceptable for public repositories only; private-repo users should use a paid key.
