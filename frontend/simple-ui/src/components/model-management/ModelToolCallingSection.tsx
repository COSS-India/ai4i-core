import {
  Box,
  Button,
  FormControl,
  FormErrorMessage,
  HStack,
  Input,
  Switch,
  VStack,
} from "@chakra-ui/react";
import React, { useState } from "react";
import FieldLabel from "../common/FieldLabel";
import FormSection from "../common/FormSection";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import {
  updateModelToolCapability,
  type ToolCapabilityData,
} from "../../services/agentRegistryService";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showToast } from "../../utils/toast";

type ModelToolCallingSectionProps = {
  /** mm_models `model_id` (one model version). */
  modelId: string;
  /** Current flags, from the model response. */
  supportsTools: boolean;
  supportsParallelToolCalls: boolean;
  toolCallParser: string | null;
  /** Called with the saved flags so the caller can refresh the model. */
  onSaved?: (data: ToolCapabilityData) => void;
};

/**
 * ADMIN: mark a model version tool-capable after it passes the tool-calling
 * harness. Agents can publish only on a tool-capable model.
 */
export default function ModelToolCallingSection({
  modelId,
  supportsTools: initialTools,
  supportsParallelToolCalls: initialParallel,
  toolCallParser: initialParser,
  onSaved,
}: Readonly<ModelToolCallingSectionProps>) {
  const [supportsTools, setSupportsTools] = useState(initialTools);
  const [supportsParallel, setSupportsParallel] = useState(initialTools && initialParallel);
  const [parser, setParser] = useState(initialParser ?? "");
  const [isSaving, setSaving] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);

  const parserError = parser.trim().length > 32 ? "Up to 32 characters." : null;

  const handleSave = async () => {
    if (parserError) return;
    setSaving(true);
    setError(null);
    try {
      const result = await updateModelToolCapability(modelId, {
        supports_tools: supportsTools,
        supports_parallel_tool_calls: supportsTools && supportsParallel,
        tool_call_parser: parser.trim() || null,
      });
      showToast({ type: "success", message: "Tool calling settings saved." });
      onSaved?.(result);
    } catch (e) {
      setError(parseAgenticError(e, "Could not save tool calling settings."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Box mt={6}>
      <FormSection
        title="Tool calling"
        description="Turn on after the model passes the tool-calling test. Agents can be published only on a tool-capable model."
      >
        <VStack align="stretch" spacing={3}>
          {error ? <ApiErrorAlert error={error} title="Could not save" /> : null}
          <FormControl display="flex" alignItems="center" gap={3}>
            <Switch
              id={`tool-calling-${modelId}`}
              isChecked={supportsTools}
              onChange={(e) => {
                setSupportsTools(e.target.checked);
                if (!e.target.checked) setSupportsParallel(false);
              }}
            />
            <FieldLabel formLabelProps={{ htmlFor: `tool-calling-${modelId}`, mb: 0 }}>Supports tool calling</FieldLabel>
          </FormControl>
          <FormControl display="flex" alignItems="center" gap={3} isDisabled={!supportsTools}>
            <Switch
              id={`parallel-tool-calls-${modelId}`}
              isChecked={supportsParallel}
              onChange={(e) => setSupportsParallel(e.target.checked)}
            />
            <FieldLabel
              hint="Several tool calls in one model response."
              formLabelProps={{ htmlFor: `parallel-tool-calls-${modelId}`, mb: 0 }}
            >
              Supports parallel tool calls
            </FieldLabel>
          </FormControl>
          <FormControl isInvalid={!!parserError} maxW="320px">
            <FieldLabel hint="Parser the serving engine uses for tool calls, if any.">Tool call parser</FieldLabel>
            <Input
              size="sm"
              value={parser}
              onChange={(e) => setParser(e.target.value)}
              placeholder="e.g. hermes"
              maxLength={32}
              autoComplete="off"
            />
            {parserError ? <FormErrorMessage>{parserError}</FormErrorMessage> : null}
          </FormControl>
          <HStack>
            <Button size="sm" onClick={() => void handleSave()} isLoading={isSaving} loadingText="Saving...">
              Save tool calling
            </Button>
          </HStack>
        </VStack>
      </FormSection>
    </Box>
  );
}
