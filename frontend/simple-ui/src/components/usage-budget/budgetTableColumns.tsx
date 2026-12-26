import { Badge, Box, Button, HStack, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET, type BudgetLevelCopy } from "../../config/usageBudgetConstants";
import type { BudgetLevel, LineTierSpend } from "../../types/usageBudget";
import type { BudgetRow } from "../../utils/usageBudgetModel";
import type { DataTableColumn } from "../common/table";
import { Amount, NUM, StatusUtilisationCell, UsedRemainingCell } from "./BudgetPrimitives";

const { COPY } = USAGE_BUDGET;

/** A table row: a budget line, or one tier of an expanded institution. */
export type BudgetTableRow =
  | { kind: "line"; key: string; row: BudgetRow }
  | { kind: "tier"; key: string; tier: LineTierSpend; isCurrent: boolean; parent: BudgetRow };

export interface BudgetColumnOptions {
  level: BudgetLevel;
  copy: BudgetLevelCopy;
  isRowClickable: boolean;
  expanded: ReadonlySet<string>;
  onToggleTiers: (key: string) => void;
}

const lineOf = (r: BudgetTableRow): BudgetRow | null => (r.kind === "line" ? r.row : null);

const PeriodSpendCell: React.FC<{ value: number }> = ({ value }) => (
  <Amount value={value} fontSize="sm" color="neutral.800" />
);

const AllocatedCell: React.FC<{ row: BudgetRow }> = ({ row }) => (
  <Amount value={row.utilisation.allocated} fontSize="sm" fontWeight="semibold" color="neutral.800" />
);

function nameColumn({ level, copy, isRowClickable }: BudgetColumnOptions): DataTableColumn<BudgetTableRow> {
  return {
    id: "name",
    header: copy.line,
    sortable: true,
    width: level === "application" ? "24%" : "28%",
    cell: (r) => {
      const row = lineOf(r);
      if (!row) return null;
      const { line } = row;
      if (line.kind === "apiKey") {
        return (
          <Box>
            <HStack spacing={2}>
              <Text fontSize="sm" fontWeight="medium" color="neutral.800">
                {line.name}
              </Text>
              {line.isActive ? null : (
                <Badge colorScheme="gray" fontSize="10px" textTransform="none">
                  {COPY.KEY_INACTIVE}
                </Badge>
              )}
            </HStack>
            <Text fontSize="xs" color="neutral.500" sx={NUM}>
              {line.maskedKey}
            </Text>
          </Box>
        );
      }
      return (
        <Text fontSize="sm" fontWeight="semibold" color={isRowClickable ? "blue.700" : "neutral.800"}>
          {line.name}
        </Text>
      );
    },
  };
}

function tierColumn({ expanded, onToggleTiers }: BudgetColumnOptions): DataTableColumn<BudgetTableRow> {
  return {
    id: "tier",
    header: COPY.COL_TIER,
    sortable: true,
    width: "16%",
    cell: (r) => {
      if (r.kind === "tier") {
        return (
          <HStack spacing={2}>
            <Text fontSize="sm" color="neutral.700">
              {r.tier.tierName}
            </Text>
            {r.isCurrent ? (
              <Badge colorScheme="green" variant="outline" fontSize="10px" textTransform="none">
                {COPY.CURRENT_TIER}
              </Badge>
            ) : null}
          </HStack>
        );
      }
      const { line, tiers } = r.row;
      const tierName = line.kind === "institution" ? line.tier?.name : null;
      const isOpen = expanded.has(r.key);
      return (
        <HStack spacing={2} wrap="wrap">
          <Text fontSize="sm" color="neutral.700">
            {tierName ?? "—"}
          </Text>
          {tiers.length > 1 ? (
            <Button
              size="xs"
              variant="ghost"
              colorScheme="blue"
              aria-expanded={isOpen}
              aria-label={COPY.TIERS_TOGGLE_LABEL(line.name)}
              onClick={(e) => {
                e.stopPropagation();
                onToggleTiers(r.key);
              }}
            >
              {COPY.TIERS_IN_PERIOD(tiers.length)} {isOpen ? "▴" : "▾"}
            </Button>
          ) : null}
        </HStack>
      );
    },
  };
}

const allocatedColumn = (header: string): DataTableColumn<BudgetTableRow> => ({
  id: "allocated",
  header,
  sortable: true,
  align: "right",
  width: "14%",
  cell: (r) => (r.kind === "line" ? <AllocatedCell row={r.row} /> : null),
});

const periodSpendColumn: DataTableColumn<BudgetTableRow> = {
  id: "periodSpend",
  header: COPY.COL_PERIOD_SPEND,
  tip: COPY.COL_PERIOD_SPEND_TIP,
  sortable: true,
  align: "right",
  width: "14%",
  cell: (r) =>
    r.kind === "tier" ? (
      <Amount value={r.tier.spend} fontSize="sm" color="neutral.700" />
    ) : (
      <PeriodSpendCell value={r.row.periodSpend} />
    ),
};

/**
 * Institutions and applications: name, (tier), allocated, one used/remaining
 * bar cell, spend in period. API Keys: the statement layout the design uses
 * for the drill-down — spent and remaining as their own columns, plus status.
 */
export function buildBudgetColumns(options: BudgetColumnOptions): DataTableColumn<BudgetTableRow>[] {
  if (options.level === "application") {
    return [
      nameColumn(options),
      allocatedColumn(COPY.COL_ALLOCATED_BUDGET),
      {
        id: "spent",
        header: COPY.COL_SPENT,
        sortable: true,
        align: "right",
        width: "13%",
        cell: (r) => (r.kind === "line" ? <Amount value={r.row.utilisation.spent} fontSize="sm" color="neutral.800" /> : null),
      },
      {
        id: "remaining",
        header: COPY.COL_REMAINING,
        sortable: true,
        align: "right",
        width: "13%",
        cell: (r) => (r.kind === "line" ? <Amount value={r.row.utilisation.remaining} fontSize="sm" color="neutral.800" /> : null),
      },
      {
        id: "util",
        header: COPY.COL_STATUS,
        sortable: true,
        width: "22%",
        cell: (r) => (r.kind === "line" ? <StatusUtilisationCell utilisation={r.row.utilisation} /> : null),
      },
      periodSpendColumn,
    ];
  }
  return [
    nameColumn(options),
    ...(options.level === "platform" ? [tierColumn(options)] : []),
    allocatedColumn(COPY.COL_ALLOCATED),
    {
      id: "util",
      header: COPY.COL_USED_REMAINING,
      sortable: true,
      width: options.level === "platform" ? "28%" : "34%",
      cell: (r) => (r.kind === "line" ? <UsedRemainingCell utilisation={r.row.utilisation} /> : null),
    },
    periodSpendColumn,
  ];
}
