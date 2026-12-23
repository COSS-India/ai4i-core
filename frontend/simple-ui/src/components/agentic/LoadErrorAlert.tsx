import { Alert, AlertDescription, AlertIcon, Button } from "@chakra-ui/react";
import React from "react";
import type { AgenticApiError } from "../../utils/agenticErrors";

type LoadErrorAlertProps = {
  error: AgenticApiError;
  onRetry: () => void;
};

/** A list that failed to load, with a Retry button. */
export default function LoadErrorAlert({ error, onRetry }: Readonly<LoadErrorAlertProps>) {
  return (
    <Alert status="error" borderRadius="md">
      <AlertIcon />
      <AlertDescription flex="1">{error.message}</AlertDescription>
      <Button size="sm" onClick={onRetry}>
        Retry
      </Button>
    </Alert>
  );
}
