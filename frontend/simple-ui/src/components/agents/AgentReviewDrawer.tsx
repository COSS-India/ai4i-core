import {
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
  Text,
  Textarea,
  VStack,
} from "@chakra-ui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import FormSection from "../common/FormSection";
import LoadingSpinner from "../common/LoadingSpinner";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import LoadErrorAlert from "../agentic/LoadErrorAlert";
import ReviewPanel from "../agentic/ReviewPanel";
import TestResultView, { TestOutcomeBadge } from "../agentic/TestResultView";
import { isInReview, StatusBadge, ToolStatusBadge } from "../agentic/agenticDisplay";
import {
  agentRegistryKeys,
  getAgentVersion,
  listAgentVersionTests,
  reviewAgentVersion,
  testAgentVersion,
  type AgentVersionItem,
  type AgentVersionTestItem,
  type ReviewBody,
} from "../../services/agentRegistryService";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { parseJsonObject } from "../../utils/jsonSchemaExample";
import { showToast } from "../../utils/toast";
import { fmtDate } from "../../utils/valueFormatters";

/** Why the reviewer can't approve yet; null when the newest test of the version as it is now passed. */
function agentApproveBlockedReason(tests: AgentVersionTestItem[]): string | null {
  const latest = tests[0];
  if (!latest || !latest.current) return "Test the version as it is now (its tools included) before approving it.";
  if (!latest.passed) return "The newest test failed. Reject the version with a comment, or fix it and test again.";
  return null;
}

function TestRun({ test }: Readonly<{ test: AgentVersionTestItem }>) {
  return (
    <VStack align="stretch" spacing={3}>
      <HStack spacing={3}>
        <TestOutcomeBadge passed={test.passed} />
        <Text fontSize="sm">{fmtDate(test.tested_at)}</Text>
        {test.tested_by ? (
          <Text fontSize="xs" color="ink.500">
            {test.tested_by}
          </Text>
        ) : null}
        {test.current ? null : (
          <Text fontSize="xs" color="orange.600">
            the version or a tool changed since
          </Text>
        )}
      </HStack>
      {test.results.length === 0 ? (
        <Text fontSize="sm" color="ink.500">
          No tools to call.
        </Text>
      ) : null}
      {test.results.map((r) => (
        <Box key={r.exposed_name} borderWidth="1px" borderColor="ink.200" borderRadius="md" p={3}>
          <HStack spacing={2} mb={2}>
            <Text fontSize="sm" fontWeight="600" fontFamily="mono">
              {r.exposed_name}
            </Text>
            {r.result ? null : <TestOutcomeBadge passed={r.passed} />}
            {r.error_code && !r.result ? (
              <Text fontSize="xs" fontFamily="mono" color="red.600">
                {r.error_code}
              </Text>
            ) : null}
          </HStack>
          {r.message ? <Text fontSize="sm">{r.message}</Text> : null}
          {r.result ? <TestResultView result={r.result} label={`Output of ${r.exposed_name}`} /> : null}
        </Box>
      ))}
    </VStack>
  );
}

type AgentReviewDrawerProps = {
  agentId: string;
  version: number | null;
  /** The caller may test the version (agents.write on an agent its institution owns). */
  canEdit: boolean;
  /** The caller may approve or reject it (agents.publish on an agent its institution owns). */
  canReview: boolean;
  onClose: () => void;
  onChanged: (version: AgentVersionItem) => Promise<void>;
};

/** Test an agent version (every bound tool called once) and review it. */
export default function AgentReviewDrawer({
  agentId,
  version,
  canEdit,
  canReview,
  onClose,
  onChanged,
}: Readonly<AgentReviewDrawerProps>) {
  const queryClient = useQueryClient();
  const open = version !== null;
  const versionQuery = useQuery({
    queryKey: agentRegistryKeys.agentVersion(agentId, version ?? 0),
    queryFn: () => getAgentVersion(agentId, version ?? 0),
    enabled: open,
  });
  const testsQuery = useQuery({
    queryKey: agentRegistryKeys.agentVersionTests(agentId, version ?? 0),
    queryFn: () => listAgentVersionTests(agentId, version ?? 0),
    enabled: open && (canEdit || canReview),
  });
  const [argsText, setArgsText] = useState("");
  const [isTesting, setTesting] = useState(false);
  const [isReviewing, setReviewing] = useState(false);
  const [error, setError] = useState<{ error: AgenticApiError; title: string } | null>(null);

  const item = versionQuery.data;
  const tests = testsQuery.data ?? [];
  const parsedArgs = parseJsonObject(argsText);
  const inReview = item ? isInReview(item.status) : false;

  const runTest = async () => {
    if (version === null || !parsedArgs.value) return;
    setTesting(true);
    setError(null);
    try {
      const test = await testAgentVersion(agentId, version, parsedArgs.value as Record<string, Record<string, unknown>>);
      queryClient.setQueryData<AgentVersionTestItem[]>(
        agentRegistryKeys.agentVersionTests(agentId, version),
        (old) => [test, ...(old ?? [])],
      );
      showToast({ type: test.passed ? "success" : "warning", message: test.passed ? "Test passed." : "Test failed." });
    } catch (e) {
      setError({ error: parseAgenticError(e, "Could not test this version."), title: "Test not run" });
    } finally {
      setTesting(false);
    }
  };

  const review = async (body: ReviewBody) => {
    if (version === null) return;
    setReviewing(true);
    setError(null);
    try {
      const updated = await reviewAgentVersion(agentId, version, body);
      queryClient.setQueryData(agentRegistryKeys.agentVersion(agentId, version), updated);
      showToast({
        type: "success",
        message: updated.status === "published" ? `Version ${version} is published.` : `Version ${version} failed review.`,
      });
      await onChanged(updated);
    } catch (e) {
      setError({
        error: parseAgenticError(e, "Could not save the review."),
        title: body.decision === "approve" ? "Not published" : "Review not saved",
      });
    } finally {
      setReviewing(false);
    }
  };

  return (
    <FormDrawer
      isOpen={open}
      onClose={onClose}
      size="wide"
      lockDismiss={isTesting || isReviewing}
      title={version === null ? "" : `Review version ${version}`}
      description="Every tool of the version is called once. Approve publishes the version; reject sends it back with your comment."
      footer={<FormActions hideSubmit cancelLabel="Close" onCancel={onClose} pt={0} />}
    >
      {versionQuery.isLoading ? (
        <Center py={10}>
          <LoadingSpinner label="Loading version..." />
        </Center>
      ) : null}
      {versionQuery.isError ? (
        <LoadErrorAlert
          error={parseAgenticError(versionQuery.error, "Could not load this version.")}
          onRetry={() => void versionQuery.refetch()}
        />
      ) : null}
      {item && testsQuery.isError ? (
        <LoadErrorAlert
          error={parseAgenticError(testsQuery.error, "Could not load this version's tests.")}
          onRetry={() => void testsQuery.refetch()}
        />
      ) : null}
      {item ? (
        <VStack align="stretch" spacing={5}>
          <HStack spacing={3}>
            <StatusBadge status={item.status} />
            {item.reviewed_at ? (
              <Text fontSize="sm" color="ink.500">
                {`Reviewed ${fmtDate(item.reviewed_at)}${item.reviewed_by ? ` by ${item.reviewed_by}` : ""}`}
              </Text>
            ) : null}
          </HStack>
          {item.review_comment ? (
            <Alert status={item.status === "review_failed" ? "error" : "info"} borderRadius="md" alignItems="flex-start">
              <AlertIcon mt={0.5} />
              <Box>
                <AlertTitle fontSize="sm">Review comment</AlertTitle>
                <AlertDescription fontSize="sm" whiteSpace="pre-wrap">
                  {item.review_comment}
                </AlertDescription>
              </Box>
            </Alert>
          ) : null}
          <FormSection title="Tools">
            {item.bindings.length === 0 ? (
              <Text fontSize="sm" color="ink.500">
                No tools bound.
              </Text>
            ) : (
              item.bindings.map((b) => (
                <HStack key={b.exposed_name} spacing={2}>
                  <Text fontSize="sm" fontFamily="mono">
                    {b.exposed_name}
                  </Text>
                  {b.tool_status ? <ToolStatusBadge status={b.tool_status} /> : null}
                </HStack>
              ))
            )}
          </FormSection>
          {error ? <ApiErrorAlert error={error.error} title={error.title} /> : null}
          {canEdit ? (
            <FormSection title="Test">
              <FormControl isInvalid={!!parsedArgs.error}>
                <FieldLabel>Arguments (optional)</FieldLabel>
                <Textarea
                  value={argsText}
                  onChange={(e) => setArgsText(e.target.value)}
                  fontFamily="mono"
                  fontSize="xs"
                  rows={4}
                  placeholder={'{"get_usage": {"month": "2026-12"}}'}
                  aria-label="Test arguments per tool"
                />
                {parsedArgs.error ? (
                  <FormErrorMessage>{parsedArgs.error}</FormErrorMessage>
                ) : (
                  <FieldHint>
                    Arguments per tool name. A tool left out is called with the arguments of its newest passing test.
                  </FieldHint>
                )}
              </FormControl>
              <HStack justify="flex-end">
                <Button
                  size="sm"
                  colorScheme="blue"
                  isDisabled={!parsedArgs.value || isReviewing}
                  isLoading={isTesting}
                  loadingText="Testing..."
                  onClick={() => void runTest()}
                >
                  Test version
                </Button>
              </HStack>
              {tests[0] ? <TestRun test={tests[0]} /> : null}
            </FormSection>
          ) : null}
          {canReview && inReview ? (
            <FormSection title="Review">
              <ReviewPanel
                approveBlockedReason={agentApproveBlockedReason(tests)}
                isSaving={isReviewing || isTesting}
                onReview={review}
                scope="agents"
              />
            </FormSection>
          ) : null}
        </VStack>
      ) : null}
    </FormDrawer>
  );
}
