import {
  Badge,
  FormControl,
  FormLabel,
  HStack,
  Switch,
  Text,
  Tooltip,
} from "@chakra-ui/react";
import React, { useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import { setVisibility, type Visibility, type VisibilityTarget } from "../../services/agentRegistryService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { showError } from "../../utils/errorHandler";
import { showToast } from "../../utils/toast";

const LABELS: Record<VisibilityTarget, string> = {
  tool: "tool",
  agent: "agent",
  skill: "skill",
};

/**
 * The platform's CONFIRMATION_REQUIRED message is written for API callers: it
 * says "tenant" and ends by asking to repeat the call with `confirm`. The
 * dialog's button is that repeat, so the sentence goes.
 */
function warningText(message: string): string {
  return message
    .replace(/\s*Repeat with confirm: true[^.]*\.?$/, "")
    .replace(/tenant\(s\)/g, "institution(s)")
    .replace(/\btenants\b/g, "institutions");
}

/** "Private" / "Shared" badge for a tool, agent or skill. */
export function VisibilityBadge({
  visibility,
}: Readonly<{ visibility: Visibility }>) {
  const shared = visibility === "public";
  return (
    <Badge
      colorScheme={shared ? "purple" : "gray"}
      fontSize="xs"
      px={2}
      py={0.5}
      borderRadius="md"
    >
      {shared ? "Shared" : "Private"}
    </Badge>
  );
}

/** Whose item a list row is: the caller's institution's, or shared with it. */
export function OwnerBadge({
  owned,
  global = false,
}: Readonly<{ owned: boolean; global?: boolean }>) {
  if (owned) {
    return (
      <Badge colorScheme="blue" fontSize="xs" px={2} py={0.5} borderRadius="md">
        Mine
      </Badge>
    );
  }
  return (
    <Badge
      colorScheme={global ? "gray" : "purple"}
      fontSize="xs"
      px={2}
      py={0.5}
      borderRadius="md"
    >
      {global ? "Platform" : "Shared"}
    </Badge>
  );
}

type VisibilityControlProps = {
  target: VisibilityTarget;
  id: string;
  name: string;
  visibility: Visibility;
  /** The caller's institution owns the item and the caller may change it. */
  canChange: boolean;
  /** Why it can't be shared now (e.g. a stored credential); shown instead of the switch. */
  blockedReason?: string;
  onChanged: (visibility: Visibility) => void | Promise<void>;
};

/**
 * Owner's switch between private and shared with every institution. Making it
 * private first asks the platform, which answers with what other institutions
 * still use; the owner confirms that before it takes effect.
 */
export default function VisibilityControl({
  target,
  id,
  name,
  visibility,
  canChange,
  blockedReason,
  onChanged,
}: Readonly<VisibilityControlProps>) {
  const [isSaving, setSaving] = useState(false);
  const [warning, setWarning] = useState<string | null>(null);
  const label = LABELS[target];
  const shared = visibility === "public";

  const apply = async (next: Visibility, confirm: boolean) => {
    setSaving(true);
    try {
      const saved = await setVisibility(target, id, next, confirm);
      setWarning(null);
      showToast({
        type: "success",
        message:
          saved === "public"
            ? `${name} is shared with every institution.`
            : `${name} is private to your institution.`,
      });
      await onChanged(saved);
    } catch (error) {
      const parsed = parseAgenticError(
        error,
        `Could not change who can use this ${label}.`,
      );
      if (parsed.code === "CONFIRMATION_REQUIRED") {
        setWarning(warningText(parsed.message));
      } else {
        showError(error);
      }
    } finally {
      setSaving(false);
    }
  };

  if (!canChange) return <VisibilityBadge visibility={visibility} />;

  const switchId = `visibility-${target}-${id}`;
  const control = (
    <FormControl
      display="flex"
      alignItems="center"
      w="auto"
      isDisabled={isSaving || (!shared && !!blockedReason)}
    >
      <Switch
        id={switchId}
        size="sm"
        colorScheme="purple"
        isChecked={shared}
        onChange={() => void apply(shared ? "private" : "public", false)}
        aria-label={`Share ${name} with every institution`}
      />
      <FormLabel
        htmlFor={switchId}
        mb={0}
        ml={2}
        fontSize="sm"
        fontWeight="normal"
      >
        {shared ? "Shared" : "Private"}
      </FormLabel>
    </FormControl>
  );

  // Rows that hold this control are clickable; a click here must not open the row.
  return (
    <HStack spacing={2} onClick={(event) => event.stopPropagation()}>
      {blockedReason && !shared ? (
        <Tooltip label={blockedReason} hasArrow placement="top">
          <span>{control}</span>
        </Tooltip>
      ) : (
        control
      )}
      <ConfirmDialog
        isOpen={warning !== null}
        onClose={() => {
          if (!isSaving) setWarning(null);
        }}
        onConfirm={() => void apply("private", true)}
        title={`Make ${name} private?`}
        body={<Text fontSize="sm">{warning}</Text>}
        confirmLabel="Make private"
        confirmColorScheme="red"
        isConfirmLoading={isSaving}
        confirmLoadingText="Saving..."
        isCentered
      />
    </HStack>
  );
}

type OwnerCellProps = {
  owned: boolean;
  tenantId: number | null;
  /** Set for the adopter admin: other institutions' rows show the institution's name. */
  institutionName?: (tenantId: number | null) => string;
};

/** A list row's owner: Mine / Shared / Platform, or for the admin the institution's name. */
export function OwnerCell({ owned, tenantId, institutionName }: Readonly<OwnerCellProps>) {
  if (institutionName && !owned) {
    return (
      <Text fontSize="sm" isTruncated title={institutionName(tenantId)}>
        {institutionName(tenantId)}
      </Text>
    );
  }
  return <OwnerBadge owned={owned} global={tenantId === null} />;
}
