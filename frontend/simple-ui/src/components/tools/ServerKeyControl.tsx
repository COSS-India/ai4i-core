import { Badge, Button, FormControl, FormErrorMessage, HStack, Input, Switch, Text, VStack } from "@chakra-ui/react";
import React, { useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import FormActions from "../common/FormActions";
import StandardModal from "../common/StandardModal";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import {
  deleteToolServerKey,
  setToolServerKey,
  setToolServerShareKey,
  type ToolServerDetail,
} from "../../services/agentRegistryService";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showError } from "../../utils/errorHandler";
import { showToast } from "../../utils/toast";

/** What to enter, by how the server writes the key in its header. */
function formatHint(scheme: ToolServerDetail["auth_scheme"]): string {
  if (scheme === "Bearer") return "Enter the token; it is sent as \"Bearer <token>\".";
  if (scheme === "Basic") return "Enter user:password; it is sent as Basic auth.";
  return "It is sent exactly as entered.";
}

/** Which key an action addresses: the caller's institution's, or a platform-wide server's default. */
type KeyTarget = "own" | "default";

const LABELS: Record<KeyTarget, { noun: string; set: string; replace: string }> = {
  own: { noun: "your API key", set: "Set your key", replace: "Replace key" },
  default: { noun: "the default API key", set: "Set default key", replace: "Replace default key" },
};

type ServerKeyControlProps = {
  server: ToolServerDetail;
  /** The caller may store keys (tools.write). */
  canManage: boolean;
  /** The caller may lend the owner's key to other institutions (tools.publish). */
  canShare: boolean;
  /** The adopter admin, who sets a platform-wide server's default key. */
  isPlatformAdmin: boolean;
  onChanged: () => Promise<void>;
};

/**
 * The institution's own API key for a server that takes one. A call uses the
 * caller's own key, else a platform-wide server's default key (set by the
 * adopter admin), else the owner's key when the owner shares it ("Other
 * institutions use my key"); never another institution's otherwise.
 */
export default function ServerKeyControl({
  server,
  canManage,
  canShare: mayShare,
  isPlatformAdmin,
  onChanged,
}: Readonly<ServerKeyControlProps>) {
  const [editing, setEditing] = useState<KeyTarget | null>(null);
  const [removing, setRemoving] = useState<KeyTarget | null>(null);
  const [value, setValue] = useState("");
  const [isSaving, setSaving] = useState(false);
  const [error, setError] = useState<AgenticApiError | null>(null);

  if (!server.auth_header) {
    return <Text fontSize="sm">Not needed</Text>;
  }
  const { own, default: hasDefault, owner: ownerShares } = server.credential;
  const canSetDefault = canManage && isPlatformAdmin && server.tenant_id === null;
  // An institution's own keyed server can lend its key to other institutions.
  const canShare = mayShare && server.owned && server.tenant_id !== null;

  const setShared = async (share: boolean) => {
    setSaving(true);
    try {
      await setToolServerShareKey(server.id, share);
      showToast({
        type: "success",
        message: share
          ? "Other institutions without their own key now use yours."
          : "Other institutions now need their own key.",
      });
      await onChanged();
    } catch (e) {
      showError(e);
    } finally {
      setSaving(false);
    }
  };

  const save = async () => {
    if (!editing) return;
    setSaving(true);
    setError(null);
    try {
      await setToolServerKey(server.id, value, editing === "default");
      showToast({ type: "success", message: `Stored ${LABELS[editing].noun}.` });
      setEditing(null);
      setValue("");
      await onChanged();
    } catch (e) {
      setError(parseAgenticError(e, "Could not store the key."));
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    if (!removing) return;
    setSaving(true);
    try {
      await deleteToolServerKey(server.id, removing === "default");
      showToast({ type: "success", message: `Removed ${LABELS[removing].noun}.` });
      setRemoving(null);
      await onChanged();
    } catch (e) {
      showError(e);
    } finally {
      setSaving(false);
    }
  };

  const open = (target: KeyTarget) => {
    setError(null);
    setValue("");
    setEditing(target);
  };

  const close = () => {
    setEditing(null);
    setValue("");
  };

  let state: React.ReactNode;
  if (own) {
    state = <Badge colorScheme="green">Your key is set</Badge>;
  } else if (hasDefault) {
    state = <Badge colorScheme="blue">Platform default key</Badge>;
  } else if (ownerShares) {
    state = <Badge colorScheme="blue">Owner&apos;s key, shared</Badge>;
  } else {
    state = <Badge colorScheme="orange">No key: calls fail</Badge>;
  }

  const removeBody =
    removing === "default"
      ? "Institutions without their own key can't call this server's tools until a default key is set again."
      : hasDefault
        ? "Your institution's calls will use the platform's default key."
        : ownerShares
          ? "Your institution's calls will use the key the server's owner shares."
          : "Your institution's agents can't call this server's tools until a key is set again.";

  return (
    <VStack align="stretch" spacing={1}>
      <HStack spacing={2} flexWrap="wrap">
        {state}
        {own && hasDefault ? <Badge colorScheme="blue">Default key set</Badge> : null}
        <Text fontSize="xs" color="ink.500" fontFamily="mono">
          {server.auth_scheme ? `${server.auth_header}: ${server.auth_scheme}` : server.auth_header}
        </Text>
      </HStack>
      {canShare ? (
        <HStack spacing={2}>
          <Switch
            size="sm"
            isChecked={server.share_key}
            // Sharing needs the institution's own key stored first.
            isDisabled={isSaving || (!own && !server.share_key)}
            onChange={(e) => void setShared(e.target.checked)}
            aria-label={`Other institutions use my key for ${server.name}`}
          />
          <Text fontSize="xs">Other institutions use my key when they have none of their own</Text>
        </HStack>
      ) : null}
      {canManage ? (
        <HStack spacing={2} flexWrap="wrap">
          <Button size="xs" variant="outline" onClick={() => open("own")}>
            {own ? LABELS.own.replace : LABELS.own.set}
          </Button>
          {own ? (
            <Button size="xs" variant="ghost" colorScheme="red" onClick={() => setRemoving("own")}>
              Remove
            </Button>
          ) : null}
          {canSetDefault ? (
            <Button size="xs" variant="outline" onClick={() => open("default")}>
              {hasDefault ? LABELS.default.replace : LABELS.default.set}
            </Button>
          ) : null}
          {canSetDefault && hasDefault ? (
            <Button size="xs" variant="ghost" colorScheme="red" onClick={() => setRemoving("default")}>
              Remove default
            </Button>
          ) : null}
        </HStack>
      ) : null}
      <StandardModal
        isOpen={editing !== null}
        onClose={() => {
          if (!isSaving) close();
        }}
        title={editing === "default" ? `Default API key for ${server.name}` : `API key for ${server.name}`}
        footer={
          <FormActions
            submitLabel="Store key"
            onCancel={close}
            onSubmit={() => void save()}
            isLoading={isSaving}
            isDisabled={!value.trim()}
            pt={0}
          />
        }
      >
        <VStack align="stretch" spacing={3}>
          <FormControl isInvalid={!!error && error.status === 422}>
            <FieldLabel>{`Value of ${server.auth_header}`}</FieldLabel>
            <Input
              type="password"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              autoComplete="off"
              maxLength={8192}
            />
            {error && error.status === 422 ? (
              <FormErrorMessage>{error.message}</FormErrorMessage>
            ) : (
              <FieldHint>
                {editing === "default"
                  ? "Stored encrypted and never shown again. Used by every institution that has no key of its own."
                  : "Stored encrypted and never shown again. Used only for your institution's calls."}{" "}
                {formatHint(server.auth_scheme)}
              </FieldHint>
            )}
          </FormControl>
          {error && error.status !== 422 ? <ApiErrorAlert error={error} title="Key not stored" /> : null}
        </VStack>
      </StandardModal>
      <ConfirmDialog
        isOpen={removing !== null}
        onClose={() => setRemoving(null)}
        onConfirm={() => void remove()}
        title={removing === "default" ? "Remove the default API key?" : "Remove your API key?"}
        body={removeBody}
        confirmLabel="Remove key"
        confirmColorScheme="red"
        isConfirmLoading={isSaving}
        isCentered
      />
    </VStack>
  );
}
