import { HamburgerIcon } from "@chakra-ui/icons";
import {
  Box,
  Button,
  Checkbox,
  HStack,
  IconButton,
  Input,
  type InputProps,
  Text,
  Tooltip,
  useDisclosure,
  VStack,
} from "@chakra-ui/react";
import React, { useMemo, useRef, useState } from "react";
import {
  MAX_THRESHOLD_PERCENT,
  MIN_THRESHOLD_PERCENT,
  type ThresholdDraftBand,
} from "../../types/notificationAlerts";
import StandardModal from "../common/StandardModal";

/** What the cell needs back from a row's validator. */
export interface ThresholdBandsValidation {
  /** Index-aligned with the bands; empty string where the band is fine. */
  bandErrors: string[];
  /** Row-level problem (duplicates / wrong count), else null. */
  rowError: string | null;
  /** Non-null when the whole set is valid. */
  bands: readonly unknown[] | null;
}

interface ThresholdBandsCellProps<B extends ThresholdDraftBand> {
  /** The row's current draft bands — exactly THRESHOLD_BAND_COUNT of them. */
  bands: B[];
  /** Row display name, for the modal title and the inputs' accessible names. */
  rowLabel: string;
  /** Called with the edited set when the user applies the modal. */
  onApply: (bands: B[]) => void;
  /** The row's band rules — gates Apply and drives the inline errors. */
  validate: (bands: B[]) => ThresholdBandsValidation;
  /** Suffix after each value. Defaults to "%" (metering). */
  unitSuffix?: (band: B) => string;
  /** Unit as read out by screen readers. Defaults to "percent" (metering). */
  unitWord?: (band: B) => string;
  /** The modal's guidance line. Defaults to the metering percentage rules. */
  hint?: string;
  inputMode?: InputProps["inputMode"];
  maxLength?: number;
}

const percentSuffix = () => "%";
const percentWord = () => "percent";

/**
 * The Thresholds cell: one read-only box per band, plus an icon opening a
 * small editor. Shared by the metering Alerts Catalog (the defaults) and
 * the Monitoring Alerts Catalog (value + unit bands, which passes its own
 * unit, hint, rules and input limits).
 */
function ThresholdBandsCell<B extends ThresholdDraftBand>({
  bands,
  rowLabel,
  onApply,
  validate,
  unitSuffix = percentSuffix,
  unitWord = percentWord,
  hint = `Check the thresholds that should fire and set each percentage. ${MIN_THRESHOLD_PERCENT}-${MAX_THRESHOLD_PERCENT}%, no duplicates.`,
  inputMode = "numeric",
  // 3 chars, not 2: typing 100 and being told "1-99 only" explains the
  // rule, where silently refusing the keystroke just looks broken.
  maxLength = 3,
}: Readonly<ThresholdBandsCellProps<B>>) {
  const { isOpen, onOpen, onClose } = useDisclosure();
  const [editBands, setEditBands] = useState<B[]>(bands);
  const firstInputRef = useRef<HTMLInputElement>(null);

  const validation = useMemo(() => validate(editBands), [validate, editBands]);

  const handleOpen = () => {
    // Re-seed from the draft every time, so a previous Cancel leaves nothing
    // behind.
    setEditBands(bands.map((band) => ({ ...band })));
    onOpen();
  };

  const updateBand = (index: number, patch: Partial<ThresholdDraftBand>) => {
    setEditBands((prev) =>
      prev.map((band, i) => (i === index ? { ...band, ...patch } : band)),
    );
  };

  const handleApply = () => {
    if (!validation.bands) return;
    // Sorted and normalised on the way out ("07" -> "7"), which is safe to do
    // here because it happens on Apply, not per keystroke — re-sorting while
    // someone was typing would shuffle the fields under the cursor. Every
    // value is a valid number by now, or the validator would have refused.
    onApply(
      editBands
        .map((band) => ({ ...band, value: String(Number(band.value.trim())) }))
        .sort((a, b) => Number(a.value) - Number(b.value)),
    );
    onClose();
  };

  return (
    <>
      <HStack spacing={2}>
        {/* Index keys on purpose: the list is a fixed 3 bands that are never
            inserted, removed or reordered, and `value` — the only other
            candidate — is user-editable and so collides mid-edit. */}
        {bands.map((band, index) => (
          <Tooltip
            key={index}
            label={band.active ? "On" : "Off"}
            openDelay={300}
          >
            <Box
              px={2}
              py={1}
              minW="52px"
              textAlign="center"
              fontSize="sm"
              borderWidth="1px"
              borderRadius="md"
              borderStyle={band.active ? "solid" : "dashed"}
              borderColor={band.active ? "blue.300" : "neutral.200"}
              bg={band.active ? "blue.50" : "neutral.50"}
              color={band.active ? "blue.800" : "neutral.400"}
              fontWeight={band.active ? "semibold" : "normal"}
              aria-label={`${band.value} ${unitWord(band)}, ${band.active ? "on" : "off"}`}
            >
              {band.value}
              {unitSuffix(band)}
            </Box>
          </Tooltip>
        ))}
        <Tooltip label="Edit thresholds" hasArrow openDelay={300}>
          <IconButton
            aria-label={`Edit thresholds for ${rowLabel}`}
            icon={<HamburgerIcon boxSize={5} />}
            size="sm"
            variant="ghost"
            color="neutral.700"
            onClick={handleOpen}
          />
        </Tooltip>
      </HStack>

      <StandardModal
        isOpen={isOpen}
        onClose={onClose}
        size="sm"
        title={`Edit thresholds — ${rowLabel}`}
        modalProps={{ initialFocusRef: firstInputRef }}
        footer={
          <HStack spacing={3}>
            <Button variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button
              colorScheme="blue"
              onClick={handleApply}
              isDisabled={!validation.bands}
            >
              Apply
            </Button>
          </HStack>
        }
      >
        <VStack align="stretch" spacing={3}>
          <Text fontSize="sm" color="neutral.600">
            {hint}
          </Text>

          {/* Index keys for the same reason as the boxes above — and here a
              value key would actively break things: two fields briefly
              share a number while retyping, and React would drop one. */}
          {editBands.map((band, index) => {
            const error = validation.bandErrors[index] ?? "";
            return (
              <Box key={index}>
                <HStack spacing={3}>
                  <Checkbox
                    isChecked={band.active}
                    onChange={(e) =>
                      updateBand(index, { active: e.target.checked })
                    }
                    aria-label={`Enable threshold ${index + 1}`}
                  />
                  <Input
                    ref={index === 0 ? firstInputRef : undefined}
                    value={band.value}
                    onChange={(e) =>
                      updateBand(index, { value: e.target.value })
                    }
                    aria-label={`Threshold ${index + 1} ${unitWord(band)}`}
                    isInvalid={Boolean(error)}
                    inputMode={inputMode}
                    maxLength={maxLength}
                    size="sm"
                    w="80px"
                    textAlign="right"
                  />
                  <Text fontSize="sm" color="neutral.600">
                    {unitSuffix(band)}
                  </Text>
                  {error ? (
                    <Text fontSize="xs" color="red.500">
                      {error}
                    </Text>
                  ) : null}
                </HStack>
              </Box>
            );
          })}

          {validation.rowError ? (
            <Text fontSize="xs" color="red.500">
              {validation.rowError}
            </Text>
          ) : null}

          <Text fontSize="xs" color="neutral.500">
            Applies to this row only. Nothing is saved until you Submit.
          </Text>
        </VStack>
      </StandardModal>
    </>
  );
}

export default ThresholdBandsCell;
