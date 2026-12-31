import { Badge, Box, HStack, ListItem, Text, UnorderedList, VStack } from "@chakra-ui/react";
import React from "react";
import type { TestCallResult } from "../../services/agentRegistryService";
import { JsonBlock } from "./agenticDisplay";

/** Passed / Failed badge of a review test. */
export function TestOutcomeBadge({ passed }: Readonly<{ passed: boolean }>) {
  return (
    <Badge colorScheme={passed ? "green" : "red"} fontSize="xs" px={2} py={0.5} borderRadius="md">
      {passed ? "Passed" : "Failed"}
    </Badge>
  );
}

function parsed(content: string): unknown {
  try {
    return JSON.parse(content);
  } catch {
    return content;
  }
}

/** One test call: its outcome, why it failed, and what the tool answered. */
export default function TestResultView({
  result,
  label,
}: Readonly<{ result: TestCallResult; label: string }>) {
  const passed = result.status === "ok" && result.output_errors.length === 0;
  return (
    <VStack align="stretch" spacing={2}>
      <HStack spacing={2} flexWrap="wrap">
        <TestOutcomeBadge passed={passed} />
        {result.error_code ? (
          <Text fontSize="xs" fontFamily="mono" color="red.600">
            {result.error_code}
          </Text>
        ) : null}
        <Text fontSize="xs" color="ink.500">
          {result.latency_ms} ms{result.truncated ? " · output cut to the size limit" : ""}
        </Text>
      </HStack>
      {result.output_errors.length > 0 ? (
        <Box>
          <Text fontSize="xs" color="ink.500" mb={1}>
            Where the output breaks the output schema
          </Text>
          <UnorderedList fontSize="sm" color="red.700" spacing={0.5}>
            {result.output_errors.map((e) => (
              <ListItem key={e}>{e}</ListItem>
            ))}
          </UnorderedList>
        </Box>
      ) : null}
      <Box>
        <Text fontSize="xs" color="ink.500" mb={1}>
          {result.status === "ok" ? "Output" : "Answer"}
        </Text>
        <JsonBlock value={parsed(result.content)} label={label} maxH="240px" />
      </Box>
    </VStack>
  );
}
