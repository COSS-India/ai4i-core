/**
 * Centralized API path constants (gateway-relative, no origin).
 * Use with axios baseURL or prefix fetch URLs with API_BASE_URL.
 */

export const API_V1 = "/api/v1" as const;

export const apiEndpoints = {
  auth: {
    base: `${API_V1}/auth`,
    oauthGoogleAuthorize: `${API_V1}/auth/oauth2/google/authorize`,
    rolesBase: `${API_V1}/auth/roles`,
    user: (userId: string) => `${API_V1}/auth/users/${userId}`,
    /** Relative to `base` (prefix: `${API_BASE_URL}${auth.base}`). */
    paths: {
      checkEmail: "/check-email",
      register: "/register",
      login: "/login",
      guestLogin: "/guest/login",
      rolesListGuestServices: "/roles/list/guest/services",
      refresh: "/refresh",
      validate: "/validate",
      me: "/me",
      logout: "/logout",
      changePassword: "/change-password",
      forgotPassword: "/forgot-password",
      resetPassword: "/reset-password",
      setPassword: "/set-password",
      setPasswordStatus: (token: string) =>
        `/set-password/status?token=${encodeURIComponent(token)}`,
      verifyEmail: "/verify-email",
      resendVerification: "/resend-verification",
      resendSetupLink: "/resend-setup-link",
      apiKeys: "/api-keys",
      apiKeysAll: "/api-keys/all",
      apiKeyById: (keyId: number) => `/api-keys/${keyId}`,
      oauth2Providers: "/oauth2/providers",
      oauth2Exchange: "/oauth2/exchange",
      usersInitial: "/users?limit=500&offset=0",
      usersPage: (offset: number, limit: number) =>
        `/users?limit=${limit}&offset=${offset}`,
      userById: (userId: string) => `/users/${userId}`,
      inferencePermissions: "/inference/permissions",
      permissions: "/permissions/",
    },
    /** Relative to `rolesBase`. */
    rolePaths: {
      list: "/list",
      user: (userId: string) => `/user/${userId}`,
      assign: "/assign",
      remove: "/remove",
    },
  },

  tenants: {
    base: `${API_V1}/auth/tenants`,
    /** POST — re-send onboarding verification to tenant contact (pending backend). */
    resendVerification: (tenantId: string) =>
      `${API_V1}/auth/tenants/${tenantId}/resend-verification`,
    /** POST — re-send set-password setup link to a not-yet-activated tenant user. */
    resendUserSetupLink: (tenantId: string, userId: string) =>
      `${API_V1}/auth/tenants/${tenantId}/users/${userId}/resend-setup-link`,
    applications: (tenantId: string) =>
      `${API_V1}/auth/tenants/${tenantId}/applications`,
    application: (tenantId: string, applicationId: string) =>
      `${API_V1}/auth/tenants/${tenantId}/applications/${applicationId}`,
    /** GET — list tenant↔tier assignments (platform admin). */
    tierList: `${API_V1}/auth/tenants/tier/list`,
    /** PATCH assign or change a tenant's tier. DELETE removes it. */
    tenantTier: (tenantId: string) => `${API_V1}/auth/tenants/${tenantId}/tier`,
    /** PATCH — top-up tenant budget (delta, not edit total). */
    tenantBudget: (tenantId: string) => `${API_V1}/auth/tenants/${tenantId}/budget`,
    /** PUT — rebalance Application budget allocations under a tenant. */
    budgetAllocation: (tenantId: string) =>
      `${API_V1}/auth/tenants/${tenantId}/budget-allocation`,
  },

  applications: {
    /** PUT — rebalance API Key budget allocations under one Application. */
    budgetAllocation: (applicationId: string) =>
      `${API_V1}/auth/applications/${applicationId}/budget-allocation`,
  },

  alerts: {
    base: `${API_V1}/alerts`,
    /** Relative to `alerts.base`. */
    paths: {
      definitions: "/definitions",
      definition: (id: number) => `/definitions/${id}`,
      definitionEnabled: (id: number) => `/definitions/${id}/enabled`,
      receivers: "/receivers",
      receiver: (id: number) => `/receivers/${id}`,
      routingRules: "/routing-rules",
      routingRule: (id: number) => `/routing-rules/${id}`,
      routingRulesTiming: "/routing-rules/timing",
      history: "/history",
    },
  },

  /** System-seeded notification/alert catalog (AI4IDS-3022). */
  notificationAlerts: {
    catalog: `${API_V1}/notification-alerts/catalog`,
    catalogByName: (name: string) =>
      `${API_V1}/notification-alerts/catalog/${encodeURIComponent(name)}`,
    monitoringCatalogByName: (name: string) =>
      `${API_V1}/notification-alerts/monitoring-catalog/${encodeURIComponent(name)}`,
    subscriptions: `${API_V1}/notification-alerts/subscriptions`,
    subscriptionById: (notificationId: number) =>
      `${API_V1}/notification-alerts/subscriptions/${notificationId}`,
  },

  platform: {
    models: {
      /** Platform model catalogue (OpenAI-compatible list owns GET /models). */
      base: `${API_V1}/models/list`,
      byId: (modelId: string) =>
        `${API_V1}/models/list/${encodeURIComponent(modelId)}`,
    },
    services: {
      base: `${API_V1}/services`,
      byId: (serviceId: string) => `${API_V1}/services/${serviceId}`,
      /** Public (no JWT required) — absent from api_permissions.json, so validate allows anonymous. */
      tryItList: `${API_V1}/services/try-it-service-list`,
    },
    tryIt: {
      /** @deprecated Prefer nmt.tryIt — kept for NMT callers */
      execute: `${API_V1}/nmt/try-it`,
      nmt: `${API_V1}/nmt/try-it`,
    },
    inferenceTypes: `${API_V1}/inference-types`,
    /** Platform-core config table. GET list (filter with `?type=`), POST, PATCH/DELETE by id. */
    configs: `${API_V1}/config`,
  },

  telemetry: {
    base: `${API_V1}/telemetry`,
    logsSearch: `${API_V1}/telemetry/logs/search`,
    logsAggregate: `${API_V1}/telemetry/logs/aggregate`,
    logsServices: `${API_V1}/telemetry/logs/services`,
    tracesSearch: `${API_V1}/telemetry/traces/search`,
    traceById: (traceId: string) => `${API_V1}/telemetry/traces/${traceId}`,
    tracesServices: `${API_V1}/telemetry/traces/services`,
    traceServiceOperations: (serviceName: string) =>
      `${API_V1}/telemetry/traces/services/${serviceName}/operations`,
  },

  featureFlags: {
    evaluate: `${API_V1}/feature-flags/evaluate`,
    evaluateBoolean: `${API_V1}/feature-flags/evaluate/boolean`,
    evaluateBulk: `${API_V1}/feature-flags/evaluate/bulk`,
    byName: (name: string) => `${API_V1}/feature-flags/${name}`,
    list: `${API_V1}/feature-flags`,
    sync: `${API_V1}/feature-flags/sync`,
  },

  pipeline: {
    inference: `${API_V1}/pipeline/inference`,
    info: `${API_V1}/pipeline/info`,
    health: `${API_V1}/pipeline/health`,
  },

  asr: {
    inference: `${API_V1}/asr/inference`,
    models: `${API_V1}/asr/models`,
    health: `${API_V1}/asr/health`,
    streamingInfo: `${API_V1}/asr/streaming/info`,
    config: `${API_V1}/asr/config`,
    streaming:
      process.env.NEXT_PUBLIC_ASR_STREAM_URL || "ws://localhost:8087/socket.io",
  },
  tts: {
    inference: `${API_V1}/tts/inference`,
    voices: `${API_V1}/tts/voices`,
    health: `${API_V1}/tts/health`,
    config: `${API_V1}/tts/config`,
  },
  nmt: {
    inference: `${API_V1}/nmt/inference`,
    models: `${API_V1}/nmt/models`,
    services: `${API_V1}/nmt/services`,
    languages: `${API_V1}/nmt/languages`,
    health: `${API_V1}/nmt/health`,
    config: `${API_V1}/nmt/config`,
  },
  llm: {
    chat: `${API_V1}/chat/completions`,
    inference: `${API_V1}/llm/inference`,
    /** Anonymous try-it (OpenAI-compatible body; no JWT). */
    tryIt: `${API_V1}/llm/try-it`,
    models: `${API_V1}/llm/models`,
    health: `${API_V1}/llm/health`,
  },
  ocr: {
    inference: `${API_V1}/ocr/inference`,
    health: `${API_V1}/ocr/health`,
  },
  transliteration: {
    inference: `${API_V1}/transliteration/inference`,
    health: `${API_V1}/transliteration/health`,
  },
  "language-detection": {
    inference: `${API_V1}/language-detection/inference`,
    health: `${API_V1}/language-detection/health`,
  },
  "speaker-diarization": {
    inference: `${API_V1}/speaker-diarization/inference`,
    health: `${API_V1}/speaker-diarization/health`,
  },
  "language-diarization": {
    inference: `${API_V1}/language-diarization/inference`,
    health: `${API_V1}/language-diarization/health`,
  },
  "audio-language-detection": {
    inference: `${API_V1}/audio-lang-detection/inference`,
    health: `${API_V1}/audio-lang-detection/health`,
  },
  ner: {
    inference: `${API_V1}/ner/inference`,
    health: `${API_V1}/ner/health`,
  },
  /** Inference service PII routes used by Policy Management. */
  pii: {
    base: `${API_V1}/pii`,
    /** Entity types the model detects for a language. */
    entities: `${API_V1}/pii/entities`,
    /** Runs a policy's PII definitions on sample text. */
    simulate: `${API_V1}/pii/simulate`,
  },
  policy: {
    /** Gateway prefix; service mounts routes at /v1 (see policy-service main.py). */
    base: `${API_V1}/policy-service`,
    health: `${API_V1}/policy-service/health`,
    piiTypes: `${API_V1}/policy-service/pii-types`,
    piiTypeById: (id: string) => `${API_V1}/policy-service/pii-types/${id}`,
    policies: `${API_V1}/policy-service/policies`,
    policyById: (id: string) => `${API_V1}/policy-service/policies/${id}`,
    policyStatus: (id: string) =>
      `${API_V1}/policy-service/policies/${id}/status`,
    auditLogs: `${API_V1}/policy-service/audit-logs`,
    auditLogById: (id: string) => `${API_V1}/policy-service/audit-logs/${id}`,
  },
  /** Platform-core policy hierarchy. */
  policyHierarchy: {
    /** GET list, POST, PATCH by id, DELETE by id. */
    categories: `${API_V1}/policies/categories`,
    categoryById: (id: number) => `${API_V1}/policies/categories/${id}`,
    categoryStatus: (id: number) => `${API_V1}/policies/categories/${id}/status`,
    /** GET list, POST, PATCH by id, DELETE by id. */
    subCategories: `${API_V1}/policies/sub-categories`,
    subCategoryById: (id: number) => `${API_V1}/policies/sub-categories/${id}`,
    subCategoryStatus: (id: number) => `${API_V1}/policies/sub-categories/${id}/status`,
    /** PII definitions. GET list, GET by id, POST, PUT (id in the body), DELETE. */
    policyTypes: `${API_V1}/policies/policy-types`,
    policyTypeById: (id: number) => `${API_V1}/policies/policy-types/${id}`,
    /** Policies under a sub-category. GET list, GET by id, POST, PUT (id in the body), DELETE. */
    policies: `${API_V1}/policies`,
    policyById: (id: number) => `${API_V1}/policies/${id}`,
  },
  metering: {
    base: `${API_V1}/metering`,
    overview: `${API_V1}/metering/overview`,
    tenantConsumption: `${API_V1}/metering/tenant-consumption`,
    modelConsumption: `${API_V1}/metering/model-consumption`,
  },

  tiers: {
    base: `${API_V1}/pay-per-use`,
    list: `${API_V1}/pay-per-use/tiers`,
    create: `${API_V1}/pay-per-use/tier`,
    update: `${API_V1}/pay-per-use/tier`,
    status: (tierId: string) =>
      `${API_V1}/pay-per-use/tier/${tierId}/status`,
  },

  /** Agentic framework: tool, skill and agent registry (harness-service). */
  agentRegistry: {
    /** GET — the limits the registry and runtime enforce, with this environment's settings. */
    limits: `${API_V1}/agents/limits`,
    toolServers: `${API_V1}/tool-servers`,
    toolServer: (serverId: string) => `${API_V1}/tool-servers/${encodeURIComponent(serverId)}`,
    toolServerRefresh: (serverId: string) =>
      `${API_V1}/tool-servers/${encodeURIComponent(serverId)}/refresh`,
    /** PUT / DELETE — the caller's institution's API key for the server. */
    toolServerCredential: (serverId: string) => `${API_V1}/tool-servers/${encodeURIComponent(serverId)}/credential`,
    toolServerVisibility: (serverId: string) => `${API_V1}/tool-servers/${encodeURIComponent(serverId)}/visibility`,
    toolServerShareKey: (serverId: string) => `${API_V1}/tool-servers/${encodeURIComponent(serverId)}/share-key`,
    /** GET — the tool catalog: own, global and other institutions' published shared tools. */
    tools: `${API_V1}/tools`,
    tool: (toolId: string) => `${API_V1}/tools/${encodeURIComponent(toolId)}`,
    /** POST — a new draft version from another. Per version: PATCH edits a draft, tests (POST runs one,
     *  GET lists them), review, status (deprecate or retire). */
    toolVersions: (toolId: string) => `${API_V1}/tools/${encodeURIComponent(toolId)}/versions`,
    toolVersion: (toolId: string, version: number) => `${API_V1}/tools/${encodeURIComponent(toolId)}/versions/${version}`,
    toolVersionTests: (toolId: string, version: number) => `${API_V1}/tools/${encodeURIComponent(toolId)}/versions/${version}/tests`,
    toolVersionReview: (toolId: string, version: number) => `${API_V1}/tools/${encodeURIComponent(toolId)}/versions/${version}/review`,
    toolVersionStatus: (toolId: string, version: number) => `${API_V1}/tools/${encodeURIComponent(toolId)}/versions/${version}/status`,
    /** PATCH — ADMIN only. `modelId` is the mm_models `model_id` hash. */
    modelToolCapability: (modelId: string) =>
      `${API_V1}/models/${encodeURIComponent(modelId)}/tool-capability`,
    toolCapabilityMarker: "/tool-capability",
    skills: `${API_V1}/skills`,
    skill: (skillId: string) => `${API_V1}/skills/${encodeURIComponent(skillId)}`,
    skillVisibility: (skillId: string) => `${API_V1}/skills/${encodeURIComponent(skillId)}/visibility`,
    /** GET — one version with its content. */
    skillVersion: (skillId: string, version: number) => `${API_V1}/skills/${encodeURIComponent(skillId)}/versions/${version}`,
    /** `step` is `publish` (draft → published) or `deprecate` (published → deprecated). */
    skillVersionStep: (skillId: string, version: number, step: "publish" | "deprecate") =>
      `${API_V1}/skills/${encodeURIComponent(skillId)}/versions/${version}/${step}`,
    agents: `${API_V1}/agents`,
    agent: (agentId: string) => `${API_V1}/agents/${encodeURIComponent(agentId)}`,
    agentVisibility: (agentId: string) => `${API_V1}/agents/${encodeURIComponent(agentId)}/visibility`,
    agentVersions: (agentId: string) => `${API_V1}/agents/${encodeURIComponent(agentId)}/versions`,
    agentVersion: (agentId: string, version: number) =>
      `${API_V1}/agents/${encodeURIComponent(agentId)}/versions/${version}`,
    /** POST runs one test of every bound tool; GET lists them. */
    agentVersionTests: (agentId: string, version: number) =>
      `${API_V1}/agents/${encodeURIComponent(agentId)}/versions/${version}/tests`,
    agentVersionReview: (agentId: string, version: number) =>
      `${API_V1}/agents/${encodeURIComponent(agentId)}/versions/${version}/review`,
    agentVersionStep: (agentId: string, version: number, step: "deprecate" | "retire") =>
      `${API_V1}/agents/${encodeURIComponent(agentId)}/versions/${version}/${step}`,
  },

  /** Agentic framework: runs and threads (harness-service). */
  harness: {
    runs: `${API_V1}/runs`,
    run: (runId: string) => `${API_V1}/runs/${encodeURIComponent(runId)}`,
    runEvents: (runId: string) => `${API_V1}/runs/${encodeURIComponent(runId)}/events`,
    runCancel: (runId: string) => `${API_V1}/runs/${encodeURIComponent(runId)}/cancel`,
  },

  usage: {
    base: `${API_V1}/pay-per-use`,
    summary: `${API_V1}/pay-per-use/usage-summary`,
    tenants: `${API_V1}/pay-per-use/usage-tenants`,
    tenant: `${API_V1}/pay-per-use/usage-tenant`,
    applicationsSummary: `${API_V1}/pay-per-use/usage-applications-summary`,
    applications: `${API_V1}/pay-per-use/usage-applications`,
    application: `${API_V1}/pay-per-use/usage-application`,
  },
} as const;

/** `/api/v1/{service}` prefix derived from inference routes (substring checks in interceptors). */
const inferenceServicePrefix = (inferencePath: string) =>
  inferencePath.replace(/\/inference$/, "");

/** Substrings matched against lowercase request URLs in axios interceptors */
export const API_URL_PATH_MARKERS = {
  modelManagement: "/model-management",
  asr: inferenceServicePrefix(apiEndpoints.asr.inference),
  nmt: inferenceServicePrefix(apiEndpoints.nmt.inference),
  tts: inferenceServicePrefix(apiEndpoints.tts.inference),
  llm: inferenceServicePrefix(apiEndpoints.llm.inference),
  pipeline: inferenceServicePrefix(apiEndpoints.pipeline.inference),
  ner: inferenceServicePrefix(apiEndpoints.ner.inference),
  ocr: inferenceServicePrefix(apiEndpoints.ocr.inference),
  transliteration: inferenceServicePrefix(
    apiEndpoints.transliteration.inference,
  ),
  languageDetection: inferenceServicePrefix(
    apiEndpoints["language-detection"].inference,
  ),
  speakerDiarization: inferenceServicePrefix(
    apiEndpoints["speaker-diarization"].inference,
  ),
  languageDiarization: inferenceServicePrefix(
    apiEndpoints["language-diarization"].inference,
  ),
  audioLangDetection: inferenceServicePrefix(
    apiEndpoints["audio-language-detection"].inference,
  ),
} as const;

/** HTTP paths for inference calls — used by trace/log UI filters */
export const INFERENCE_TRACE_PATHS: readonly string[] = [
  apiEndpoints.ocr.inference,
  apiEndpoints.nmt.inference,
  apiEndpoints.transliteration.inference,
  apiEndpoints.tts.inference,
  apiEndpoints.asr.inference,
  apiEndpoints.ner.inference,
];
