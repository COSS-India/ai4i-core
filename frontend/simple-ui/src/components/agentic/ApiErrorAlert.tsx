import {
  Alert,
  AlertDescription,
  AlertIcon,
  AlertTitle,
  Box,
  Code,
  ListItem,
  Text,
  UnorderedList,
} from "@chakra-ui/react";
import React from "react";
import type { AgenticApiError } from "../../utils/agenticErrors";

type ApiErrorAlertProps = {
  error: AgenticApiError;
  title?: string;
};

/** API error with its code, and every listed failure (publish validation) with its field. */
export default function ApiErrorAlert({ error, title }: Readonly<ApiErrorAlertProps>) {
  const lines = error.details;
  return (
    <Alert status="error" borderRadius="md" alignItems="flex-start" role="alert">
      <AlertIcon mt={0.5} />
      <Box flex="1" minW={0}>
        <AlertTitle fontSize="sm" display="flex" gap={2} flexWrap="wrap" alignItems="center">
          {title ?? "Request failed"}
          {error.code ? <Code fontSize="xs">{error.code}</Code> : null}
        </AlertTitle>
        {lines.length > 1 ? (
          <UnorderedList mt={2} spacing={1} fontSize="sm">
            {lines.map((line, index) => (
              <ListItem key={`${line.code ?? "line"}-${index}`}>
                {line.code ? (
                  <Code fontSize="xs" mr={1.5}>
                    {line.code}
                  </Code>
                ) : null}
                {line.field ? (
                  <Text as="span" fontFamily="mono" fontSize="xs" color="ink.600" mr={1.5}>
                    {line.field}
                  </Text>
                ) : null}
                {line.message}
              </ListItem>
            ))}
          </UnorderedList>
        ) : (
          <AlertDescription fontSize="sm" display="block" wordBreak="break-word">
            {lines.length === 1 && lines[0].field ? (
              <Text as="span" fontFamily="mono" fontSize="xs" color="ink.600" mr={1.5}>
                {lines[0].field}
              </Text>
            ) : null}
            {lines.length === 1 ? lines[0].message : error.message}
          </AlertDescription>
        )}
      </Box>
    </Alert>
  );
}

/** A missing item, or one another institution doesn't share: a sentence, no code or id. */
export function NotFoundAlert({ message }: Readonly<{ message: string }>) {
  return (
    <Alert status="warning" borderRadius="md" role="alert">
      <AlertIcon />
      <AlertDescription fontSize="sm">{message}</AlertDescription>
    </Alert>
  );
}
