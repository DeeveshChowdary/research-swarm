# Free hosted provider onboarding

Start the dashboard with `python3 -m research_swarm serve` and open **Model pool → Provider onboarding**. The dashboard checks anonymous providers on startup and shows the models that passed a real completion probe. The current model list, provider quotas and available worker slots come from the local state database. **Download the complete upstream audit** includes the reviewed OmniRoute main and release catalogs and FreeLLMAPI's provider registry.

## Keyless providers

| Provider | Anonymous access | What qualifies a route |
| --- | --- | --- |
| AI Horde | Community queue. Availability depends on the current volunteers. | A pinned model returns the exact arithmetic result. This provider receives only fixed public trial prompts. [Anonymous API](https://haidra-org.github.io/AI-Horde/tutorial/first_chat_completion/) |
| Kilo Gateway | Published cap of 200 requests/hour/IP. The swarm sets a lower cap. | An explicit `:free` route has zero input and output prices and returns the pinned model. [Authentication and quotas](https://kilo.ai/docs/gateway/authentication) |
| OVHcloud AI Endpoints | Limited anonymous evaluation capacity. The swarm uses up to two requests/minute/model. | The official anonymous endpoint answers with the selected model. Its shared catalog also includes paid account prices. The adapter sends no credentials. [Free AI API](https://www.ovhcloud.com/en/public-cloud/free-ai-api/) |
| Pollinations Classic | Rate-limited anonymous access on the Classic endpoint. | The Classic catalog offers the anonymous `openai-fast` route, and the completion reports the expected `gpt-6-luna-classic` identity. [Classic API FAQ](https://github.com/pollinations/pollinations/blob/main/enter.pollinations.ai/POLLEN_FAQ.md) |

Eligibility is capability-specific. An arithmetic pass admits the route to the public math trial. A document-format pass also makes an eligible anonymous API or connected account usable for **Hosted free** text objectives. The math trial verifies each answer with exact arithmetic. The text verifier checks the declared Markdown files and their references to the objective and dependencies. Live model provenance stays on the attempt, and replay runs the independent checks offline.

## Account checklist

Create the key in the provider's own console and paste it into the matching dashboard card. Choose a dedicated free account or project with paid overages disabled. On macOS, the dashboard saves keys in the login Keychain for the current state directory, restores them on restart, and rechecks available models. Disconnect deletes the corresponding saved entry. Other platforms keep dashboard-entered keys in the current session. The status API returns connection metadata only. [Apple Keychain Services](https://developer.apple.com/documentation/technotes/tn3137-on-mac-keychains)

Keys held only by an older dashboard process may need to be reconnected once in **Model pool → Provider onboarding**. If the previous process is unresponsive or has exited, the updated dashboard cannot recover its in-memory keys. Reconnecting saves them for future restarts.

| Provider | Key to create | Free allowance and billing |
| --- | --- | --- |
| GroqCloud | [Free-plan API key](https://console.groq.com/keys) | Recurring model-specific request and token caps. The Free plan needs no card. [Current limits](https://console.groq.com/docs/rate-limits) |
| Gemini Developer API | [AI Studio API key](https://aistudio.google.com/app/apikey) | Recurring eligible Flash models with project limits. Keep Cloud Billing disabled. [Pricing and eligibility](https://aistudio.google.com/docs/pricing) |
| OpenRouter | [Unfunded API key](https://openrouter.ai/keys) | Explicit `:free` variants. Base quota is 20 requests/minute and 50/day. Keep BYOK and top-ups off. [Rate limits](https://openrouter.ai/docs/api/reference/limits) |
| Cloudflare Workers AI | [Scoped Workers AI token](https://dash.cloudflare.com/profile/api-tokens) plus Account ID | 10,000 Neurons/day on Workers Free with a midnight UTC reset. The swarm excludes documented paid-only routes. [Pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/) |
| Cohere | [Trial API key](https://dashboard.cohere.com/api-keys) | Evaluation only. Up to 1,000 calls/month and per-model rate limits for available Command models. Use the trial key and leave production billing off. [Key types and limits](https://docs.cohere.com/docs/rate-limits) |
| Requesty | [Free organization API key](https://app.requesty.ai/api-keys) | Recurring 20 requests/minute and 200/day. The online allowlist covers zero-priced model variants. Keep BYOK, paid models and fallback policies off. [Free model list](https://docs.requesty.ai/features/free-models) |
| Routeway | [Starter API key](https://routeway.ai/dashboard/keys) | Recurring capacity for tagged free models. Starter allows one concurrent request, and the swarm caps itself at 150/day. Leave credits unfunded. [Starter plan](https://routeway.ai/) |
| Z.ai | [Unfunded developer API key](https://z.ai/manage-apikey/apikey-list) | GLM-4.7-Flash, GLM-4.5-Flash and GLM-4.6V-Flash have published zero prices. Regional signup rules and usage limits apply. [Pricing](https://docs.z.ai/guides/overview/pricing) |
| Hugging Face | [Fine-grained inference token](https://huggingface.co/settings/tokens) | Optional. Free accounts receive $0.10/month in included inference credit. A gateway-backed account has not been tested. [Billing](https://huggingface.co/docs/inference-providers/en/pricing) |
| Openference | [Developer account and key](https://www.openference.com/free-ai-api) | Published free models require streaming and a plan or at least $1 in existing credits. The current managed adapter does not offer this provider. [Free API](https://www.openference.com/free-ai-api) |

The dashboard shows the allowed models for each provider and any live catalog or quota errors. Older gateway profiles continue to work. Duplicate model routes share one model entry while separately usable provider quotas keep their own capacity. Current billing status of a signed-in provider is an account property, so only confirm the free-account checkbox after checking your provider console.

SambaNova's current plan page asks for a payment method and purchased credits. Cerebras advertises a one-time credit on its pay-as-you-go offering. Current Mistral documentation requires API billing, OpenCode reserves free chat routes for its client, and LLM7 requires an issued token. These entries remain outside automatic activation. The full audit records additional upstream offers whose current eligibility, identity, terms or zero-overage path could not be established. [SambaNova plans](https://cloud.sambanova.ai/plans) · [Cerebras pricing](https://www.cerebras.ai/pricing) · [Mistral access modes](https://docs.mistral.ai/resources/glossary) · [OpenCode harness access](https://opencode.ai/docs/console/harnesses/) · [LLM7 terms](https://github.com/chigwell/llm7.io/blob/main/TERMS.md)
