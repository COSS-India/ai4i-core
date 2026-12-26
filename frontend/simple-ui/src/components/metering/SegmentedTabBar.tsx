import { Button, ButtonGroup, HStack } from "@chakra-ui/react";
import React from "react";

export interface SegmentedTabOption<T extends string> {
  id: T;
  label: string;
}

interface SegmentedTabBarProps<T extends string> {
  readonly options: ReadonlyArray<SegmentedTabOption<T>>;
  readonly activeId: T;
  readonly onChange: (id: T) => void;
  readonly justify?: "flex-start" | "flex-end" | "center";
  readonly mb?: number;
}

function SegmentedTabBar<T extends string>({
  options,
  activeId,
  onChange,
  justify = "flex-start",
  mb = 0,
}: Readonly<SegmentedTabBarProps<T>>) {
  return (
    <HStack justify={justify} spacing={3} mb={mb} flexWrap="wrap">
      <ButtonGroup
        size="sm"
        isAttached
        variant="outline"
        bg="neutral.100"
        borderRadius="md"
        p={0.5}
        borderWidth="1px"
        borderColor="neutral.200"
      >
        {options.map((option) => (
          <Button
            key={option.id}
            onClick={() => onChange(option.id)}
            bg={activeId === option.id ? "surface" : "transparent"}
            color="neutral.800"
            fontWeight={activeId === option.id ? "bold" : "medium"}
            boxShadow={activeId === option.id ? "sm" : "none"}
            border="none"
            _hover={{ bg: activeId === option.id ? "surface" : "neutral.50" }}
            px={4}
          >
            {option.label}
          </Button>
        ))}
      </ButtonGroup>
    </HStack>
  );
}

export default SegmentedTabBar;
