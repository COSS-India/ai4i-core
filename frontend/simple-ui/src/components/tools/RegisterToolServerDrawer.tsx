import {
  Alert,
  AlertDescription,
  AlertIcon,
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
import { FIELD_HINTS } from "../../config/fieldHints";
import {
  agentRegistryKeys,
  createToolCredential,
  createToolServer,
  type ToolCredentialKind,
  type ToolServerDetail,
  type ToolSourceType,
} from "../../services/agentRegistryService";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showToast } from "../../utils/toast";

const HINTS = FIELD_HINTS.toolServer;
const SERVER_NAME_RE = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/;
const HEADER_NAME_RE = /^[A-Za-z0-9-]+$/;

const CREDENTIAL_KIND_LABELS: Record<ToolCredentialKind, string> = {
  api_key_header: "API key header",
  bearer: "Bearer token",
  basic: "Basic auth",
};

type CredentialMode = "none" | "new";

interface FormState {
  name: string;
  sourceType: ToolSourceType;
  endpointUrl: string;
  openapiDoc: string;
  credentialMode: CredentialMode;
  credentialKind: ToolCredentialKind;
  headerName: string;
}

const INITIAL_FORM: FormState = {
  name: "",
  sourceType: "mcp_remote",
  endpointUrl: "",
  openapiDoc: "",
  credentialMode: "none",
  credentialKind: "api_key_header",
  headerName: "",
};

type FieldErrors = Partial<Record<"name" | "endpointUrl" | "openapiDoc" | "headerName" | "secret", string>>;

function parseOpenapiDoc(text: string): { value?: Record<string, unknown>; error?: string } {
  if (!text.trim()) return { error: "Paste the OpenAPI document." };
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { error: "The document must be a JSON object." };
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

function validate(form: FormState, secret: string, reuseCredential: boolean): FieldErrors {
  const needsCredential = form.credentialMode === "new" && !reuseCredential;
  const checks: FieldErrors = {
    name: nameError(form.name),
    endpointUrl: endpointUrlError(form.endpointUrl),
    openapiDoc: form.sourceType === "openapi" ? parseOpenapiDoc(form.openapiDoc).error : undefined,
    headerName:
      needsCredential && form.credentialKind === "api_key_header" && !HEADER_NAME_RE.test(form.headerName)
        ? "Letters, digits and hyphens only."
        : undefined,
    secret: needsCredential && !secret ? "Enter the secret." : undefined,
  };
  // Keep only fields that failed: callers treat any key as a blocking error.
  return Object.fromEntries(Object.entries(checks).filter(([, message]) => message)) as FieldErrors;
}

function discoveryErrorTitle(code: string | null): string {
  if (code === "EGRESS_DENIED") return "Endpoint not allowed";
  if (code === "DISCOVERY_FAILED") return "Tool discovery failed";
  return "Could not register the server";
}

/**
 * Stores a new credential when one is needed (and none was saved by an earlier
 * attempt), then registers the server, which runs tool discovery.
 */
async function registerServer(
  form: FormState,
  secret: string,
  savedCredentialId: string | null,
  onCredentialSaved: (credentialId: string) => void,
): Promise<ToolServerDetail> {
  let credentialId = savedCredentialId ?? undefined;
  if (form.credentialMode === "new" && !credentialId) {
    const credential = await createToolCredential({
      kind: form.credentialKind,
      header_name: form.credentialKind === "api_key_header" ? form.headerName : undefined,
      secret,
    });
    credentialId = credential.id;
    onCredentialSaved(credential.id);
  }
  return createToolServer({
    name: form.name,
    source_type: form.sourceType,
    endpoint_url: form.endpointUrl,
    openapi_doc: form.sourceType === "openapi" ? parseOpenapiDoc(form.openapiDoc).value : undefined,
    credential_id: form.credentialMode === "new" ? credentialId : undefined,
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
  /** A credential saved by an earlier attempt will be reused, so no secret is asked for. */
  reuseCredential: boolean;
};

function NewCredentialFields({
  form,
  errors,
  update,
  secret,
  onSecretChange,
  showSecret,
  onToggleShowSecret,
  reuseCredential,
}: Readonly<CredentialSectionProps>) {
  return (
    <>
      {reuseCredential ? (
        <Alert status="info" borderRadius="md">
          <AlertIcon />
          <AlertDescription fontSize="sm">
            The credential from your last attempt is saved and will be reused. Change the
            credential type or header to enter a new secret.
          </AlertDescription>
        </Alert>
      ) : null}
      <FormControl isRequired>
        <FieldLabel hint={HINTS.credentialKind.tip}>Type</FieldLabel>
        <Select
          value={form.credentialKind}
          onChange={(e) => update("credentialKind", e.target.value as ToolCredentialKind)}
        >
          {(Object.keys(CREDENTIAL_KIND_LABELS) as ToolCredentialKind[]).map((kind) => (
            <option key={kind} value={kind}>
              {CREDENTIAL_KIND_LABELS[kind]}
            </option>
          ))}
        </Select>
      </FormControl>
      {form.credentialKind === "api_key_header" ? (
        <FormControl isRequired isInvalid={!!errors.headerName}>
          <FieldLabel hint={HINTS.headerName.tip}>Header name</FieldLabel>
          <Input
            value={form.headerName}
            onChange={(e) => update("headerName", e.target.value.trim())}
            placeholder={HINTS.headerName.placeholder}
            maxLength={100}
            autoComplete="off"
          />
          <FieldFeedback error={errors.headerName} />
        </FormControl>
      ) : null}
      {reuseCredential ? null : (
        <SecretField
          value={secret}
          onChange={onSecretChange}
          showSecret={showSecret}
          onToggleShowSecret={onToggleShowSecret}
          error={errors.secret}
          hint={form.credentialKind === "basic" ? HINTS.secret.helper : undefined}
        />
      )}
    </>
  );
}

function CredentialSection(props: Readonly<CredentialSectionProps>) {
  const { form, update } = props;
  return (
    <FormSection title="Credential">
      <FormControl as="fieldset">
        <FieldLabel hint={HINTS.credential.tip} formLabelProps={{ as: "legend" }}>
          Authentication
        </FieldLabel>
        <RadioGroup
          value={form.credentialMode}
          onChange={(v) => update("credentialMode", v as CredentialMode)}
        >
          <Stack direction="row" spacing={6}>
            <Radio value="none">None</Radio>
            <Radio value="new">New credential</Radio>
          </Stack>
        </RadioGroup>
      </FormControl>
      {form.credentialMode === "new" ? <NewCredentialFields {...props} /> : null}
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
  // The secret lives only here until it is submitted, then is cleared.
  const [secret, setSecret] = useState("");
  const [showSecret, setShowSecret] = useState(false);
  // A credential already stored by an earlier attempt whose discovery failed.
  const [savedCredentialId, setSavedCredentialId] = useState<string | null>(null);
  const [submitted, setSubmitted] = useState(false);
  const [isSubmitting, setSubmitting] = useState(false);
  const [apiError, setApiError] = useState<AgenticApiError | null>(null);

  const reuseCredential = form.credentialMode === "new" && savedCredentialId !== null;
  const errors = submitted ? validate(form, secret, reuseCredential) : {};

  const reset = () => {
    setForm(INITIAL_FORM);
    setSecret("");
    setShowSecret(false);
    setSavedCredentialId(null);
    setSubmitted(false);
    setApiError(null);
  };

  const handleClose = () => {
    reset();
    onClose();
  };

  const update: UpdateField = (key, value) => {
    setForm((prev) => ({ ...prev, [key]: value }));
    if (key === "credentialMode" || key === "credentialKind" || key === "headerName") {
      setSavedCredentialId(null);
    }
  };

  const handleCredentialSaved = (credentialId: string) => {
    setSavedCredentialId(credentialId);
    setSecret("");
  };

  const handleSubmit = async () => {
    setSubmitted(true);
    setApiError(null);
    if (Object.keys(validate(form, secret, reuseCredential)).length > 0) return;
    setSubmitting(true);
    try {
      const server = await registerServer(form, secret, savedCredentialId, handleCredentialSaved);
      await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers });
      await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolCatalog });
      await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists });
      queryClient.setQueryData(agentRegistryKeys.toolServer(server.id), server);
      showToast({
        type: "success",
        message: `Tool server '${server.name}' registered with ${server.tools.length} tool(s).`,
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
      description="The platform connects to the server and discovers its tools. Each tool starts as a draft version."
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
          reuseCredential={reuseCredential}
        />
      </VStack>
    </FormDrawer>
  );
}
