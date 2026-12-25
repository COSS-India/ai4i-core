import { Button, FormControl, HStack, Select, Text, VStack } from "@chakra-ui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useMemo, useState } from "react";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import { StatusBadge } from "../agentic/agenticDisplay";
import VisibilityControl from "../agentic/VisibilityControl";
import ConfirmDialog from "../common/ConfirmDialog";
import FieldLabel from "../common/FieldLabel";
import FormDrawer from "../common/FormDrawer";
import LoadingSpinner from "../common/LoadingSpinner";
import ReadOnlyField from "../common/ReadOnlyField";
import SkillPreview from "./SkillPreview";
import UploadSkillDrawer from "./UploadSkillDrawer";
import {
  deleteSkill,
  deprecateSkillVersion,
  getSkill,
  getSkillVersion,
  publishSkillVersion,
  skillsKeys,
  type SkillDetail,
  type SkillListItem,
  type SkillVersionSummary,
} from "../../services/skillsService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { showError } from "../../utils/errorHandler";
import { showToast } from "../../utils/toast";
import { fmtDate } from "../../utils/valueFormatters";

type SkillViewDrawerProps = {
  skill: SkillListItem | null;
  onClose: () => void;
  /** tools.write on a skill the caller may change: upload versions, retire. */
  canManage: boolean;
  /** tools.publish on such a skill: publish, deprecate, change visibility. */
  canPublish: boolean;
};

type VersionStep = "publish" | "deprecate";

type DrawerFooterProps = {
  current: SkillVersionSummary | undefined;
  canManage: boolean;
  canPublish: boolean;
  busyStep: VersionStep | null;
  onClose: () => void;
  onStep: (step: VersionStep) => void;
  onUpload: () => void;
  onRetire: () => void;
};

function DrawerFooter({
  current,
  canManage,
  canPublish,
  busyStep,
  onClose,
  onStep,
  onUpload,
  onRetire,
}: Readonly<DrawerFooterProps>) {
  return (
    <HStack justify="space-between" w="full" flexWrap="wrap" spacing={2}>
      <Button variant="outline" onClick={onClose}>
        Close
      </Button>
      {canManage || canPublish ? (
        <HStack spacing={2} flexWrap="wrap">
          {canPublish && current?.status === "draft" ? (
            <Button
              colorScheme="blue"
              onClick={() => onStep("publish")}
              isLoading={busyStep === "publish"}
              loadingText="Publishing..."
            >
              Publish v{current.version}
            </Button>
          ) : null}
          {canPublish && current?.status === "published" ? (
            <Button
              variant="outline"
              onClick={() => onStep("deprecate")}
              isLoading={busyStep === "deprecate"}
              loadingText="Deprecating..."
            >
              Deprecate v{current.version}
            </Button>
          ) : null}
          {canManage ? (
            <>
              <Button variant="outline" onClick={onUpload}>
                Upload new version
              </Button>
              <Button colorScheme="red" variant="outline" onClick={onRetire}>
                Retire
              </Button>
            </>
          ) : null}
        </HStack>
      ) : null}
    </HStack>
  );
}

type VersionFieldsProps = {
  skill: SkillDetail;
  version: SkillVersionSummary;
  canPublish: boolean;
  onVisibilityChanged: () => Promise<void>;
};

function scopeLabel(skill: SkillDetail): string {
  if (skill.tenant_id === null) return "Platform";
  return skill.owned ? "Your institution" : "Another institution";
}

function VersionFields({ skill, version, canPublish, onVisibilityChanged }: Readonly<VersionFieldsProps>) {
  return (
    <>
      <ReadOnlyField label="Status">
        <StatusBadge status={version.status} />
      </ReadOnlyField>
      <ReadOnlyField label="Scope">{scopeLabel(skill)}</ReadOnlyField>
      {skill.tenant_id === null ? null : (
        <ReadOnlyField label="Visibility">
          <VisibilityControl
            target="skill"
            id={skill.id}
            name={skill.name}
            visibility={skill.visibility}
            canChange={canPublish && skill.owned}
            onChanged={onVisibilityChanged}
          />
        </ReadOnlyField>
      )}
      <ReadOnlyField label="Uploaded">{fmtDate(version.created_at)}</ReadOnlyField>
      <ReadOnlyField label="Published">
        {version.published_at ? fmtDate(version.published_at) : "Not published"}
      </ReadOnlyField>
    </>
  );
}

export default function SkillViewDrawer({ skill, onClose, canManage, canPublish }: Readonly<SkillViewDrawerProps>) {
  const queryClient = useQueryClient();
  const skillId = skill?.id ?? "";
  // Keyed by skill so that opening another skill starts on its newest version.
  const [selection, setSelection] = useState<{ skillId: string; version: number } | null>(null);
  const selectedVersion = selection?.skillId === skillId ? selection.version : null;
  const [isConfirmOpen, setConfirmOpen] = useState(false);
  const [isUploadOpen, setUploadOpen] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [busyStep, setBusyStep] = useState<VersionStep | null>(null);

  const detailQuery = useQuery({
    queryKey: skillsKeys.detail(skillId),
    queryFn: () => getSkill(skillId),
    enabled: skillId !== "",
  });
  const detail = detailQuery.data;
  const versions = useMemo(
    () => [...(detail?.versions ?? [])].sort((a, b) => b.version - a.version),
    [detail],
  );

  const current = versions.find((v) => v.version === selectedVersion) ?? versions[0];

  // Only the selected version's content is fetched; a version's content never changes.
  const contentQuery = useQuery({
    queryKey: skillsKeys.version(skillId, current?.version ?? 0),
    queryFn: () => getSkillVersion(skillId, current!.version),
    enabled: skillId !== "" && current !== undefined,
    staleTime: Infinity,
  });
  const contentError = contentQuery.isError
    ? parseAgenticError(contentQuery.error, "Could not load the instructions.")
    : null;

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: skillsKeys.all });
  };

  const handleStep = async (step: VersionStep) => {
    if (!skill || !current) return;
    setBusyStep(step);
    try {
      const run = step === "publish" ? publishSkillVersion : deprecateSkillVersion;
      await run(skill.id, current.version);
      await refresh();
      showToast({
        type: "success",
        message: `Version ${current.version} ${step === "publish" ? "published" : "deprecated"}.`,
      });
    } catch (error) {
      showError(error);
    } finally {
      setBusyStep(null);
    }
  };

  const handleDelete = async () => {
    if (!skill) return;
    setIsDeleting(true);
    try {
      await deleteSkill(skill.id);
      await refresh();
      showToast({ type: "success", message: `Skill "${skill.name}" retired.` });
      setConfirmOpen(false);
      onClose();
    } catch (error) {
      showError(error);
      setConfirmOpen(false);
    } finally {
      setIsDeleting(false);
    }
  };

  const loadError = detailQuery.isError ? parseAgenticError(detailQuery.error, "Could not load the skill.") : null;

  return (
    <>
      <FormDrawer
        isOpen={skill != null}
        onClose={onClose}
        size="wide"
        title={skill?.name ?? "Skill"}
        description={current?.description ?? skill?.description ?? undefined}
        footer={
          <DrawerFooter
            current={current}
            canManage={canManage}
            canPublish={canPublish}
            busyStep={busyStep}
            onClose={onClose}
            onStep={(step) => void handleStep(step)}
            onUpload={() => setUploadOpen(true)}
            onRetire={() => setConfirmOpen(true)}
          />
        }
      >
        {detailQuery.isLoading ? <LoadingSpinner size="lg" label="Loading skill..." /> : null}
        {loadError ? <ApiErrorAlert error={loadError} title="Could not load the skill" /> : null}
        {detail && current ? (
          <VStack align="stretch" spacing={6}>
            <FormControl>
              <FieldLabel>Version</FieldLabel>
              <Select
                value={current.version}
                onChange={(e) => setSelection({ skillId, version: Number(e.target.value) })}
                aria-label="Skill version"
              >
                {versions.map((v) => (
                  <option key={v.id} value={v.version}>
                    {`v${v.version} · ${v.status}`}
                  </option>
                ))}
              </Select>
            </FormControl>
            <SkillPreview
              name={detail.name}
              description={current.description}
              sizeBytes={current.size_bytes}
              body={contentQuery.data?.content}
              bodyPlaceholder={
                contentError ? (
                  <ApiErrorAlert error={contentError} title="Could not load the instructions" />
                ) : (
                  <LoadingSpinner size="md" label="Loading instructions..." />
                )
              }
              extraFields={
                <VersionFields skill={detail} version={current} canPublish={canPublish} onVisibilityChanged={refresh} />
              }
            />
          </VStack>
        ) : null}
      </FormDrawer>
      <UploadSkillDrawer
        isOpen={isUploadOpen}
        onClose={() => setUploadOpen(false)}
        existing={skill ? { id: skill.id, name: skill.name } : null}
      />
      <ConfirmDialog
        isOpen={isConfirmOpen}
        onClose={() => setConfirmOpen(false)}
        onConfirm={handleDelete}
        title="Retire skill"
        body={
          <Text>
            Retire <strong>{skill?.name}</strong>? Agents can no longer use it. This is refused while a
            published agent version uses it.
          </Text>
        }
        confirmLabel="Retire"
        confirmColorScheme="red"
        isConfirmLoading={isDeleting}
        confirmLoadingText="Retiring..."
      />
    </>
  );
}
