# Usage Report — final full-dataset run

Requests processed: **518** (dataset/deletion_requests.csv). Provider: **Anthropic**.

Token counts are the API-reported usage of every model call made by the run (calls served from the local response cache are counted with their original usage, so the totals reflect the true cost of producing output.csv from scratch).

| Model | Calls | Served from cache | Input tokens | Output tokens | Total tokens | Est. cost (USD) |
|---|---|---|---|---|---|---|
| claude-haiku-5-5 | 518 | 518 | 178,236 | 21,072 | 199,308 | $0.2836 |
| claude-sonnet-5-5 | 15 | 15 | 50,838 | 11,925 | 62,763 | $0.3314 |
| **Overall** | 533 | 533 | 229,074 | 32,997 | 262,071 | $0.6150 |

## Per-request averages

- Average tokens per request: **505.9**
- Average model calls per request: **1.03**
- Estimated cost per request: **$0.001187**

## Pricing assumptions

- claude-haiku-5-5: $1.00 / MTok input, $5.00 / MTok output
- claude-sonnet-5-5: $3.00 / MTok input, $15.00 / MTok output

## Why so cheap

Models are used only for request-intent classification (one short Haiku call per request) and a one-time Sonnet transcription of the 15 screenshot/PDF artifacts. Evidence parsing, identity resolution, state reconstruction, policy application and step ordering are deterministic code, so cost does not grow with evidence volume.
