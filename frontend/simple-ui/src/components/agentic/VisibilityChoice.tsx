import { FormControl, Radio, RadioGroup, Stack } from "@chakra-ui/react";
import React from "react";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import type { Visibility } from "../../services/agentRegistryService";

type VisibilityChoiceProps = {
  value: Visibility;
  onChange: (value: Visibility) => void;
  /** What is shared, for the hint: "its published tools", "it once published". */
  what: string;
};

/** Shared or private, chosen when an item is created; the owner can change it later. */
export default function VisibilityChoice({ value, onChange, what }: Readonly<VisibilityChoiceProps>) {
  return (
    <FormControl as="fieldset">
      <FieldLabel formLabelProps={{ as: "legend" }}>Visibility</FieldLabel>
      <RadioGroup value={value} onChange={(v) => onChange(v as Visibility)}>
        <Stack direction="row" spacing={6}>
          <Radio value="public">Shared with every institution</Radio>
          <Radio value="private">Private</Radio>
        </Stack>
      </RadioGroup>
      <FieldHint>
        {value === "public"
          ? `Other institutions see ${what}. You can make it private later.`
          : "Only your institution sees it. You can share it later."}
      </FieldHint>
    </FormControl>
  );
}
