import {
  Accordion,
  AccordionButton,
  AccordionIcon,
  AccordionItem,
  AccordionPanel,
  Alert,
  AlertDescription,
  AlertIcon,
  AlertTitle,
  Box,
  Button,
  Center,
  FormControl,
  FormErrorMessage,
  HStack,
  NumberInput,
  NumberInputField,
  Select,
  SimpleGrid,
  Text,
  Textarea,
  VStack,
} from "@chakra-ui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import FormSection from "../common/FormSection";
import LoadingSpinner from "../common/LoadingSpinner";
import ReadOnlyField from "../common/ReadOnlyField";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import ReviewPanel from "../agentic/ReviewPanel";
import TestResultView, { TestOutcomeBadge } from "../agentic/TestResultView";
import { isInReview, JsonBlock, ShortHash, SideEffectBadge, ToolStatusBadge } from "../agentic/agenticDisplay";
import {
  agentRegistryKeys,
  createToolVersion,
  getTool,
  listToolVersionTests,
  reviewToolVersion,
  setToolVersionStatus,
  testToolVersion,
  updateToolVersion,
  type LimitRange,
  type ReviewBody,
  type TestCallResult,
  type ToolDetail,
  type ToolTestItem,
  type ToolVersionDetail,
} from "../../services/agentRegistryService";
import { useRegistryLimits } from "../../hooks/useAgentRegistry";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { exampleFromSchema, parseJsonObject } from "../../utils/jsonSchemaExample";
import { showToast } from "../../utils/toast";
import { fmtDate } from "../../utils/valueFormatters";

/** A test's output when this drawer ran it; otherwise only why it failed. */
function TestOutput({ test, result }: Readonly<{ test: ToolTestItem; result: TestCallResult | null }>) {
  if (result) return <TestResultView result={result} label={`Output of the test at ${test.tested_at}`} />;
  return (
    <HStack spacing={2}>
      {test.error_code ? (
        <Text fontSize="xs" fontFamily="mono" color="red.600">
          {test.error_code}
        </Text>
      ) : null}
      <Text fontSize="xs" color="ink.500">
        The output isn&apos;t kept. Run the test again to see it.
      </Text>
    </HStack>
  );
}

/** Why the reviewer can't approve the version yet; null when its newest test of the current definition passed. */
function toolApproveBlockedReason(version: ToolVersionDetail, tests: ToolTestItem[]): string | null {
  if (!version.output_schema) return "Set an output schema first: every result of the tool is checked against it.";
  const latest = tests[0];
  if (!latest || !latest.current) return "Test this version as it is now before approving it.";
  if (!latest.passed) return "The newest test failed. Reject the version with a comment, or fix it and test again.";
  return null;
}

function pretty(value: unknown): string {
  return value === null || value === undefined ? "" : JSON.stringify(value, null, 2);
}

type ToolDrawerProps = {
  toolId: string | null;
  /**
   * tools.write on a tool the caller may change (its institution owns it, or it is
   * platform-wide and the caller is the adopter admin): edit, test, copy versions.
   */
  canEdit: boolean;
  /** tools.publish on such a tool: review, deprecate and retire versions. */
  canPublish: boolean;
  onClose: () => void;
  onChanged: () => Promise<void>;
};

/** One tool and its versions: each version's definition, output schema and limits, review tests and review. */
export default function ToolDrawer({ toolId, canEdit, canPublish, onClose, onChanged }: Readonly<ToolDrawerProps>) {
  const toolQuery = useQuery({
    queryKey: agentRegistryKeys.tool(toolId ?? ""),
    queryFn: () => getTool(toolId ?? ""),
    enabled: toolId !== null,
  });
  const tool = toolQuery.data;
  return (
    <FormDrawer
      isOpen={toolId !== null}
      onClose={onClose}
      size="wide"
      title={tool?.name ?? "Tool"}
      description={tool?.versions[0]?.upstream_name}
      footer={<FormActions hideSubmit cancelLabel="Close" onCancel={onClose} pt={0} />}
    >
      {toolQuery.isLoading ? (
        <Center py={10}>
          <LoadingSpinner label="Loading tool..." />
        </Center>
      ) : null}
      {toolQuery.isError ? (
        <ApiErrorAlert error={parseAgenticError(toolQuery.error, "Could not load this tool.")} title="Could not load the tool" />
      ) : null}
      {tool ? <ToolBody key={tool.id} tool={tool} canEdit={canEdit} canPublish={canPublish} onChanged={onChanged} /> : null}
    </FormDrawer>
  );
}

function ToolBody({
  tool,
  canEdit,
  canPublish,
  onChanged,
}: Readonly<{ tool: ToolDetail; canEdit: boolean; canPublish: boolean; onChanged: () => Promise<void> }>) {
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<number | null>(null);
  const version = tool.versions.find((v) => v.version === selected) ?? tool.versions[0];

  const refresh = async (updated?: ToolDetail) => {
    if (updated) queryClient.setQueryData(agentRegistryKeys.tool(tool.id), updated);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.tool(tool.id) }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
      onChanged(),
    ]);
  };

  if (!version) return <Text fontSize="sm">This tool has no version you can see.</Text>;
  return (
    <VStack align="stretch" spacing={5}>
      {tool.removed_at ? (
        <Alert status="warning" borderRadius="md">
          <AlertIcon />
          {`Its server no longer lists this tool (since ${fmtDate(tool.removed_at)}): no version of it is called until a refresh finds it again.`}
        </Alert>
      ) : null}
      <FormControl>
        <FieldLabel hint="A published version never changes: a change is a new version.">Version</FieldLabel>
        <Select
          value={version.version}
          onChange={(e) => setSelected(Number(e.target.value))}
          aria-label={`Version of ${tool.name}`}
          maxW="sm"
        >
          {tool.versions.map((v) => (
            <option key={v.version} value={v.version}>
              {`Version ${v.version} · ${v.status.replace("_", " ")}`}
            </option>
          ))}
        </Select>
      </FormControl>
      <VersionBody
        key={version.version}
        tool={tool}
        version={version}
        canEdit={canEdit}
        canPublish={canPublish}
        onChanged={refresh}
        onCreated={async (updated) => {
          setSelected(updated.versions[0].version);
          await refresh(updated);
        }}
      />
    </VStack>
  );
}

function VersionBody({
  tool,
  version,
  canEdit,
  canPublish,
  onChanged,
  onCreated,
}: Readonly<{
  tool: ToolDetail;
  version: ToolVersionDetail;
  canEdit: boolean;
  canPublish: boolean;
  onChanged: (t?: ToolDetail) => Promise<void>;
  onCreated: (t: ToolDetail) => Promise<void>;
}>) {
  const testsQuery = useQuery({
    queryKey: agentRegistryKeys.toolVersionTests(tool.id, version.version),
    queryFn: () => listToolVersionTests(tool.id, version.version),
    enabled: canEdit || canPublish,
  });
  const tests = testsQuery.data ?? [];
  const open = isInReview(version.status);
  const inReview = tool.versions.find((v) => isInReview(v.status));

  return (
    <VStack align="stretch" spacing={5}>
      <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
        <ReadOnlyField label="Status">
          <ToolStatusBadge status={version.status} />
        </ReadOnlyField>
        <ReadOnlyField label="Side effect">
          <SideEffectBadge sideEffect={version.side_effect} />
        </ReadOnlyField>
        <ReadOnlyField label="Definition">
          <ShortHash value={version.definition_hash} />
        </ReadOnlyField>
        {version.published_at ? (
          <ReadOnlyField label="Published" fullWidth>
            {`${fmtDate(version.published_at)}${version.published_by ? ` by ${version.published_by}` : ""}`}
          </ReadOnlyField>
        ) : null}
      </SimpleGrid>
      {version.review_comment ? (
        <Alert status={version.status === "review_failed" ? "error" : "info"} borderRadius="md" alignItems="flex-start">
          <AlertIcon mt={0.5} />
          <Box>
            <AlertTitle fontSize="sm">
              {version.status === "review_failed" ? "Review failed" : "Review comment"}
              {version.reviewed_by ? ` · ${version.reviewed_by}` : ""}
            </AlertTitle>
            <AlertDescription fontSize="sm" whiteSpace="pre-wrap">
              {version.review_comment}
            </AlertDescription>
          </Box>
        </Alert>
      ) : null}
      <FormSection title="Definition">
        <Text fontSize="sm" whiteSpace="pre-wrap" wordBreak="break-word">
          {version.description || "No description."}
        </Text>
        <Box>
          <Text fontSize="sm" color="ink.500" mb={1}>
            Input schema
          </Text>
          <JsonBlock value={version.input_schema} label={`Input schema of ${tool.name}`} />
        </Box>
        {canEdit && open ? null : (
          <>
            <Box>
              <Text fontSize="sm" color="ink.500" mb={1}>
                Output schema
              </Text>
              {version.output_schema ? (
                <JsonBlock value={version.output_schema} label={`Output schema of ${tool.name}`} />
              ) : (
                <Text fontSize="sm">None yet.</Text>
              )}
            </Box>
            <Text fontSize="xs" color="ink.500">
              {`Timeout ${version.timeout_ms} ms · max output ${version.max_output_bytes} bytes`}
            </Text>
          </>
        )}
      </FormSection>
      {canEdit && open ? <OutputSchemaEditor tool={tool} version={version} onSaved={onChanged} /> : null}
      {canEdit && open ? <LimitsEditor tool={tool} version={version} onSaved={onChanged} /> : null}
      {canEdit && version.status !== "retired" ? (
        <ToolTester tool={tool} version={version} tests={tests} isLoading={testsQuery.isLoading} onTested={() => onChanged()} />
      ) : null}
      {canPublish && open ? (
        <FormSection title="Review">
          <ToolReview tool={tool} version={version} tests={tests} onReviewed={onChanged} />
        </FormSection>
      ) : null}
      {(canEdit || canPublish) && !open ? (
        <VersionActions
          tool={tool}
          version={version}
          inReview={inReview}
          canCopy={canEdit}
          canStep={canPublish}
          onChanged={onChanged}
          onCreated={onCreated}
        />
      ) : null}
    </VStack>
  );
}

function OutputSchemaEditor({
  tool,
  version,
  onSaved,
}: Readonly<{ tool: ToolDetail; version: ToolVersionDetail; onSaved: (t: ToolDetail) => Promise<void> }>) {
  const [text, setText] = useState(pretty(version.output_schema));
  const [isSaving, setSaving] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);
  const parsed = text.trim() ? parseJsonObject(text) : { value: null, error: null };
  const unchanged = pretty(parsed.value) === pretty(version.output_schema);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateToolVersion(tool.id, version.version, { output_schema: parsed.value });
      showToast({ type: "success", message: "Output schema saved." });
      await onSaved(updated);
    } catch (e) {
      setError(parseAgenticError(e, "Could not save the output schema."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <FormSection title="Output schema">
      <FormControl isInvalid={!!parsed.error}>
        <FieldLabel hint="A JSON Schema. Every result of the tool, in tests and in runs, is checked against it.">
          Output schema
        </FieldLabel>
        <Textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          fontFamily="mono"
          fontSize="xs"
          rows={8}
          placeholder={'{"type": "object", "properties": {...}, "required": [...]}'}
        />
        {parsed.error ? (
          <FormErrorMessage>{parsed.error}</FormErrorMessage>
        ) : (
          <FieldHint>Required to publish. For plain-text output use {'{"type": "string"}'}.</FieldHint>
        )}
      </FormControl>
      {error ? <ApiErrorAlert error={error} title="Could not save" /> : null}
      <HStack justify="flex-end">
        <Button
          size="sm"
          variant="outline"
          isDisabled={!!parsed.error || unchanged}
          isLoading={isSaving}
          onClick={() => void save()}
        >
          Save output schema
        </Button>
      </HStack>
    </FormSection>
  );
}

/** "1 to 120,000 ms." when ``value`` is outside the platform's range; null when inside or the range isn't loaded. */
function rangeError(value: number, range: LimitRange | undefined, unit: string): string | null {
  if (!range) return null;
  if (Number.isInteger(value) && value >= range.min && value <= range.max) return null;
  return `${range.min.toLocaleString("en-US")} to ${range.max.toLocaleString("en-US")} ${unit}.`;
}

function LimitsEditor({
  tool,
  version,
  onSaved,
}: Readonly<{ tool: ToolDetail; version: ToolVersionDetail; onSaved: (t: ToolDetail) => Promise<void> }>) {
  const [timeoutMs, setTimeoutMs] = useState(String(version.timeout_ms));
  const [maxBytes, setMaxBytes] = useState(String(version.max_output_bytes));
  const [isSaving, setSaving] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);
  const limits = useRegistryLimits().data?.tool;
  const timeout = Number(timeoutMs);
  const bytes = Number(maxBytes);
  const timeoutError = rangeError(timeout, limits?.timeout_ms, "ms");
  const bytesError = rangeError(bytes, limits?.max_output_bytes, "bytes");
  const unchanged = timeout === version.timeout_ms && bytes === version.max_output_bytes;

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateToolVersion(tool.id, version.version, { timeout_ms: timeout, max_output_bytes: bytes });
      showToast({ type: "success", message: "Limits saved." });
      await onSaved(updated);
    } catch (e) {
      setError(parseAgenticError(e, "Could not save the limits."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <FormSection title="Limits">
      <SimpleGrid columns={{ base: 1, md: 2 }} spacing={3}>
        <FormControl isInvalid={!!timeoutError}>
          <FieldLabel>Timeout (ms)</FieldLabel>
          <NumberInput value={timeoutMs} onChange={setTimeoutMs} min={limits?.timeout_ms.min} max={limits?.timeout_ms.max}>
            <NumberInputField />
          </NumberInput>
          {timeoutError ? <FormErrorMessage>{timeoutError}</FormErrorMessage> : null}
        </FormControl>
        <FormControl isInvalid={!!bytesError}>
          <FieldLabel>Max output (bytes)</FieldLabel>
          <NumberInput
            value={maxBytes}
            onChange={setMaxBytes}
            min={limits?.max_output_bytes.min}
            max={limits?.max_output_bytes.max}
          >
            <NumberInputField />
          </NumberInput>
          {bytesError ? <FormErrorMessage>{bytesError}</FormErrorMessage> : null}
        </FormControl>
      </SimpleGrid>
      {error ? <ApiErrorAlert error={error} title="Could not save" /> : null}
      <HStack justify="flex-end">
        <Button
          size="sm"
          variant="outline"
          isDisabled={!limits || !!timeoutError || !!bytesError || unchanged}
          isLoading={isSaving}
          onClick={() => void save()}
        >
          Save limits
        </Button>
      </HStack>
    </FormSection>
  );
}

function ToolTester({
  tool,
  version,
  tests,
  isLoading,
  onTested,
}: Readonly<{
  tool: ToolDetail;
  version: ToolVersionDetail;
  tests: ToolTestItem[];
  isLoading: boolean;
  onTested: () => Promise<void>;
}>) {
  const queryClient = useQueryClient();
  const [text, setText] = useState(() => pretty(tests[0]?.arguments ?? exampleFromSchema(version.input_schema) ?? {}));
  const [isTesting, setTesting] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);
  // Outputs aren't stored: the last run's is kept here while the drawer is open.
  const [lastRun, setLastRun] = useState<{ id: string; result: TestCallResult } | null>(null);
  const parsed = parseJsonObject(text);

  const run = async () => {
    if (!parsed.value) return;
    setTesting(true);
    setError(null);
    try {
      const test = await testToolVersion(tool.id, version.version, parsed.value);
      if (test.result) setLastRun({ id: test.id, result: test.result });
      queryClient.setQueryData<ToolTestItem[]>(
        agentRegistryKeys.toolVersionTests(tool.id, version.version),
        (old) => [test, ...(old ?? [])],
      );
      showToast({ type: test.passed ? "success" : "warning", message: test.passed ? "Test passed." : "Test failed." });
      await onTested();
    } catch (e) {
      setError(parseAgenticError(e, "Could not test the tool."));
    } finally {
      setTesting(false);
    }
  };

  return (
    <FormSection title="Test">
      <FormControl isInvalid={!!parsed.error}>
        <FieldLabel hint="Sent to the tool as its arguments, checked against the input schema first.">Arguments</FieldLabel>
        <Textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          fontFamily="mono"
          fontSize="xs"
          rows={6}
          aria-label={`Test arguments for ${tool.name}`}
        />
        {parsed.error ? (
          <FormErrorMessage>{parsed.error}</FormErrorMessage>
        ) : (
          <FieldHint>
            The call uses your institution&apos;s API key and counts like any other call. A write tool really writes.
          </FieldHint>
        )}
      </FormControl>
      {error ? <ApiErrorAlert error={error} title="Test not run" /> : null}
      <HStack justify="flex-end">
        <Button size="sm" colorScheme="blue" isDisabled={!parsed.value} isLoading={isTesting} loadingText="Testing..." onClick={() => void run()}>
          Run test
        </Button>
      </HStack>
      {isLoading ? <LoadingSpinner size="sm" label="Loading tests..." /> : null}
      {tests.length > 0 ? (
        <Accordion allowMultiple defaultIndex={[0]}>
          {tests.map((test) => (
            <AccordionItem key={test.id}>
              <AccordionButton px={2}>
                <HStack flex="1" spacing={3} textAlign="left">
                  <TestOutcomeBadge passed={test.passed} />
                  <Text fontSize="sm">{fmtDate(test.tested_at)}</Text>
                  {test.tested_by ? (
                    <Text fontSize="xs" color="ink.500">
                      {test.tested_by}
                    </Text>
                  ) : null}
                  {test.current ? null : (
                    <Text fontSize="xs" color="orange.600">
                      earlier definition
                    </Text>
                  )}
                </HStack>
                <AccordionIcon />
              </AccordionButton>
              <AccordionPanel px={2}>
                <VStack align="stretch" spacing={3}>
                  <Box>
                    <Text fontSize="xs" color="ink.500" mb={1}>
                      Arguments
                    </Text>
                    <JsonBlock value={test.arguments} label="Test arguments" maxH="160px" />
                  </Box>
                  <TestOutput test={test} result={test.result ?? (lastRun?.id === test.id ? lastRun.result : null)} />
                </VStack>
              </AccordionPanel>
            </AccordionItem>
          ))}
        </Accordion>
      ) : null}
    </FormSection>
  );
}

function ToolReview({
  tool,
  version,
  tests,
  onReviewed,
}: Readonly<{
  tool: ToolDetail;
  version: ToolVersionDetail;
  tests: ToolTestItem[];
  onReviewed: (t: ToolDetail) => Promise<void>;
}>) {
  const [isSaving, setSaving] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);

  const review = async (body: ReviewBody) => {
    setSaving(true);
    setError(null);
    try {
      const updated = await reviewToolVersion(tool.id, version.version, body);
      const after = updated.versions.find((v) => v.version === version.version);
      showToast({
        type: "success",
        message:
          after?.status === "published"
            ? `${tool.name} version ${version.version} is published.`
            : `${tool.name} version ${version.version} failed review.`,
      });
      await onReviewed(updated);
    } catch (e) {
      setError(parseAgenticError(e, "Could not save the review."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <VStack align="stretch" spacing={3}>
      {error ? <ApiErrorAlert error={error} title="Review not saved" /> : null}
      <ReviewPanel approveBlockedReason={toolApproveBlockedReason(version, tests)} isSaving={isSaving} onReview={review} />
    </VStack>
  );
}

/** A published or deprecated version: copy it into a new draft, or take the next status step. */
function VersionActions({
  tool,
  version,
  inReview,
  canCopy,
  canStep,
  onChanged,
  onCreated,
}: Readonly<{
  tool: ToolDetail;
  version: ToolVersionDetail;
  inReview: ToolVersionDetail | undefined;
  /** tools.write: copy into a new draft. */
  canCopy: boolean;
  /** tools.publish: deprecate or retire. */
  canStep: boolean;
  onChanged: (t: ToolDetail) => Promise<void>;
  onCreated: (t: ToolDetail) => Promise<void>;
}>) {
  const [confirming, setConfirming] = useState(false);
  const [isSaving, setSaving] = useState(false);
  const nextStatus = version.status === "published" ? "deprecated" : version.status === "deprecated" ? "retired" : null;
  const next = canStep ? nextStatus : null;

  const copy = async () => {
    setSaving(true);
    try {
      const updated = await createToolVersion(tool.id, version.version);
      showToast({ type: "success", message: `Version ${updated.versions[0].version} is a draft: edit it, test it and review it.` });
      await onCreated(updated);
    } catch (e) {
      showToast({ type: "error", message: parseAgenticError(e, "Could not create the version.").message });
    } finally {
      setSaving(false);
    }
  };

  const step = async () => {
    if (!next) return;
    setSaving(true);
    try {
      const updated = await setToolVersionStatus(tool.id, version.version, next);
      showToast({ type: "success", message: `${tool.name} version ${version.version} is ${next}.` });
      setConfirming(false);
      await onChanged(updated);
    } catch (e) {
      showToast({ type: "error", message: parseAgenticError(e, "Could not change the version.").message });
    } finally {
      setSaving(false);
    }
  };

  return (
    <VStack align="stretch" spacing={2}>
      <HStack justify="flex-end" spacing={2}>
        {canCopy ? (
          <Button size="sm" variant="outline" isDisabled={!!inReview} isLoading={isSaving && !confirming} onClick={() => void copy()}>
            {`New version from v${version.version}`}
          </Button>
        ) : null}
        {next ? (
          <Button size="sm" variant="outline" colorScheme={next === "retired" ? "red" : "orange"} onClick={() => setConfirming(true)}>
            {next === "deprecated" ? "Deprecate" : "Retire"}
          </Button>
        ) : null}
      </HStack>
      {canCopy && inReview ? (
        <Text fontSize="xs" color="ink.500" textAlign="right">
          {`Version ${inReview.version} is in review; finish it before starting another.`}
        </Text>
      ) : null}
      <ConfirmDialog
        isOpen={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={() => void step()}
        title={next === "deprecated" ? `Deprecate version ${version.version}?` : `Retire version ${version.version}?`}
        body={
          next === "deprecated"
            ? "Agents already pinned to it keep running; new agents can't pick it."
            : "Nothing can call it any more. It is refused while a published agent version is pinned to it."
        }
        confirmLabel={next === "deprecated" ? "Deprecate" : "Retire"}
        confirmColorScheme={next === "retired" ? "red" : "orange"}
        isConfirmLoading={isSaving}
        isCentered
      />
    </VStack>
  );
}
