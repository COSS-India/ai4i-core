import { Button, HStack, Text } from "@chakra-ui/react";
import { useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import FormDrawer from "../common/FormDrawer";
import ReadOnlyField from "../common/ReadOnlyField";
import SkillPreview from "./SkillPreview";
import { deleteSkill, skillsKeys, type Skill } from "../../services/skillsService";
import { parseSkillMarkdown } from "../../utils/skillMarkdown";
import { showToast } from "../../utils/toast";
import { fmtDate } from "../../utils/valueFormatters";

type SkillViewDrawerProps = {
  skill: Skill | null;
  onClose: () => void;
  canManage: boolean;
};

/** Instructions without the front matter; the whole file if it no longer parses. */
function skillBody(content: string): string {
  const result = parseSkillMarkdown(content);
  return result.ok ? result.skill.body : content;
}

export default function SkillViewDrawer({ skill, onClose, canManage }: Readonly<SkillViewDrawerProps>) {
  const queryClient = useQueryClient();
  const [isConfirmOpen, setConfirmOpen] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);

  const handleDelete = async () => {
    if (!skill) return;
    setIsDeleting(true);
    try {
      await deleteSkill(skill.id);
      await queryClient.invalidateQueries({ queryKey: skillsKeys.all });
      showToast({ type: "success", message: `Skill "${skill.name}" deleted.` });
      setConfirmOpen(false);
      onClose();
    } catch {
      showToast({ type: "error", message: "The skill could not be deleted." });
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <>
      <FormDrawer
        isOpen={skill != null}
        onClose={onClose}
        size="wide"
        title={skill?.name ?? "Skill"}
        description={skill?.description}
        footer={
          <HStack justify="space-between" w="full">
            <Button variant="outline" onClick={onClose}>
              Close
            </Button>
            {canManage ? (
              <Button colorScheme="red" variant="outline" onClick={() => setConfirmOpen(true)}>
                Delete
              </Button>
            ) : null}
          </HStack>
        }
      >
        {skill ? (
          <SkillPreview
            name={skill.name}
            description={skill.description}
            fileName={skill.file_name}
            sizeBytes={skill.size_bytes}
            body={skillBody(skill.content)}
            extraFields={<ReadOnlyField label="Uploaded">{fmtDate(skill.created_at)}</ReadOnlyField>}
          />
        ) : null}
      </FormDrawer>
      <ConfirmDialog
        isOpen={isConfirmOpen}
        onClose={() => setConfirmOpen(false)}
        onConfirm={handleDelete}
        title="Delete skill"
        body={
          <Text>
            Delete <strong>{skill?.name}</strong>? This can&apos;t be undone.
          </Text>
        }
        confirmLabel="Delete"
        confirmColorScheme="red"
        isConfirmLoading={isDeleting}
        confirmLoadingText="Deleting..."
      />
    </>
  );
}
