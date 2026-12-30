# inference-service

**Port:** `8090` · **Stack:** FastAPI, Python 3.11 · **State:** no database; an in-memory cache and
Redis

inference-service runs the model calls. It takes a request, finds the service it names, calls the
model server behind it, and returns the result. It works with **Triton** and with any
**OpenAI-compatible** model server, such as vLLM.

## Capabilities

1. **Task endpoints.** Translation, named entities, transliteration, language detection, speech to
   text, text to speech, audio language detection, speaker and language diarization, OCR and chat.
2. **OpenAI-compatible endpoints.** `/chat/completions` (with streaming), `/audio/transcriptions`,
   `/audio/translations` and `/audio/speech`.
3. **Service lookup.** Every request names a service. Its endpoint and settings come from
   platform-core-service and stay in memory for 5 minutes.
4. **Access by tier.** For API keys, the institution's tier must be allowed to use the service, and the
   service must be published.
5. **PII masking for chat.** When a policy applies, personal data is found and masked in the prompt,
   the reply, or both. If the check cannot run, the request is refused.
6. **Fallback.** If a service times out, cannot be reached or returns a server error, the request goes
   to the next fallback service set on the Application. The service that answered is the one billed.
7. **Usage and traces.** Each request creates spans with the caller, the service and the units used.
   They go to Kafka for billing and for trace search.
8. **Large audio.** Audio uploads can be up to 500 MB, with a 10 minute timeout.

## Component layout

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontFamily':'Inter, Segoe UI, Helvetica, Arial, sans-serif','fontSize':'15px','lineColor':'#94a3b8','clusterBkg':'#f8fafc','clusterBorder':'#e2e8f0','edgeLabelBackground':'#ffffff'}}}%%
flowchart LR
    R["routes<br/>API endpoints"] -- "calls" --> O["orchestrator<br/>picks the task service"]
    O -- "calls" --> T["services<br/>one per task"]
    T -- "chat only" --> G["PII guardrail<br/>find and mask"]
    T -- "find the service" --> L["resolver<br/>5 minute memory cache"]
    L -- "on a cache miss" --> PC["🧩 platform-core-service"]
    G -- "policies, audit rows" --> PC
    T -- "run, or try the fallback" --> M(["🤖 Model servers"])
    R -- "spans" --> K("📨 Kafka")

    classDef svc     fill:#e0f2fe,stroke:#0284c7,stroke-width:1.5px,color:#075985;
    classDef store   fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d;
    classDef backend fill:#f1f5f9,stroke:#475569,stroke-width:1.5px,color:#1e293b;
    classDef obs     fill:#ffedd5,stroke:#ea580c,stroke-width:1.5px,color:#7c2d12;
    class R,O,T,G,L,PC svc
    class K obs
    class M backend
```

| Folder | What it holds |
|--------|---------------|
| `routes/` | Inference and PII endpoints |
| `orchestrator/` | Matches a request to its task service |
| `services/` | One service per task, the PII guardrail, and the fallback logic |
| `inference/` | Finds the endpoint and settings of a service |
| `trace/` | Spans and the Kafka exporter |
| `utils/` | HTTP client, failover and URL checks |

## Inference flow (sequence)

![Sequence of one inference request from the client, through the gateway and the services, to the model server and back](../images/workflow-api-request.png)

<details>
<summary>Mermaid source (workflow-api-request.mmd)</summary>

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontFamily':'Inter, Segoe UI, Helvetica, Arial, sans-serif','fontSize':'15px','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#075985','actorLineColor':'#94a3b8','signalColor':'#94a3b8','signalTextColor':'#333333','noteBkgColor':'#ffedd5','noteBorderColor':'#ea580c','noteTextColor':'#7c2d12','sequenceNumberColor':'#ffffff','labelBoxBkgColor':'#f1f5f9','labelBoxBorderColor':'#475569','lineColor':'#94a3b8','clusterBkg':'#f8fafc','clusterBorder':'#e2e8f0','edgeLabelBackground':'#ffffff'}}}%%
sequenceDiagram
    autonumber
    actor C as Client application
    participant GW as 🚪 APISIX gateway
    participant A as 🔐 auth-service
    participant I as ⚙️ inference-service
    participant PC as 🧩 platform-core-service
    participant M as 🤖 Model server
    participant K as 📨 Kafka

    C->>GW: Request with API key
    GW->>A: Validate key, method and path
    A-->>GW: 200 and identity headers
    note over GW: Count the rate limit
    GW->>I: Request with identity headers
    opt service record not in memory
        I->>PC: Look up the service
        PC-->>I: Endpoint and settings
    end
    note over I: Check published status and tier
    note over I: Chat with a PII policy:<br/>mask the prompt
    I->>M: Run the model
    opt timeout, no connection or 5xx
        I->>M: Try the next fallback service
    end
    M-->>I: Result
    note over I: Chat with a PII policy:<br/>restore or mask the reply
    I-->>C: Response
    I-)K: Usage and trace spans (after the reply)
```

</details>

The steps are explained in
[Application workflows](./05-application-workflows.md#an-inference-request).

## API endpoints

All paths start with `/api/v1`. Source: `services/inference-service/routes/`.

| Method | Path | Task |
|--------|------|------|
| POST | `/inference` | Any task, named by `task_type` in the body |
| POST | `/nmt/inference` | Translation |
| POST | `/ner/inference` | Named entities |
| POST | `/transliteration/inference` | Transliteration |
| POST | `/language-detection/inference` | Text language detection |
| POST | `/asr/inference` | Speech to text |
| POST | `/tts/inference` | Text to speech |
| POST | `/audio-lang-detection/inference` | Audio language detection |
| POST | `/speaker-diarization/inference` | Who spoke when |
| POST | `/language-diarization/inference` | Which language was spoken when |
| POST | `/ocr/inference` | Text from images |
| POST | `/chat/completions`, `/chat` | Chat, OpenAI format |
| POST | `/responses` | Chat, OpenAI Responses format (the model's `/v1/responses`, streaming included) |
| GET | `/responses/{id}` | Retrieve a response (JSON); bills a finished background response once |
| POST | `/responses/{id}/cancel` | Cancel a background response |
| DELETE | `/responses/{id}` | Delete a response |
| GET | `/responses/{id}/input_items` | List a response's input items |
| POST | `/audio/transcriptions` | Speech to text, OpenAI format |
| POST | `/audio/translations` | Speech translation, OpenAI format |
| POST | `/audio/speech` | Text to speech, OpenAI format |
| POST | `/nmt/try-it`, `/llm/try-it` | Public trial |
| GET | `/inference/tasks` | List the tasks |
| GET | `/inference/health` | Health |
| GET | `/pii/entities` | List the kinds of personal data that can be found |
| POST | `/pii/analyze` | Find personal data in a text |
| POST | `/pii/anonymize` | Mask personal data in a text |
| POST | `/pii/simulate` | Try a policy on sample text |

## Request / response shape

The task endpoints share one JSON envelope. `serviceId` is required; without it the request gets a
400. Exactly one of `input`, `audio` and `image` is filled, depending on the task.

```jsonc
{
  "serviceId": "string",
  "task_type": "NMT",
  "input":  [ { "source": "Hello" } ],                              // text tasks
  "audio":  [ { "audioContent": "<b64>", "audioFormat": "wav" } ],  // audio tasks
  "image":  [ { "imageContent": "<b64>", "imageFormat": "png" } ],  // image tasks
  "config": { "language": { "sourceLanguage": "en", "targetLanguage": "hi" } }
}
```

The response carries the output and the model that produced it:

```jsonc
{
  "output": [ { /* depends on the task */ } ],
  "config": { /* optional */ },
  "model": {
    "modelProvider": "string",
    "modelVersion": "1.0",
    "modelId": "string",
    "language": [ { "sourceLanguage": "en", "targetLanguage": "hi" } ]
  }
}
```

The chat, `/responses` and `/audio/*` endpoints use the OpenAI request and response formats, with the service named
in `model`.

## What is billed

| Task | Unit |
|------|------|
| Chat | Input, cached input and output tokens |
| Speech to text, audio language detection, diarization | Minutes of audio |
| Translation, named entities, transliteration, language detection, text to speech | Characters |
| OCR | Images |

## Stored responses (background mode)

Only the model server that made a response keeps it. `POST /responses` therefore records,
in Redis (`inference:responses:{id}`, kept `RESPONSES_STORE_TTL_SECONDS`, default 30 days),
the service that answered (a fallback included) and the caller (tenant, Application, or
user when there is no Application). The four calls above go to that service, and only for
that caller: anyone else gets the same 404 as for an unknown id. A request with
`store: false` is not recorded. Each call runs the chat flow (`proxy_traced`: Tier gate,
spans, guardrail) without a request body or fallbacks.

A `background: true` response comes back `queued`, without usage. The first GET or cancel
that returns it finished bills its usage once, from an ai-inference span like the POST's
(`inference:responses:{id}:billed` marks it). Until then its id is in
`inference:responses:pending`, with the caller's gateway headers in its record. Every
`RESPONSES_BILLING_POLL_SECONDS`, one worker across every pod (a Redis lock) fetches the pending
responses, 10 at a time, with a GET to this service with those headers, so a response nobody
fetches is billed to the caller who made it once it ends. The GET carries the internal service
token, so it skips the publish and Tier checks: a job is billed even if its service was
unpublished or the caller's Tier changed meanwhile. A response leaves the set when it is seen
finished, when the model server itself returns 404, or when its record expires; any other goes
to the back. A DELETE of a pending response fetches it first, so a finished one is billed before
it is gone. A stored stream is billed from its terminal event unless a GET billed it first; when
Redis is down it is billed (no GET can bill it then). The PII
guardrail masks the output of a retrieved response; input placeholders are not restored,
as their mapping is never stored. The model server must keep responses (vLLM:
`VLLM_ENABLE_RESPONSES_API_STORE=1`); otherwise its own 404 / 400 is returned unchanged.

## Integration

1. **APISIX gateway** checks the caller first. inference-service trusts the identity headers.
2. **platform-core-service** supplies services and PII policies, and stores the PII audit rows.
3. **Redis** holds the published status, the tiers of each service, and each Application's policies and
   fallback services.
4. **Model servers** run the models. For audio and image links in a request, private network addresses
   are refused unless the operator allows them.
5. **Kafka** receives the spans. If Kafka is not available, requests still work, but their spans are
   lost. Those requests do not appear in traces and are not charged.

## Key environment variables

| Group | Variables |
|-------|-----------|
| Service | `SERVICE_NAME`, `HOST`, `PORT`, `WORKERS`, `API_PREFIX`, `LOG_LEVEL`, `DEBUG`, `ENABLE_DOCS`, `CORS_ALLOW_ORIGINS` |
| platform-core-service | `MODEL_MANAGEMENT_SERVICE_URL`, `MODEL_MANAGEMENT_SERVICE_TIMEOUT`, `MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN`, `PLATFORM_CORE_URL`, `PLATFORM_CORE_INTERNAL_TOKEN` |
| Timeouts | `DEFAULT_TRITON_TIMEOUT`, `TIMEOUT_LLM_INFERENCE`, `TIMEOUT_CHAT_COMPLETIONS_API`, `TIMEOUT_AUDIO_TRANSCRIPTIONS_API`, `TIMEOUT_AUDIO_TRANSLATIONS_API`, `TIMEOUT_AUDIO_SPEECH_API` |
| Upload limits | `MAX_UPLOAD_MB_AUDIO_TRANSCRIPTIONS_API`, `MAX_UPLOAD_MB_AUDIO_TRANSLATIONS_API` |
| Cache | `CACHE_TTL_SECONDS`, `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, `REDIS_DB`, `REDIS_TIMEOUT` |
| Responses API | `RESPONSES_STORE_TTL_SECONDS` (how long a response id stays retrievable, default 2592000), `RESPONSES_BILLING_POLL_SECONDS` (how often unfinished background responses are fetched for billing, default 30, 0 turns it off) |
| PII | `PII_SPACY_EN_MODEL`, `PII_SPACY_MULTILINGUAL_MODEL` |
| URL checks | `ALLOW_PRIVATE_DOWNLOAD_HOSTS` |
| Telemetry | `KAFKA_ENABLED`, `KAFKA_SERVER`, `KAFKA_TOPIC_OTEL_TRACE`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OBSERVE_UTIL_*` |

> All settings: `services/inference-service/config.py`. The Kafka trace settings are read in
> `trace/setup.py`.

## Content Types Handled

The inference-service processes three primary content modalities, routed by `task_type` in the unified `/inference` request envelope:

| Modality | Task types | Input field | Format |
|----------|-----------|-------------|--------|
| **Text** | `NMT`, `NER`, `TRANSLITERATION`, `LANGUAGE_DETECTION`, `PII`, `TTS` | `input[].source` | Plain text string; multi-item arrays supported |
| **Audio** | `ASR`, `AUDIO_LANGUAGE_DETECTION`, `SPEAKER_DIARIZATION`, `LANGUAGE_DIARIZATION` | `audio[].audioContent` | Base64-encoded; `audioFormat` (wav, mp3, …) declared per item |
| **Image / Document** | `OCR` | `image[].imageContent` | Base64-encoded; `imageFormat` (png, jpg, …) declared per item |
| **LLM chat** | — | OpenAI-compatible message array, or Responses API `input` | JSON or SSE via the `/chat/completions` or `/responses` endpoint |

Content is not stored, except for chat requests under a PII policy. These are saved in the policy audit log.

Language coverage spans Indic and international scripts. NMT, ASR, TTS, transliteration, and NER back-ends serve multiple Indic scripts (Devanagari, Tamil, Telugu, and others); exact language pairs depend on the models registered in platform-core.
