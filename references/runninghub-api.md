# RunningHub API contract

Verified against the RunningHub public model registry and documentation on 2026-09-16. The user-facing names are aliases; the request paths below are the actual standard-model endpoints.

Base URL: `https://www.runninghub.ai/openapi/v2`

| Accepted model alias | Actual endpoint | Max references | Extra fields |
|---|---|---:|---|
| `gpt-image-2/image-to-image/stable` | `rhart-image-g-2-official/image-to-image` | 10 | `quality` |
| `gpt-image-2.5/sunburst/image-to-image/stable-token` | `rhart-image-g-2.5-official-token/sunburst/edit` | 16 | `quality`, `background`, `outputFormat` |
| `gpt-image-2.5/flare/image-to-image/stable-token` | `rhart-image-g-2.5-official-token/flare/edit` | 16 | `quality`, `background`, `outputFormat` |
| `nano-banana-2/image-to-image/stable` | `rhart-image-n-g31-flash-official/image-to-image` | 14 | — |
| `nano-banana-pro/edit/stable` | `rhart-image-n-pro-official/edit` | 10 | — |

All models accept `prompt`, `imageUrls`, optional `aspectRatio`, and `resolution`. Keep Figure 1 first. Omit `aspectRatio` when the manifest says `auto` so the service can follow Figure 1. The helper defaults to `2k`; use a higher tier only when justified.

Authentication: `Authorization: Bearer <API key>`.

Local media upload: `POST /media/upload/binary` as multipart field `file`.

Model APIs also accept Base64 data URIs for local reference images. Set a manifest job's `image_input_mode` to `base64` only when the upload endpoint is confirmed unavailable and the model endpoint remains usable. Never persist or print the encoded image bytes in logs; record only the input mode and source filenames.

Task submission: `POST /<actual endpoint>`. Persist the returned `taskId` before polling.

Task query: `POST /query` with `{ "taskId": "..." }` until `SUCCESS` or `FAILED`. A provider-completed result is authoritative even if an outer terminal callback was lost.

Use `www.runninghub.ai` for this workflow. Do not automatically rewrite the host to `www.runninghub.cn`: RunningHub API keys may be host scoped, and a `.cn` request can return `API Key不存在` for a key issued for `.ai`.

Logs must include timestamps, job ID, model alias, actual endpoint, sanitized request summary, HTTP layer, task ID, status transitions, error code/message, usage when present, output path, and review outcome. Never log the API key or credential-bearing query strings.
