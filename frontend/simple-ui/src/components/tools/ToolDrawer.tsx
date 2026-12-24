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
  SimpleGrid,
  Text,
  Textarea,
  VStack,
} from "@chakra-ui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useEffect, useRef, useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import FormSection from "../common/FormSection";
import LoadingSpinner from "../common/LoadingSpinner";
import ReadOnlyField from "../common/ReadOnlyField";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import LoadErrorAlert from "../agentic/LoadErrorAlert";
import ReviewPanel from "../agentic/ReviewPanel";
import TestResultView, { TestOutcomeBadge } from "../agentic/TestResultView";
import { isInReview, JsonBlock, ShortHash, SideEffectBadge, ToolStatusBadge } from "../agentic/agenticDisplay";
import {
  agentRegistryKeys,
  getTool,
  listToolTests,
  reviewTool,
  stepTool,
  testTool,
  updateTool,
  type LimitRange,
  type ReviewBody,
  type TestCallResult,
  type ToolDetail,
  type ToolTestItem,
} from "../../services/agentRegistryService";
import { useRegistryLimits } from "../../hooks/useAgentRegistry";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { formatFileSize } from "../../utils/helpers";
import { exampleFromSchema, jsonByteSize, parseJsonObject } from "../../utils/jsonSchemaExample";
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

/** Why the reviewer can't approve yet; null when the newest test of the current definition passed. */
function toolApproveBlockedReason(tool: ToolDetail, tests: ToolTestItem[]): string | null {
  if (!tool.output_schema) return "Set an output schema first: every result of the tool is checked against it.";
  const latest = tests[0];
  if (!latest || !latest.current) return "Test the tool as it is now before approving it.";
  if (!latest.passed) return "The newest test failed. Reject the tool with a comment, or fix it and test again.";
  return null;
}

function pretty(value: unknown): string {
  return value === null || value === undefined ? "" : JSON.stringify(value, null, 2);
}

type ToolDrawerProps = {
  toolId: string | null;
  /**
   * tools.write on a tool the caller may change (its institution owns it, or it is
   * platform-wide and the caller is the adopter admin): edit and test it.
   */
  canEdit: boolean;
  /** tools.publish on such a tool: review it, disable or enable it. */
  canPublish: boolean;
  onClose: () => void;
  onChanged: () => Promise<void>;
};

/** One tool: its definition, output schema and limits, review tests, and the review. */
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
      description={tool ? tool.upstream_name : undefined}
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
  const testsQuery = useQuery({
    queryKey: agentRegistryKeys.toolTests(tool.id),
    queryFn: () => listToolTests(tool.id),
    enabled: canEdit || canPublish,
  });
  const tests = testsQuery.data ?? [];

  const refresh = async (updated?: ToolDetail) => {
    if (updated) queryClient.setQueryData(agentRegistryKeys.tool(tool.id), updated);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.tool(tool.id) }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
      onChanged(),
    ]);
  };

  return (
    <VStack align="stretch" spacing={5}>
      <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
        <ReadOnlyField label="Status">
          <ToolStatusBadge status={tool.status} />
        </ReadOnlyField>
        <ReadOnlyField label="Side effect">
          <SideEffectBadge sideEffect={tool.side_effect} />
        </ReadOnlyField>
        <ReadOnlyField label="Definition">
          <ShortHash value={tool.definition_hash} />
        </ReadOnlyField>
        {tool.published_at ? (
          <ReadOnlyField label="Published" fullWidth>
            {`${fmtDate(tool.published_at)}${tool.published_by ? ` by ${tool.published_by}` : ""}`}
          </ReadOnlyField>
        ) : null}
      </SimpleGrid>
      {tool.removed_at ? (
        <Alert status="warning" borderRadius="md">
          <AlertIcon />
          {`Its server no longer lists this tool (since ${fmtDate(tool.removed_at)}): it isn't called until a refresh finds it again.`}
        </Alert>
      ) : null}
      {tool.review_comment ? (
        <Alert status={tool.status === "review_failed" ? "error" : "info"} borderRadius="md" alignItems="flex-start">
          <AlertIcon mt={0.5} />
          <Box>
            <AlertTitle fontSize="sm">
              {tool.status === "review_failed" ? "Review failed" : "Review comment"}
              {tool.reviewed_by ? ` · ${tool.reviewed_by}` : ""}
            </AlertTitle>
            <AlertDescription fontSize="sm" whiteSpace="pre-wrap">
              {tool.review_comment}
            </AlertDescription>
          </Box>
        </Alert>
      ) : null}
      <FormSection title="Definition">
        <Text fontSize="sm" whiteSpace="pre-wrap" wordBreak="break-word">
          {tool.description || "No description."}
        </Text>
        <Box>
          <Text fontSize="sm" color="ink.500" mb={1}>
            Input schema
          </Text>
          <JsonBlock value={tool.input_schema} label={`Input schema of ${tool.name}`} />
        </Box>
        {canEdit ? null : (
          <Box>
            <Text fontSize="sm" color="ink.500" mb={1}>
              Output schema
            </Text>
            {tool.output_schema ? (
              <JsonBlock value={tool.output_schema} label={`Output schema of ${tool.name}`} />
            ) : (
              <Text fontSize="sm">None yet.</Text>
            )}
          </Box>
        )}
      </FormSection>
      {canEdit ? <OutputSchemaEditor tool={tool} onSaved={refresh} /> : null}
      {canEdit ? <LimitsEditor tool={tool} onSaved={refresh} /> : null}
      {canEdit ? (
        <ToolTester tool={tool} tests={tests} isLoading={testsQuery.isLoading} onTested={() => refresh()} />
      ) : null}
      {canPublish && isInReview(tool.status) ? (
        <FormSection title="Review">
          <ToolReview tool={tool} tests={tests} onReviewed={refresh} />
        </FormSection>
      ) : null}
      {canPublish && (tool.status === "published" || tool.status === "disabled") ? (
        <ToolEnableToggle tool={tool} onChanged={refresh} />
      ) : null}
    </VStack>
  );
}

function OutputSchemaEditor({ tool, onSaved }: Readonly<{ tool: ToolDetail; onSaved: (t: ToolDetail) => Promise<void> }>) {
  const [text, setText] = useState(pretty(tool.output_schema));
  const [isSaving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);
  const parsed = text.trim() ? parseJsonObject(text) : { value: null, error: null };
  const unchanged = pretty(parsed.value) === pretty(tool.output_schema);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateTool(tool.id, { output_schema: parsed.value });
      showToast({
        type: "success",
        message: updated.status === "draft" && tool.status !== "draft"
          ? "Output schema saved. The tool is a draft again: test it and review it."
          : "Output schema saved.",
      });
      setConfirming(false);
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
          isLoading={isSaving && !confirming}
          onClick={() => (tool.status === "published" ? setConfirming(true) : void save())}
        >
          Save output schema
        </Button>
      </HStack>
      <ConfirmDialog
        isOpen={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={() => void save()}
        title="Change the output schema of a published tool?"
        body="A new output schema is a new definition: the tool becomes a draft, and agents can't call it until it is tested and approved again."
        confirmLabel="Save and return to draft"
        confirmColorScheme="orange"
        isConfirmLoading={isSaving}
        isCentered
      />
    </FormSection>
  );
}

/** "1 to 120,000 ms." when ``value`` is outside the platform's range; null when inside or the range isn't loaded. */
function rangeError(value: number, range: LimitRange | undefined, unit: string): string | null {
  if (!range) return null;
  if (Number.isInteger(value) && value >= range.min && value <= range.max) return null;
  return `${range.min.toLocaleString("en-US")} to ${range.max.toLocaleString("en-US")} ${unit}.`;
}

function LimitsEditor({ tool, onSaved }: Readonly<{ tool: ToolDetail; onSaved: (t: ToolDetail) => Promise<void> }>) {
  const [timeoutMs, setTimeoutMs] = useState(String(tool.timeout_ms));
  const [maxBytes, setMaxBytes] = useState(String(tool.max_output_bytes));
  const [isSaving, setSaving] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);
  const limitsQuery = useRegistryLimits("tools");
  const limits = limitsQuery.data?.tool;
  const timeout = Number(timeoutMs);
  const bytes = Number(maxBytes);
  const timeoutError = rangeError(timeout, limits?.timeout_ms, "ms");
  const bytesError = rangeError(bytes, limits?.max_output_bytes, "bytes");
  const unchanged = timeout === tool.timeout_ms && bytes === tool.max_output_bytes;

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateTool(tool.id, { timeout_ms: timeout, max_output_bytes: bytes });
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
      <Text fontSize="xs" color="ink.500">
        Limits don&apos;t change the definition: a published tool stays published.
      </Text>
      {limitsQuery.isError ? (
        <LoadErrorAlert
          error={parseAgenticError(limitsQuery.error, "Could not load the platform limits.")}
          onRetry={() => void limitsQuery.refetch()}
        />
      ) : null}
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
  tests,
  isLoading,
  onTested,
}: Readonly<{ tool: ToolDetail; tests: ToolTestItem[]; isLoading: boolean; onTested: () => Promise<void> }>) {
  const queryClient = useQueryClient();
  const [text, setText] = useState(() => pretty(tests[0]?.arguments ?? exampleFromSchema(tool.input_schema) ?? {}));
  // Tests usually load after the drawer opens: prefill from the newest one until the user edits.
  const edited = useRef(false);
  const newestTest = tests[0];
  useEffect(() => {
    if (newestTest && !edited.current) setText(pretty(newestTest.arguments));
  }, [newestTest]);
  const maxBytes = useRegistryLimits("tools").data?.tool.test_arguments_max_bytes;
  const [isTesting, setTesting] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);
  // Outputs aren't stored: the last run's is kept here while the drawer is open.
  const [lastRun, setLastRun] = useState<{ id: string; result: TestCallResult } | null>(null);
  const json = parseJsonObject(text);
  const parsed =
    json.value && maxBytes !== undefined && jsonByteSize(json.value) > maxBytes
      ? { value: null, error: `The arguments are larger than ${formatFileSize(maxBytes)}.` }
      : json;

  const run = async () => {
    if (!parsed.value) return;
    setTesting(true);
    setError(null);
    try {
      const test = await testTool(tool.id, parsed.value);
      if (test.result) setLastRun({ id: test.id, result: test.result });
      queryClient.setQueryData<ToolTestItem[]>(agentRegistryKeys.toolTests(tool.id), (old) => [test, ...(old ?? [])]);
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
          onChange={(e) => {
            edited.current = true;
            setText(e.target.value);
          }}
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
  tests,
  onReviewed,
}: Readonly<{ tool: ToolDetail; tests: ToolTestItem[]; onReviewed: (t: ToolDetail) => Promise<void> }>) {
  const [isSaving, setSaving] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);

  const review = async (body: ReviewBody) => {
    setSaving(true);
    setError(null);
    try {
      const updated = await reviewTool(tool.id, body);
      showToast({
        type: "success",
        message: updated.status === "published" ? `${tool.name} is published.` : `${tool.name} failed review.`,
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
      <ReviewPanel
        approveBlockedReason={toolApproveBlockedReason(tool, tests)}
        isSaving={isSaving}
        onReview={review}
        scope="tools"
      />
    </VStack>
  );
}

function ToolEnableToggle({ tool, onChanged }: Readonly<{ tool: ToolDetail; onChanged: (t: ToolDetail) => Promise<void> }>) {
  const [confirming, setConfirming] = useState(false);
  const [isSaving, setSaving] = useState(false);
  const disabling = tool.status === "published";

  const apply = async () => {
    setSaving(true);
    try {
      const updated = await stepTool(tool.id, disabling ? "disable" : "enable");
      showToast({
        type: "success",
        message: disabling ? `${tool.name} is disabled.` : `${tool.name} is a draft again: test it and review it.`,
      });
      setConfirming(false);
      await onChanged(updated);
    } catch (e) {
      showToast({ type: "error", message: parseAgenticError(e, "Could not change the tool.").message });
    } finally {
      setSaving(false);
    }
  };

  return (
    <HStack justify="flex-end">
      <Button size="sm" variant="outline" colorScheme={disabling ? "red" : "blue"} onClick={() => setConfirming(true)}>
        {disabling ? "Disable tool" : "Enable tool"}
      </Button>
      <ConfirmDialog
        isOpen={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={() => void apply()}
        title={disabling ? `Disable ${tool.name}?` : `Enable ${tool.name}?`}
        body={
          disabling
            ? "Agents can no longer call it: runs of agents that use it are refused until it is published again."
            : "It becomes a draft. Test it and approve it to publish it again."
        }
        confirmLabel={disabling ? "Disable" : "Enable"}
        confirmColorScheme={disabling ? "red" : "blue"}
        isConfirmLoading={isSaving}
        isCentered
      />
    </HStack>
  );
}
