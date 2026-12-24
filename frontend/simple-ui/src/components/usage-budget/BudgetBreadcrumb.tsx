import { Button, Flex, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";

const { COPY } = USAGE_BUDGET;

export interface BudgetCrumb {
  label: string;
  /** Omitted for the current page. */
  onClick?: () => void;
}

/** "‹ Back   Budget / Institution B / Kisan Sahayak" above a drill-down. */
const BudgetBreadcrumb: React.FC<{ crumbs: BudgetCrumb[]; onBack: () => void }> = ({ crumbs, onBack }) => (
  <Flex as="nav" aria-label={COPY.BREADCRUMB_LABEL} align="center" gap={2} wrap="wrap" fontSize="sm">
    <Button size="sm" variant="outline" bg="surface" onClick={onBack} mr={2}>
      {COPY.BACK}
    </Button>
    {crumbs.map((crumb, i) => (
      <React.Fragment key={`${crumb.label}-${i}`}>
        {i > 0 ? (
          <Text as="span" color="neutral.400" aria-hidden>
            /
          </Text>
        ) : null}
        {crumb.onClick ? (
          <Button variant="link" size="sm" colorScheme="blue" fontWeight="medium" onClick={crumb.onClick}>
            {crumb.label}
          </Button>
        ) : (
          <Text as="span" fontWeight="semibold" color="neutral.800" aria-current="page">
            {crumb.label}
          </Text>
        )}
      </React.Fragment>
    ))}
  </Flex>
);

export default BudgetBreadcrumb;
