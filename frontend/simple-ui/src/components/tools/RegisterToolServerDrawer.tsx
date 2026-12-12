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
const DISCOVERY_CODES = new Set(["DISCOVERY_FAILED", "EGRESS_DENIED"]);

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

function validate(form: FormState, secret: string, reuseCredential: boolean): FieldErrors {
  const errors: FieldErrors = {};
  if (!SERVER_NAME_RE.test(form.name)) errors.name = "Use a lowercase reverse-DNS name, e.g. in.acme.crm.";
  else if (form.name.length > 128) errors.name = "Up to 128 characters.";
  try {
    const url = new URL(form.endpointUrl);
    if (url.protocol !== "https:" && url.protocol !== "http:") errors.endpointUrl = "Enter an http(s) URL.";
  } catch {
    errors.endpointUrl = "Enter a valid URL.";
  }
  if (form.endpointUrl.length > 500) errors.endpointUrl = "Up to 500 characters.";
  if (form.sourceType === "openapi") {
    const doc = parseOpenapiDoc(form.openapiDoc);
    if (doc.error) errors.openapiDoc = doc.error;
  }
  if (form.credentialMode === "new" && !reuseCredential) {
    if (form.credentialKind === "api_key_header" && !HEADER_NAME_RE.test(form.headerName)) {
      errors.headerName = "Letters, digits and hyphens only.";
    }
    if (!secret) errors.secret = "Enter the secret.";
  }
  return errors;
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

  const update = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
    if (key === "credentialMode" || key === "credentialKind" || key === "headerName") {
      setSavedCredentialId(null);
    }
  };

  const handleSubmit = async () => {
    setSubmitted(true);
    setApiError(null);
    if (Object.keys(validate(form, secret, reuseCredential)).length > 0) return;
    setSubmitting(true);
    try {
      let credentialId = savedCredentialId ?? undefined;
      if (form.credentialMode === "new" && !credentialId) {
        const credential = await createToolCredential({
          kind: form.credentialKind,
          header_name: form.credentialKind === "api_key_header" ? form.headerName : undefined,
          secret,
        });
        credentialId = credential.id;
        setSavedCredentialId(credential.id);
        setSecret("");
      }
      const server = await createToolServer({
        name: form.name,
        source_type: form.sourceType,
        endpoint_url: form.endpointUrl,
        openapi_doc: form.sourceType === "openapi" ? parseOpenapiDoc(form.openapiDoc).value : undefined,
        credential_id: form.credentialMode === "new" ? credentialId : undefined,
      });
      await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers });
      await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolCatalog });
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

  const errorTitle =
    apiError?.code && DISCOVERY_CODES.has(apiError.code)
      ? apiError.code === "EGRESS_DENIED"
        ? "Endpoint not allowed"
        : "Tool discovery failed"
      : "Could not register the server";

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
        {apiError ? <ApiErrorAlert error={apiError} title={errorTitle} /> : null}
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
            {errors.name ? <FormErrorMessage>{errors.name}</FormErrorMessage> : <FieldHint>{HINTS.name.helper}</FieldHint>}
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
            {errors.endpointUrl ? (
              <FormErrorMessage>{errors.endpointUrl}</FormErrorMessage>
            ) : (
              <FieldHint>{HINTS.endpointUrl.helper}</FieldHint>
            )}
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
              {errors.openapiDoc ? (
                <FormErrorMessage>{errors.openapiDoc}</FormErrorMessage>
              ) : (
                <FieldHint>{HINTS.openapiDoc.helper}</FieldHint>
              )}
            </FormControl>
          ) : null}
        </FormSection>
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
          {form.credentialMode === "new" && reuseCredential ? (
            <Alert status="info" borderRadius="md">
              <AlertIcon />
              <AlertDescription fontSize="sm">
                The credential from your last attempt is saved and will be reused. Change the
                credential type or header to enter a new secret.
              </AlertDescription>
            </Alert>
          ) : null}
          {form.credentialMode === "new" ? (
            <>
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
                  {errors.headerName ? <FormErrorMessage>{errors.headerName}</FormErrorMessage> : null}
                </FormControl>
              ) : null}
              {reuseCredential ? null : (
                <FormControl isRequired isInvalid={!!errors.secret}>
                  <FieldLabel hint={HINTS.secret.tip}>Secret</FieldLabel>
                  <InputGroup>
                    <Input
                      type={showSecret ? "text" : "password"}
                      value={secret}
                      onChange={(e) => setSecret(e.target.value)}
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
                        onClick={() => setShowSecret((v) => !v)}
                      />
                    </InputRightElement>
                  </InputGroup>
                  {errors.secret ? (
                    <FormErrorMessage>{errors.secret}</FormErrorMessage>
                  ) : form.credentialKind === "basic" ? (
                    <FieldHint>{HINTS.secret.helper}</FieldHint>
                  ) : null}
                </FormControl>
              )}
            </>
          ) : null}
        </FormSection>
      </VStack>
    </FormDrawer>
  );
}
