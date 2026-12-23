// Collapsible sidebar component for navigation

import {
  Box,
  Button,
  Flex,
  Icon,
  Switch,
  Text,
  Tooltip,
  VStack,
  useColorModeValue,
} from "@chakra-ui/react";
import { useRouter } from "next/router";
import React, { useCallback, useMemo, useState } from "react";
import { MdOutlineVisibility, MdOutlineVisibilityOff, MdPushPin } from "react-icons/md";
import { TABS } from "../../config/constants";
import { HARNESS_SECTION_ID, getNavSections, type NavItem, type NavSection } from "../../config/sidebarNav";
import { useAuth } from "../../hooks/useAuth";
import { useSessionExpiry } from "../../hooks/useSessionExpiry";
import { useSidebarHarness } from "../../hooks/useSidebarHarness";
import {
  SIDEBAR_COLLAPSED_WIDTH,
  SIDEBAR_EXPANDED_WIDTH,
} from "../../hooks/useSidebarPin";
import { getTenantIdFromToken } from "../../utils/helpers";
import { getHomePath, getUsageDashboardOverviewPath } from "../../utils/navigation";
import AdopterLogo from "./AdopterLogo";

const focusReset = { boxShadow: "none", outline: "none" } as const;
const focusVisible = {
  boxShadow: "none",
  outline: "2px solid",
  outlineColor: "blue.500",
  outlineOffset: "2px",
} as const;

type NavigateHandler = (e: React.MouseEvent, path: string, requiresAuth: boolean, itemId: string) => void;

interface NavButtonProps {
  item: NavItem;
  isExpanded: boolean;
  onNavigate: NavigateHandler;
}

const NavButton: React.FC<Readonly<NavButtonProps>> = ({ item, isExpanded, onNavigate }) => {
  const router = useRouter();
  const hoverBgColor = useColorModeValue("ink.50", "gray.900");
  const activeBg = useColorModeValue("brand.50", "whiteAlpha.200");
  const inactiveIconColor = useColorModeValue("ink.500", "gray.300");
  const isActive = router.pathname === item.path || router.pathname.startsWith(`${item.path}/`);

  const button = (
    <Button
      variant="ghost"
      size="sm"
      h="9"
      minH="9"
      w="full"
      position="relative"
      justifyContent={isExpanded ? "flex-start" : "center"}
      gap={2.5}
      px={isExpanded ? 2.5 : 0}
      borderRadius="md"
      bg={isActive ? activeBg : "transparent"}
      color={isActive ? "ink.800" : "ink.700"}
      fontWeight={isActive ? "600" : "500"}
      aria-current={isActive ? "page" : undefined}
      aria-label={isExpanded ? undefined : item.label}
      onClick={(e) => onNavigate(e, item.path, item.requiresAuth ?? false, item.id)}
      _hover={{
        bg: isActive ? activeBg : hoverBgColor,
      }}
      _active={{
        bg: isActive ? activeBg : "ink.100",
      }}
      _focus={focusReset}
      _focusVisible={focusVisible}
      _before={{
        content: '""',
        position: "absolute",
        left: 0,
        top: "7px",
        bottom: "7px",
        width: "2px",
        borderRadius: "full",
        bg: isActive ? "blue.600" : "transparent",
      }}
    >
      <Icon
        as={item.icon}
        boxSize={4}
        color={isActive ? "blue.600" : inactiveIconColor}
        flexShrink={0}
      />
      {isExpanded ? (
        <Text fontSize="sm" color="inherit" fontWeight="inherit" noOfLines={1} textAlign="left">
          {item.label}
        </Text>
      ) : null}
    </Button>
  );

  if (isExpanded) return button;

  return (
    <Tooltip label={item.label} placement="right" openDelay={200} hasArrow>
      {button}
    </Tooltip>
  );
};

interface NavSectionGroupProps {
  section: NavSection;
  isFirst: boolean;
  isExpanded: boolean;
  borderColor: string;
  onNavigate: NavigateHandler;
}

const NavSectionGroup: React.FC<Readonly<NavSectionGroupProps>> = ({
  section,
  isFirst,
  isExpanded,
  borderColor,
  onNavigate,
}) => {
  // A section without a label is a standalone item (e.g. Playground):
  // no header, set apart from the groups above by a divider.
  const standalone = !section.label;
  const hasDivider = standalone && !isFirst;
  return (
    <VStack
      spacing={1}
      w="full"
      align="stretch"
      pt={isFirst ? 0 : 2}
      borderTop={hasDivider ? "1px" : undefined}
      borderColor={borderColor}
      mt={hasDivider ? 1 : 0}
    >
      {isExpanded && !standalone ? (
        <Text
          px={2.5}
          pt={1}
          pb={1}
          fontSize="xs"
          fontWeight="600"
          color="ink.400"
          textTransform="uppercase"
          letterSpacing="0.08em"
        >
          {section.label}
        </Text>
      ) : null}
      {section.items.map((item) => (
        <NavButton key={item.id} item={item} isExpanded={isExpanded} onNavigate={onNavigate} />
      ))}
    </VStack>
  );
};

interface HarnessToggleProps {
  harnessOn: boolean;
  isExpanded: boolean;
  borderColor: string;
  onToggle: () => void;
}

const HarnessToggle: React.FC<Readonly<HarnessToggleProps>> = ({ harnessOn, isExpanded, borderColor, onToggle }) => {
  const inactiveIconColor = useColorModeValue("ink.500", "gray.300");
  const label = harnessOn ? "Turn off Harness" : "Turn on Harness";
  return (
    <Box px={2} py={2} borderBottom="1px" borderColor={borderColor} flexShrink={0}>
      <Tooltip label={label} placement="right" openDelay={200} hasArrow>
        <Button
          variant="ghost"
          size="sm"
          h="9"
          minH="9"
          w="full"
          justifyContent={isExpanded ? "flex-start" : "center"}
          gap={2.5}
          px={isExpanded ? 2.5 : 0}
          borderRadius="md"
          onClick={onToggle}
          role="switch"
          aria-checked={harnessOn}
          aria-label={label}
          color="ink.600"
          fontWeight="500"
          _hover={{ bg: "ink.50" }}
          _focus={focusReset}
          _focusVisible={focusVisible}
        >
          <Icon
            as={harnessOn ? MdOutlineVisibility : MdOutlineVisibilityOff}
            boxSize={4}
            color={inactiveIconColor}
            flexShrink={0}
          />
          {isExpanded ? (
            <>
              <Text fontSize="sm" color="inherit" fontWeight="inherit" noOfLines={1} flex="1" textAlign="left">
                Harness
              </Text>
              {/* Shows the state only; the whole row is the switch. */}
              <Switch size="sm" isChecked={harnessOn} isReadOnly pointerEvents="none" aria-hidden tabIndex={-1} />
            </>
          ) : null}
        </Button>
      </Tooltip>
    </Box>
  );
};

interface PinToggleProps {
  pinned: boolean;
  isExpanded: boolean;
  borderColor: string;
  onToggle: () => void;
}

const PinToggle: React.FC<Readonly<PinToggleProps>> = ({ pinned, isExpanded, borderColor, onToggle }) => {
  const inactiveIconColor = useColorModeValue("ink.500", "gray.300");
  const label = pinned ? "Collapse menu" : "Keep menu open";
  return (
    <Box px={2} py={2} borderTop="1px" borderColor={borderColor}>
      <Tooltip
        label={label}
        placement="right"
        openDelay={200}
        hasArrow
      >
        <Button
          variant="ghost"
          size="sm"
          h="9"
          minH="9"
          w="full"
          justifyContent={isExpanded ? "flex-start" : "center"}
          gap={2.5}
          px={isExpanded ? 2.5 : 0}
          borderRadius="md"
          onClick={onToggle}
          aria-pressed={pinned}
          aria-label={label}
          color={pinned ? "ink.800" : "ink.600"}
          bg={pinned ? "ink.50" : "transparent"}
          fontWeight="500"
          _hover={{ bg: "ink.50" }}
          _focus={focusReset}
          _focusVisible={focusVisible}
        >
          <Icon
            as={MdPushPin}
            boxSize={4}
            color={inactiveIconColor}
            flexShrink={0}
            transform={pinned ? undefined : "rotate(45deg)"}
          />
          {isExpanded ? (
            <Text fontSize="sm" color="inherit" fontWeight="inherit" noOfLines={1}>
              {pinned ? "Menu pinned" : "Keep open"}
            </Text>
          ) : null}
        </Button>
      </Tooltip>
    </Box>
  );
};

interface SidebarProps {
  pinned: boolean;
  onTogglePin: () => void;
}

const Sidebar: React.FC<SidebarProps> = ({ pinned, onTogglePin }) => {
  const router = useRouter();
  const { isLoading, user, isAuthenticated } = useAuth();
  const { checkSessionExpiry } = useSessionExpiry();
  const [isHovered, setIsHovered] = useState(false);
  const { harnessOn, toggleHarness } = useSidebarHarness();

  const isExpanded = pinned || isHovered;

  const tenantId = getTenantIdFromToken();

  const allNavSections = useMemo(
    () => getNavSections({ isAuthenticated, tenantId, roles: user?.roles, permissions: user?.permissions }),
    [isAuthenticated, tenantId, user?.roles, user?.permissions],
  );
  // The switch is offered only to users who can see the Harness section; for
  // anyone else the menu is unchanged.
  const hasHarness = allNavSections.some((s) => s.id === HARNESS_SECTION_ID);
  // Harness on: only the Harness section. Off (default): every section but Harness.
  const navSections = hasHarness
    ? allNavSections.filter((s) => (s.id === HARNESS_SECTION_ID) === harnessOn)
    : allNavSections;

  const goHome = useCallback(() => {
    router.push(getHomePath(user?.roles));
  }, [router, user?.roles]);

  const onTopNavClick = useCallback(
    (e: React.MouseEvent, path: string, requiresAuth: boolean, itemId: string) => {
      e.preventDefault();
      if (isLoading) return;
      if (requiresAuth && !checkSessionExpiry()) return;
      if (itemId === TABS.usageDashboard) {
        router.push(getUsageDashboardOverviewPath());
        return;
      }
      router.push(path);
    },
    [checkSessionExpiry, isLoading, router],
  );

  const bgColor = useColorModeValue("white", "dark.100");
  const borderColor = useColorModeValue("ink.200", "gray.700");
  const overlaying = isHovered && !pinned;

  return (
    <Box
      position="fixed"
      left={0}
      top={0}
      minH="100vh"
      h="100%"
      w={isExpanded ? SIDEBAR_EXPANDED_WIDTH : SIDEBAR_COLLAPSED_WIDTH}
      bg={bgColor}
      zIndex={60}
      transition="width 0.2s ease"
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => setIsHovered(false)}
      borderRight="1px"
      borderColor={borderColor}
      boxShadow={overlaying ? "sm" : "none"}
      sx={{
        minHeight: "100svh",
        height: "100svh",
      }}
    >
      <VStack spacing={0} h="full" align="stretch">
        <Flex
          as="button"
          type="button"
          aria-label="Home"
          h="3.5rem"
          align="center"
          justify="center"
          flexShrink={0}
          borderBottom="1px"
          borderColor={borderColor}
          cursor="pointer"
          onClick={goHome}
          _hover={{ bg: "ink.50" }}
          _focus={focusReset}
          _focusVisible={focusVisible}
          px={3}
        >
          <AdopterLogo
            boxSize={isExpanded ? 10 : 8}
            transition="all 0.2s ease"
          />
        </Flex>

        {hasHarness ? (
          <HarnessToggle
            harnessOn={harnessOn}
            isExpanded={isExpanded}
            borderColor={borderColor}
            onToggle={toggleHarness}
          />
        ) : null}

        <VStack
          spacing={2}
          p={2}
          overflowY="auto"
          overflowX="hidden"
          flex="1"
          minH={0}
          align="stretch"
        >
          {navSections.map((section, index) => (
            <NavSectionGroup
              key={section.id}
              section={section}
              isFirst={index === 0}
              isExpanded={isExpanded}
              borderColor={borderColor}
              onNavigate={onTopNavClick}
            />
          ))}
        </VStack>

        <PinToggle pinned={pinned} isExpanded={isExpanded} borderColor={borderColor} onToggle={onTogglePin} />
      </VStack>
    </Box>
  );
};

export default Sidebar;
