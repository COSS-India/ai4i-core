import {
  Alert,
  AlertDescription,
  AlertIcon,
  Box,
  Button,
  Collapse,
  FormControl,
  HStack,
  Input,
  Text,
  useDisclosure,
  VStack,
} from "@chakra-ui/react";
import { useQueryClient } from "@tanstack/react-query";
import React, { useRef, useState } from "react";
import { FiChevronDown, FiDownload, FiInfo } from "react-icons/fi";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import FormSection from "../common/FormSection";
import SkillPreview from "./SkillPreview";
import LoadErrorAlert from "../agentic/LoadErrorAlert";
import VisibilityChoice from "../agentic/VisibilityChoice";
import type { Visibility } from "../../services/agentRegistryService";
import { useRegistryLimits } from "../../hooks/useAgentRegistry";
import { addSkillVersion, createSkill, skillsKeys } from "../../services/skillsService";
import {
  checkSkillFile,
  parseSkillMarkdown,
  SAMPLE_SKILL_FILE_NAME,
  SAMPLE_SKILL_MD,
  type ParsedSkill,
} from "../../utils/skillMarkdown";
import { parseAgenticError } from "../../utils/agenticErrors";
import { formatFileSize, utf8ByteLength } from "../../utils/helpers";
import { showToast } from "../../utils/toast";

type UploadSkillDrawerProps = {
  isOpen: boolean;
  onClose: () => void;
  /** Set to upload a new version of this skill instead of creating one. The file's name must match. */
  existing?: { id: string; name: string } | null;
};

type ParsedUpload = ParsedSkill & { content: string; fileName: string; file: File };

const FILE_INPUT_ID = "skill-md-file";

function downloadSample() {
  const blob = new Blob([SAMPLE_SKILL_MD], { type: "text/markdown" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = SAMPLE_SKILL_FILE_NAME;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** Upload a skill as a .md file: pick, check, review, then save. */
export default function UploadSkillDrawer({
  isOpen,
  onClose,
  existing = null,
}: Readonly<UploadSkillDrawerProps>) {
  const queryClient = useQueryClient();
  const limitsQuery = useRegistryLimits("tools");
  const limits = limitsQuery.data?.skill;
  const fileInputRef = useRef<HTMLInputElement>(null);
  // The file picked last; a read of an earlier pick that finishes late is dropped.
  const currentFile = useRef<File | null>(null);
  const requirements = useDisclosure();
  const [fileName, setFileName] = useState("");
  const [parsed, setParsed] = useState<ParsedUpload | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [isSaving, setIsSaving] = useState(false);
  const [visibility, setVisibility] = useState<Visibility>("public");

  const reset = () => {
    setVisibility("public");
    setFileName("");
    setParsed(null);
    setErrors([]);
    currentFile.current = null;
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const close = () => {
    reset();
    onClose();
  };

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    currentFile.current = file ?? null;
    setParsed(null);
    setErrors([]);
    setFileName(file?.name ?? "");
    if (!file) return;
    if (!limits) {
      setErrors([
        limitsQuery.isError
          ? "The platform limits could not be loaded. Retry above, then pick the file again."
          : "The platform limits haven't loaded yet. Try again in a moment.",
      ]);
      return;
    }

    const fileError = checkSkillFile(file, limits);
    if (fileError) {
      setErrors([fileError]);
      return;
    }

    let content: string;
    try {
      content = await file.text();
    } catch {
      if (currentFile.current === file) setErrors(["The file could not be read."]);
      return;
    }
    if (currentFile.current !== file) return;

    const result = parseSkillMarkdown(content, limits);
    if (!result.ok) {
      setErrors(result.errors);
      return;
    }
    if (existing && result.skill.name !== existing.name) {
      setErrors([`name must stay "${existing.name}" to add a version to this skill.`]);
      return;
    }
    setParsed({ ...result.skill, content, fileName: file.name, file });
  };

  const handleSave = async () => {
    if (!parsed) return;
    setIsSaving(true);
    try {
      if (existing) {
        const version = await addSkillVersion(existing.id, parsed.file);
        showToast({ type: "success", message: `Version ${version.version} of "${existing.name}" uploaded as a draft.` });
      } else {
        const created = await createSkill(parsed.file, visibility);
        showToast({ type: "success", message: `Skill "${created.skill.name}" uploaded as a draft.` });
      }
      await queryClient.invalidateQueries({ queryKey: skillsKeys.all });
      close();
    } catch (error: unknown) {
      const { message, details } = parseAgenticError(error, "The skill could not be uploaded.");
      setErrors(details.length > 0 ? details.map((d) => d.message) : [message]);
      setParsed(null);
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <FormDrawer
      isOpen={isOpen}
      onClose={close}
      lockDismiss={isSaving}
      size="wide"
      title={existing ? "Upload New Version" : "Upload Skill"}
      description={
        existing
          ? `Upload a Markdown file as a new draft version of ${existing.name}. Publish it to make it available to agents.`
          : "Upload a Markdown file of instructions that agents can use."
      }
      footer={
        <FormActions
          submitLabel={existing ? "Upload Version" : "Upload Skill"}
          onCancel={close}
          onSubmit={() => void handleSave()}
          isLoading={isSaving}
          loadingText="Uploading..."
          isDisabled={!parsed}
          justify="space-between"
          pt={0}
        />
      }
    >
      <VStack spacing={0} align="stretch">
        {limitsQuery.isError ? (
          <LoadErrorAlert
            error={parseAgenticError(limitsQuery.error, "Could not load the platform limits.")}
            onRetry={() => void limitsQuery.refetch()}
          />
        ) : null}
        <FormSection title="Upload Skill File">
          <HStack
            mb={5}
            p={3}
            spacing={3}
            justify="space-between"
            borderWidth="1px"
            borderColor="blue.100"
            borderRadius="md"
            bg="blue.50"
          >
            <Text fontSize="sm" color="ink.700">
              Start from the sample: it shows the required front matter and a typical layout.
            </Text>
            <Button
              size="xs"
              variant="outline"
              bg="surface"
              flexShrink={0}
              leftIcon={<FiDownload aria-hidden />}
              onClick={downloadSample}
            >
              Sample .md
            </Button>
          </HStack>

          <FormControl>
            <FieldLabel
              hint="A Markdown file with a name, a description and the skill's instructions."
              formLabelProps={{ mb: 2, htmlFor: FILE_INPUT_ID }}
            >
              Upload Markdown File
            </FieldLabel>
            <Box
              position="relative"
              h="40px"
              borderWidth="1px"
              borderColor="ink.200"
              borderRadius="md"
              bg="surface"
              opacity={isSaving ? 0.6 : 1}
              _focusWithin={{
                borderColor: "blue.500",
                boxShadow: "0 0 0 1px var(--chakra-colors-blue-500)",
              }}
            >
              <Input
                id={FILE_INPUT_ID}
                ref={fileInputRef}
                type="file"
                accept=".md,text/markdown"
                onChange={(e) => void handleFileChange(e)}
                disabled={isSaving}
                position="absolute"
                top={0}
                left={0}
                w="full"
                h="full"
                opacity={0}
                p={0}
                m={0}
                cursor={isSaving ? "not-allowed" : "pointer"}
                zIndex={1}
                sx={{ "&::file-selector-button": { display: "none" } }}
              />
              <HStack h="full" px={2} spacing={3} pointerEvents="none">
                <Text
                  as="span"
                  px={3}
                  h="28px"
                  display="inline-flex"
                  alignItems="center"
                  flexShrink={0}
                  borderWidth="1px"
                  borderColor="ink.200"
                  borderRadius="md"
                  bg="ink.50"
                  fontSize="sm"
                  fontWeight="600"
                  color="ink.800"
                >
                  Browse
                </Text>
                <Text fontSize="sm" color={fileName ? "ink.800" : "ink.500"} noOfLines={1}>
                  {fileName || "Select a .md file"}
                </Text>
              </HStack>
            </Box>
            <FieldHint mt={2}>
              {limits
                ? `Markdown (.md) only · file up to ${formatFileSize(limits.file_max_bytes)} · instructions up to ${formatFileSize(limits.content_max_bytes)}`
                : "Markdown (.md) only"}
            </FieldHint>

            <Box mt={4} bg="ink.50" borderRadius="md">
              <Button
                variant="unstyled"
                display="flex"
                alignItems="center"
                w="full"
                h="auto"
                px={3}
                py={2.5}
                fontSize="sm"
                fontWeight="500"
                color="ink.600"
                onClick={requirements.onToggle}
                aria-expanded={requirements.isOpen}
                aria-controls="skill-file-requirements"
              >
                <Box as={FiInfo} aria-hidden mr={2} />
                File requirements
                <Box
                  as={FiChevronDown}
                  aria-hidden
                  ml="auto"
                  transform={requirements.isOpen ? "rotate(180deg)" : undefined}
                  transition="transform 0.2s"
                />
              </Button>
              <Collapse in={requirements.isOpen} animateOpacity>
                <VStack
                  id="skill-file-requirements"
                  align="stretch"
                  spacing={1}
                  px={3}
                  pb={3}
                  fontSize="xs"
                  color="ink.500"
                  lineHeight="1.5"
                >
                  <Text>
                    The file starts with a front matter block between two <code>---</code> lines,
                    followed by the instructions in Markdown.
                  </Text>
                  <Text>
                    <Text as="span" fontWeight="600" color="ink.700">name:</Text> required. 1–64
                    characters: lowercase letters, numbers and hyphens (-). Must differ from every
                    other skill.
                  </Text>
                  <Text>
                    <Text as="span" fontWeight="600" color="ink.700">description:</Text> required.
                    What the skill does and when to use it
                    {limits ? `, up to ${limits.description_max_chars} characters` : ""}.
                  </Text>
                  <Text>
                    <Text as="span" fontWeight="600" color="ink.700">Instructions:</Text> required.
                    Everything after the front matter.
                  </Text>
                </VStack>
              </Collapse>
            </Box>
          </FormControl>
        </FormSection>

        {existing ? null : (
          <FormSection title="Sharing">
            <VisibilityChoice value={visibility} onChange={setVisibility} what="its published versions" />
          </FormSection>
        )}

        {errors.length > 0 ? (
          <Alert status="error" borderRadius="md" mt={4}>
            <AlertIcon />
            <AlertDescription>
              <VStack align="stretch" spacing={3}>
                <Box>
                  <Text fontWeight="semibold" mb={2}>The file can&apos;t be uploaded</Text>
                  <Box as="ul" pl={4}>
                    {errors.map((error) => (
                      <Text key={error} as="li" fontSize="sm" mb={1}>
                        {error}
                      </Text>
                    ))}
                  </Box>
                </Box>
                <Button size="sm" variant="outline" onClick={reset} alignSelf="flex-start">
                  Clear & Upload New File
                </Button>
              </VStack>
            </AlertDescription>
          </Alert>
        ) : null}

        {parsed ? (
          <Box mt={6}>
            <SkillPreview
              name={parsed.name}
              description={parsed.description}
              fileName={parsed.fileName}
              sizeBytes={utf8ByteLength(parsed.content)}
              body={parsed.body}
            />
          </Box>
        ) : null}
      </VStack>
    </FormDrawer>
  );
}
