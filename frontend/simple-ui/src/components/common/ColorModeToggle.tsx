import { MoonIcon, SunIcon } from "@chakra-ui/icons";
import { IconButton, Tooltip, useColorMode } from "@chakra-ui/react";
import React from "react";

/** Switches between the light and dark themes; Chakra keeps the choice in localStorage. */
export default function ColorModeToggle() {
  const { colorMode, toggleColorMode } = useColorMode();
  const label = colorMode === "dark" ? "Switch to light mode" : "Switch to dark mode";
  return (
    <Tooltip label={label} openDelay={300}>
      <IconButton
        aria-label={label}
        icon={colorMode === "dark" ? <SunIcon /> : <MoonIcon />}
        onClick={toggleColorMode}
        variant="ghost"
        size="sm"
      />
    </Tooltip>
  );
}
