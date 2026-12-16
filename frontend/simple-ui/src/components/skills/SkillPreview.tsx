import { Box, SimpleGrid, VStack } from "@chakra-ui/react";
import React from "react";
import FormSection from "../common/FormSection";
import Markdown from "../common/Markdown";
import ReadOnlyField from "../common/ReadOnlyField";
import { formatSkillSize } from "../../utils/skillMarkdown";

type SkillPreviewProps = {
  name: string;
  description: string;
  /** Shown on upload review; a saved skill has no file name. */
  fileName?: string;
  sizeBytes: number;
  /** The instructions after the front matter. */
  body: string;
  /** Extra read-only fields after Size (e.g. Status). */
  extraFields?: React.ReactNode;
};

/** Skill details and its rendered instructions. Same block on upload review and view. */
export default function SkillPreview({
  name,
  description,
  fileName,
  sizeBytes,
  body,
  extraFields,
}: Readonly<SkillPreviewProps>) {
  return (
    <VStack align="stretch" spacing={6}>
      <FormSection title="Details">
        <SimpleGrid columns={{ base: 1, md: 2 }} spacing={4}>
          <ReadOnlyField label="Name">{name}</ReadOnlyField>
          {fileName ? <ReadOnlyField label="File">{fileName}</ReadOnlyField> : null}
          <ReadOnlyField label="Description" fullWidth>
            {description}
          </ReadOnlyField>
          <ReadOnlyField label="Size">{formatSkillSize(sizeBytes)}</ReadOnlyField>
          {extraFields}
        </SimpleGrid>
      </FormSection>
      <FormSection title="Instructions">
        <Box
          borderWidth="1px"
          borderColor="ink.200"
          borderRadius="md"
          bg="white"
          px={4}
          py={3}
          maxH="28rem"
          overflowY="auto"
          tabIndex={0}
          aria-label="Skill instructions"
        >
          <Markdown>{body}</Markdown>
        </Box>
      </FormSection>
    </VStack>
  );
}
