import {
  FormControl,
  FormErrorMessage,
  IconButton,
  Input,
  InputGroup,
  InputRightElement,
  Radio,
  RadioGroup,
  Select,
  Stack,
  Textarea,
  VStack,
} from "@chakra-ui/react";
import { ViewIcon, ViewOffIcon } from "@chakra-ui/icons";
import { useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import FormSection from "../common/FormSection";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import VisibilityChoice from "../agentic/VisibilityChoice";
import { FIELD_HINTS } from "../../config/fieldHints";
import {
  agentRegistryKeys,
  createToolServer,
  type AuthScheme,
  type ToolServerDetail,
  type ToolSourceType,
  type Visibility,
} from "../../services/agentRegistryService";
import { useRegistryLimits } from "../../hooks/useAgentRegistry";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { formatFileSize } from "../../utils/helpers";
import { jsonByteSize } from "../../utils/jsonSchemaExample";
import { showToast } from "../../utils/toast";

const HINTS = FIELD_HINTS.toolServer;
const SERVER_NAME_RE = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/;
const HEADER_NAME_RE = /^[A-Za-z0-9-]{1,100}$/;

type CredentialMode = "none" | "key";

interface FormState {
  name: string;
  sourceType: ToolSourceType;
  endpointUrl: string;
  openapiDoc: string;
  credentialMode: CredentialMode;
  headerName: string;
  /** "" = the key is sent as entered. */
  authScheme: AuthScheme | "";
  visibility: Visibility;
}

const INITIAL_FORM: FormState = {
  name: "",
  sourceType: "mcp_remote",
  endpointUrl: "",
  openapiDoc: "",
  credentialMode: "none",
  headerName: "X-Api-Key",
  authScheme: "",
  visibility: "public",
};

type FieldErrors = Partial<Record<"name" | "endpointUrl" | "openapiDoc" | "headerName" | "secret", string>>;

function parseOpenapiDoc(text: string, maxBytes?: number): { value?: Record<string, unknown>; error?: string } {
  if (!text.trim()) return { error: "Paste the OpenAPI document." };
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { error: "The document must be a JSON object." };
    }
    if (maxBytes !== undefined && jsonByteSize(parsed) > maxBytes) {
      return { error: `The document is larger than ${formatFileSize(maxBytes)}.` };
    }
    return { value: parsed as Record<string, unknown> };
  } catch (e) {
    return { error: `Invalid JSON: ${e instanceof Error ? e.message : "parse error"}` };
  }
}

function nameError(name: string): string | undefined {
  if (!SERVER_NAME_RE.test(name)) return "Use a lowercase reverse-DNS name, e.g. in.acme.crm.";
  if (name.length > 128) return "Up to 128 characters.";
  return undefined;
}

function endpointUrlError(endpointUrl: string): string | undefined {
  if (endpointUrl.length > 500) return "Up to 500 characters.";
  try {
    const { protocol } = new URL(endpointUrl);
    return protocol === "https:" || protocol === "http:" ? undefined : "Enter an http(s) URL.";
  } catch {
    return "Enter a valid URL.";
  }
}

function validate(form: FormState, secret: string, openapiMaxBytes?: number): FieldErrors {
  const needsKey = form.credentialMode === "key";
  const checks: FieldErrors = {
    name: nameError(form.name),
    endpointUrl: endpointUrlError(form.endpointUrl),
    openapiDoc: form.sourceType === "openapi" ? parseOpenapiDoc(form.openapiDoc, openapiMaxBytes).error : undefined,
    headerName: needsKey && !HEADER_NAME_RE.test(form.headerName) ? "Letters, digits and hyphens only." : undefined,
    secret: needsKey && !secret ? "Enter the API key." : undefined,
  };
  // Keep only fields that failed: callers treat any key as a blocking error.
  return Object.fromEntries(Object.entries(checks).filter(([, message]) => message)) as FieldErrors;
}

function discoveryErrorTitle(code: string | null): string {
  if (code === "EGRESS_DENIED") return "Endpoint not allowed";
  if (code === "DISCOVERY_FAILED") return "Tool discovery failed";
  return "Could not register the server";
}

/** Registers the server, which runs tool discovery with the key, and stores the key as the institution's. */
function registerServer(form: FormState, secret: string): Promise<ToolServerDetail> {
  const withKey = form.credentialMode === "key";
  return createToolServer({
    name: form.name,
    source_type: form.sourceType,
    endpoint_url: form.endpointUrl,
    openapi_doc: form.sourceType === "openapi" ? parseOpenapiDoc(form.openapiDoc).value : undefined,
    ...(withKey
      ? {
          auth_header: form.headerName,
          api_key: secret,
          ...(form.authScheme ? { auth_scheme: form.authScheme } : {}),
        }
      : {}),
    visibility: form.visibility,
  });
}

/** A field's error when it has one, otherwise its helper hint (if any). */
function FieldFeedback({ error, hint }: Readonly<{ error?: string; hint?: string }>) {
  if (error) return <FormErrorMessage>{error}</FormErrorMessage>;
  return hint ? <FieldHint>{hint}</FieldHint> : null;
}

type UpdateField = <K extends keyof FormState>(key: K, value: FormState[K]) => void;

type SectionProps = {
  form: FormState;
  errors: FieldErrors;
  update: UpdateField;
};

function ServerSection({ form, errors, update }: Readonly<SectionProps>) {
  return (
    <FormSection title="Server">
      <FormControl isRequired isInvalid={!!errors.name}>
        <FieldLabel hint={HINTS.name.tip}>Name</FieldLabel>
        <Input
          value={form.name}
          onChange={(e) => update("name", e.target.value.trim())}
          placeholder={HINTS.name.placeholder}
          maxLength={128}
          autoComplete="off"
        />
        <FieldFeedback error={errors.name} hint={HINTS.name.helper} />
      </FormControl>
      <FormControl isRequired>
        <FieldLabel hint={HINTS.sourceType.tip}>Source type</FieldLabel>
        <Select
          value={form.sourceType}
          onChange={(e) => update("sourceType", e.target.value as ToolSourceType)}
        >
          <option value="mcp_remote">MCP (remote server)</option>
          <option value="openapi">OpenAPI</option>
        </Select>
      </FormControl>
      <FormControl isRequired isInvalid={!!errors.endpointUrl}>
        <FieldLabel hint={HINTS.endpointUrl.tip}>Endpoint URL</FieldLabel>
        <Input
          type="url"
          value={form.endpointUrl}
          onChange={(e) => update("endpointUrl", e.target.value.trim())}
          placeholder={HINTS.endpointUrl.placeholder}
          maxLength={500}
          autoComplete="off"
        />
        <FieldFeedback error={errors.endpointUrl} hint={HINTS.endpointUrl.helper} />
      </FormControl>
      {form.sourceType === "openapi" ? (
        <FormControl isRequired isInvalid={!!errors.openapiDoc}>
          <FieldLabel hint={HINTS.openapiDoc.tip}>OpenAPI document</FieldLabel>
          <Textarea
            value={form.openapiDoc}
            onChange={(e) => update("openapiDoc", e.target.value)}
            fontFamily="mono"
            fontSize="xs"
            rows={12}
            spellCheck={false}
            placeholder='{ "openapi": "3.1.0", "paths": { … } }'
          />
          <FieldFeedback error={errors.openapiDoc} hint={HINTS.openapiDoc.helper} />
        </FormControl>
      ) : null}
    </FormSection>
  );
}

type SecretFieldProps = {
  value: string;
  onChange: (value: string) => void;
  showSecret: boolean;
  onToggleShowSecret: () => void;
  error?: string;
  hint?: string;
};

function SecretField({ value, onChange, showSecret, onToggleShowSecret, error, hint }: Readonly<SecretFieldProps>) {
  return (
    <FormControl isRequired isInvalid={!!error}>
      <FieldLabel hint={HINTS.secret.tip}>Secret</FieldLabel>
      <InputGroup>
        <Input
          type={showSecret ? "text" : "password"}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          maxLength={8192}
          autoComplete="new-password"
          spellCheck={false}
        />
        <InputRightElement width="3rem">
          <IconButton
            aria-label={showSecret ? "Hide secret" : "Show secret"}
            icon={showSecret ? <ViewIcon /> : <ViewOffIcon />}
            h="1.75rem"
            size="sm"
            variant="ghost"
            onClick={onToggleShowSecret}
          />
        </InputRightElement>
      </InputGroup>
      <FieldFeedback error={error} hint={hint} />
    </FormControl>
  );
}

type CredentialSectionProps = SectionProps & {
  secret: string;
  onSecretChange: (value: string) => void;
  showSecret: boolean;
  onToggleShowSecret: () => void;
};

function CredentialSection({
  form,
  errors,
  update,
  secret,
  onSecretChange,
  showSecret,
  onToggleShowSecret,
}: Readonly<CredentialSectionProps>) {
  return (
    <FormSection title="API key">
      <FormControl as="fieldset">
        <FieldLabel hint={HINTS.credential.tip} formLabelProps={{ as: "legend" }}>
          Authentication
        </FieldLabel>
        <RadioGroup value={form.credentialMode} onChange={(v) => update("credentialMode", v as CredentialMode)}>
          <Stack direction="row" spacing={6}>
            <Radio value="none">None</Radio>
            <Radio value="key">API key in a header</Radio>
          </Stack>
        </RadioGroup>
      </FormControl>
      {form.credentialMode === "key" ? (
        <>
          <FormControl>
            <FieldLabel hint={HINTS.authScheme.tip}>Key format</FieldLabel>
            <Select
              value={form.authScheme}
              onChange={(e) => {
                const scheme = e.target.value as AuthScheme | "";
                update("authScheme", scheme);
                // Bearer and Basic go in Authorization.
                if (scheme && form.headerName === INITIAL_FORM.headerName) update("headerName", "Authorization");
              }}
            >
              <option value="">As entered</option>
              <option value="Bearer">Bearer token (sent as &quot;Bearer &lt;key&gt;&quot;)</option>
              <option value="Basic">Basic auth (enter user:password)</option>
            </Select>
          </FormControl>
          <FormControl isRequired isInvalid={!!errors.headerName}>
            <FieldLabel hint={HINTS.headerName.tip}>Header name</FieldLabel>
            <Input
              value={form.headerName}
              onChange={(e) => update("headerName", e.target.value.trim())}
              placeholder={HINTS.headerName.placeholder}
              maxLength={100}
              autoComplete="off"
            />
            <FieldFeedback error={errors.headerName} hint={HINTS.headerName.helper} />
          </FormControl>
          <SecretField
            value={secret}
            onChange={onSecretChange}
            showSecret={showSecret}
            onToggleShowSecret={onToggleShowSecret}
            error={errors.secret}
            hint={form.authScheme ? HINTS.secret.schemeHelper : HINTS.secret.helper}
          />
        </>
      ) : null}
    </FormSection>
  );
}

function SharingSection({ form, update }: Readonly<SectionProps>) {
  return (
    <FormSection title="Sharing">
      <VisibilityChoice
        value={form.visibility}
        onChange={(v) => update("visibility", v)}
        what="its tools once they are tested and approved"
      />
    </FormSection>
  );
}

type RegisterToolServerDrawerProps = {
  isOpen: boolean;
  onClose: () => void;
  onCreated: (server: ToolServerDetail) => void;
};

export default function RegisterToolServerDrawer({
  isOpen,
  onClose,
  onCreated,
}: Readonly<RegisterToolServerDrawerProps>) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<FormState>(INITIAL_FORM);
  // The key lives only here until it is submitted, then is cleared.
  const [secret, setSecret] = useState("");
  const [showSecret, setShowSecret] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [isSubmitting, setSubmitting] = useState(false);
  const [apiError, setApiError] = useState<AgenticApiError | null>(null);

  const openapiMaxBytes = useRegistryLimits("tools").data?.tool.openapi_doc_max_bytes;
  const errors = submitted ? validate(form, secret, openapiMaxBytes) : {};

  const reset = () => {
    setForm(INITIAL_FORM);
    setSecret("");
    setShowSecret(false);
    setSubmitted(false);
    setApiError(null);
  };

  const handleClose = () => {
    reset();
    onClose();
  };

  const update: UpdateField = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));

  const handleSubmit = async () => {
    setSubmitted(true);
    setApiError(null);
    if (Object.keys(validate(form, secret, openapiMaxBytes)).length > 0) return;
    setSubmitting(true);
    try {
      const server = await registerServer(form, secret);
      await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers });
      await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists });
      queryClient.setQueryData(agentRegistryKeys.toolServer(server.id), server);
      showToast({
        type: "success",
        message: `Tool server '${server.name}' registered with ${server.tools.length} draft tool(s). Test and review them to publish them.`,
      });
      reset();
      onClose();
      onCreated(server);
    } catch (error) {
      setApiError(parseAgenticError(error, "Could not register the tool server."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <FormDrawer
      isOpen={isOpen}
      onClose={handleClose}
      size="wide"
      lockDismiss={isSubmitting}
      title="Register tool server"
      description="The platform connects to the server and discovers its tools. Each tool starts as a draft: set its output schema, test it and approve it to publish it."
      footer={
        <FormActions
          submitLabel="Register server"
          onCancel={handleClose}
          onSubmit={() => void handleSubmit()}
          isLoading={isSubmitting}
          loadingText="Discovering tools..."
          justify="space-between"
          pt={0}
        />
      }
    >
      <VStack align="stretch" spacing={5}>
        {apiError ? <ApiErrorAlert error={apiError} title={discoveryErrorTitle(apiError.code)} /> : null}
        <ServerSection form={form} errors={errors} update={update} />
        <CredentialSection
          form={form}
          errors={errors}
          update={update}
          secret={secret}
          onSecretChange={setSecret}
          showSecret={showSecret}
          onToggleShowSecret={() => setShowSecret((v) => !v)}
        />
        <SharingSection form={form} errors={errors} update={update} />
      </VStack>
    </FormDrawer>
  );
}
