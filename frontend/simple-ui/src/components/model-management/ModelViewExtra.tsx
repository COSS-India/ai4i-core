import React from "react";
import ModelExtraDetails from "./ModelDetails";
import ModelToolCallingSection from "./ModelToolCallingSection";
import type { ToolCapabilityData } from "../../services/agentRegistryService";
import type { ModelDetails } from "../../types/platform";

type ModelViewExtraProps = {
  model: ModelDetails;
  /** The user may change the tool-calling flags. */
  canSetToolCapability: boolean;
  onToolCapabilitySaved: (data: ToolCapabilityData) => void;
};

/** Extra sections of the model view drawer: dataset and config details, then tool calling for LLMs. */
export default function ModelViewExtra({
  model,
  canSetToolCapability,
  onToolCapabilitySaved,
}: Readonly<ModelViewExtraProps>) {
  const showToolCalling = canSetToolCapability && model.task?.type?.toLowerCase() === "llm";
  return (
    <>
      <ModelExtraDetails
        trainingDataset={model.trainingDataset}
        adapterConfig={model.adapterConfig}
        schema={model.schema}
      />
      {showToolCalling ? (
        <ModelToolCallingSection
          key={model.modelId}
          modelId={model.modelId}
          supportsTools={model.supportsTools ?? false}
          supportsParallelToolCalls={model.supportsParallelToolCalls ?? false}
          toolCallParser={model.toolCallParser ?? null}
          onSaved={onToolCapabilitySaved}
        />
      ) : null}
    </>
  );
}
