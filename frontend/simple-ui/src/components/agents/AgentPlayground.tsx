import {
  Alert,
  AlertDescription,
  AlertIcon,
  Badge,
  Box,
  Button,
  Code,
  FormControl,
  HStack,
  Select,
  SimpleGrid,
  Spinner,
  Text,
  Textarea,
  VStack,
} from "@chakra-ui/react";
import React, { useEffect, useRef, useState } from "react";
import FieldLabel from "../common/FieldLabel";
import Markdown from "../common/Markdown";
import ReadOnlyField from "../common/ReadOnlyField";
import { JsonBlock, formatCount } from "../agentic/agenticDisplay";
import { isTurnActive, useAgentRun, type TimelineItem, type Turn } from "../../hooks/useAgentRun";
import type { AgentDetail } from "../../services/agentRegistryService";

const TURN_STATUS_BADGE: Record<Turn["status"], { label: string; colorScheme: string }> = {
  starting: { label: "Starting", colorScheme: "gray" },
  queued: { label: "Queued", colorScheme: "gray" },
  running: { label: "Running", colorScheme: "blue" },
  completed: { label: "Completed", colorScheme: "green" },
  failed: { label: "Failed", colorScheme: "red" },
  cancelled: { label: "Cancelled", colorScheme: "orange" },
  expired: { label: "Expired", colorScheme: "red" },
  error: { label: "Error", colorScheme: "red" },
};

const TOOL_STATUS_COLOR: Record<string, string> = {
  started: "blue",
  ok: "green",
  error: "red",
  blocked: "orange",
  unknown: "orange",
};

function toolCallsNote(count: number): string {
  if (count <= 0) return "";
  return ` · requested ${count} tool call${count > 1 ? "s" : ""}`;
}

function TimelineRow({ item }: Readonly<{ item: TimelineItem }>) {
  if (item.kind === "started") {
    return (
      <Text fontSize="sm" color="ink.600">
        Run started on version {item.version}
      </Text>
    );
  }
  if (item.kind === "llm") {
    return (
      <HStack spacing={2} flexWrap="wrap" fontSize="sm">
        <Badge colorScheme="purple" fontSize="xs">
          LLM step {item.step}
        </Badge>
        <Text color="ink.600">
          {`${formatCount(item.inputTokens)} in · ${formatCount(item.outputTokens)} out · ${formatCount(item.latencyMs)} ms`}
          {toolCallsNote(item.toolCalls)}
        </Text>
      </HStack>
    );
  }
  if (item.kind === "tool") {
    const running = item.status === "started";
    return (
      <HStack spacing={2} flexWrap="wrap" fontSize="sm">
        <Badge colorScheme="teal" fontSize="xs">
          Tool
        </Badge>
        <Code fontSize="xs">{item.name}</Code>
        {running ? <Spinner size="xs" label={`Running ${item.name}`} /> : null}
        <Badge colorScheme={TOOL_STATUS_COLOR[item.status] ?? "gray"} fontSize="xs" variant="subtle">
          {item.status}
        </Badge>
        {item.errorCode ? <Code fontSize="xs">{item.errorCode}</Code> : null}
        {item.latencyMs !== null && !running ? (
          <Text color="ink.600">{`${formatCount(item.latencyMs)} ms`}</Text>
        ) : null}
      </HStack>
    );
  }
  return (
    <Box fontSize="sm" color="ink.700" borderLeftWidth="2px" borderColor="ink.200" pl={3}>
      <Text fontSize="xs" color="ink.500" mb={0.5}>
        Assistant message
      </Text>
      <Markdown>{item.content}</Markdown>
    </Box>
  );
}

function FinalOutput({ output }: Readonly<{ output: unknown }>) {
  if (output === undefined || output === null || output === "") return null;
  return (
    <Box bg="blue.50" borderRadius="md" p={3}>
      <Text fontSize="xs" color="ink.500" mb={1}>
        Answer
      </Text>
      {typeof output === "string" ? (
        <Box fontSize="sm">
          <Markdown>{output}</Markdown>
        </Box>
      ) : (
        <JsonBlock value={output} label="Structured answer" />
      )}
    </Box>
  );
}

function TurnCard({ turn, onCancel }: Readonly<{ turn: Turn; onCancel: () => void }>) {
  const badge = TURN_STATUS_BADGE[turn.status];
  const active = isTurnActive(turn);
  return (
    <VStack align="stretch" spacing={3}>
      <Box alignSelf="flex-end" maxW="85%" bg="ink.100" borderRadius="lg" px={4} py={2}>
        <Text fontSize="sm" whiteSpace="pre-wrap" wordBreak="break-word">
          {turn.userText}
        </Text>
      </Box>
      <Box borderWidth="1px" borderColor="ink.200" borderRadius="lg" p={4}>
        <HStack justify="space-between" mb={3} flexWrap="wrap" gap={2}>
          <HStack spacing={2}>
            <Badge colorScheme={badge.colorScheme} fontSize="xs" px={2} py={0.5} borderRadius="md">
              {badge.label}
            </Badge>
            {active ? <Spinner size="sm" label="Run in progress" /> : null}
            {turn.reconnecting ? (
              <Text fontSize="xs" color="orange.600">
                Reconnecting…
              </Text>
            ) : null}
          </HStack>
          {active && turn.runId ? (
            <Button size="xs" variant="outline" colorScheme="red" onClick={onCancel} isLoading={turn.cancelRequested} loadingText="Cancelling">
              Cancel
            </Button>
          ) : null}
        </HStack>
        <VStack align="stretch" spacing={2} as="ol" listStyleType="none" aria-label="Run timeline">
          {turn.timeline.map((item, index) => (
            <Box as="li" key={`${item.kind}-${item.seq ?? index}-${index}`}>
              <TimelineRow item={item} />
            </Box>
          ))}
        </VStack>
        {turn.status === "completed" ? (
          <Box mt={3}>
            <FinalOutput output={turn.output} />
          </Box>
        ) : null}
        {turn.error && turn.status !== "completed" ? (
          <Alert status="error" borderRadius="md" mt={3} role="alert">
            <AlertIcon />
            <AlertDescription fontSize="sm">
              {turn.error.code ? (
                <Code fontSize="xs" mr={2}>
                  {turn.error.code}
                </Code>
              ) : null}
              {turn.error.message}
            </AlertDescription>
          </Alert>
        ) : null}
        {turn.totals && !active ? (
          <SimpleGrid columns={{ base: 2, md: 4 }} spacing={3} mt={3} pt={3} borderTopWidth="1px" borderColor="ink.100">
            <ReadOnlyField label="Steps">{formatCount(turn.totals.steps)}</ReadOnlyField>
            <ReadOnlyField label="Tool calls">{formatCount(turn.totals.tool_calls)}</ReadOnlyField>
            <ReadOnlyField label="Input tokens">{formatCount(turn.totals.input_tokens)}</ReadOnlyField>
            <ReadOnlyField label="Output tokens">{formatCount(turn.totals.output_tokens)}</ReadOnlyField>
          </SimpleGrid>
        ) : null}
      </Box>
    </VStack>
  );
}

type AgentPlaygroundProps = { agent: AgentDetail };

export default function AgentPlayground({ agent }: Readonly<AgentPlaygroundProps>) {
  const published = agent.versions.filter((v) => v.status === "published").sort((a, b) => b.version - a.version);
  const [version, setVersion] = useState<number | null>(published[0]?.version ?? null);
  const [input, setInput] = useState("");
  const { turns, threadId, send, cancel, reset } = useAgentRun(agent.id);
  const endRef = useRef<HTMLDivElement>(null);
  const lastTurn = turns[turns.length - 1];
  const busy = isTurnActive(lastTurn);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "nearest" });
  }, [turns]);

  if (agent.status !== "active") {
    return (
      <Alert status="info" borderRadius="md">
        <AlertIcon />
        <AlertDescription fontSize="sm">
          This agent is {agent.status}. Only active agents can run.
        </AlertDescription>
      </Alert>
    );
  }
  if (published.length === 0) {
    return (
      <Alert status="info" borderRadius="md">
        <AlertIcon />
        <AlertDescription fontSize="sm">Publish a version to try this agent.</AlertDescription>
      </Alert>
    );
  }

  const submit = () => {
    const text = input.trim();
    if (!text || busy) return;
    setInput("");
    void send(text, version);
  };

  return (
    <VStack align="stretch" spacing={4}>
      <HStack justify="space-between" align="flex-end" flexWrap="wrap" gap={3}>
        <FormControl maxW="260px">
          <FieldLabel hint="Version the next message runs on.">Version</FieldLabel>
          <Select
            size="sm"
            value={version ?? ""}
            onChange={(e) => setVersion(Number(e.target.value))}
            isDisabled={busy}
          >
            {published.map((v, i) => (
              <option key={v.id} value={v.version}>
                {`v${v.version}${i === 0 ? " (latest)" : ""}`}
              </option>
            ))}
          </Select>
        </FormControl>
        <HStack spacing={3}>
          {threadId ? (
            <Text fontSize="xs" color="ink.500">
              Conversation <Code fontSize="xs">{threadId.slice(0, 8)}</Code>
            </Text>
          ) : null}
          <Button size="sm" variant="outline" onClick={reset} isDisabled={busy || turns.length === 0}>
            New conversation
          </Button>
        </HStack>
      </HStack>

      <Box
        borderWidth="1px"
        borderColor="ink.200"
        borderRadius="lg"
        p={4}
        minH="240px"
        maxH="60vh"
        overflowY="auto"
        aria-live="polite"
      >
        {turns.length === 0 ? (
          <Text fontSize="sm" color="ink.500">
            Send a message to start a run. Each message is one run; the conversation continues until you start a new one.
          </Text>
        ) : (
          <VStack align="stretch" spacing={6}>
            {turns.map((turn) => (
              <TurnCard key={turn.id} turn={turn} onCancel={() => void cancel(turn)} />
            ))}
          </VStack>
        )}
        <div ref={endRef} />
      </Box>

      <FormControl>
        <FieldLabel>Message</FieldLabel>
        <Textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          rows={3}
          maxLength={200_000}
          placeholder="Ask the agent something. Enter to send, Shift+Enter for a new line."
        />
      </FormControl>
      <HStack justify="space-between">
        {busy ? (
          <Text fontSize="xs" color="ink.500">
            Wait for the run to finish, or cancel it.
          </Text>
        ) : (
          <span />
        )}
        <Button onClick={submit} isDisabled={!input.trim() || busy}>
          Send
        </Button>
      </HStack>
    </VStack>
  );
}
