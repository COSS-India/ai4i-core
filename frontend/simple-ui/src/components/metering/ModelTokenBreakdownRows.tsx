import { Box, Flex, Td, Text, Tooltip, Tr } from "@chakra-ui/react";
import React from "react";
import { METERING } from "../../config/meteringConstants";
import type { MeteringTokenShare, ModelConsumptionRow } from "../../types/metering";
import { formatModelNativeUnits, formatPercent } from "../../utils/meteringFormatters";
import { sortHeaderTrailingWidthPx } from "../common/TableControls";
import { TokenShareBar } from "./UsageSpendCells";

/** Cached input is omitted when it is zero; the API already drops it, this keeps the rule local. */
function visibleShares(shares: MeteringTokenShare[] | null | undefined): MeteringTokenShare[] {
  return (shares ?? []).filter((share) => share.key !== "cached_input" || share.units > 0);
}

const childTd = { borderColor: "gray.100", py: 2 } as const;
/** Same inset as the parent row's numeric cells, so values end under the header text. */
const VALUE_INSET = `${sortHeaderTrailingWidthPx(true)}px`;
/** Equal-width digits so units and shares line up down the rows. */
const TABULAR_NUMS = { fontVariantNumeric: "tabular-nums" } as const;

/**
 * LLM token breakdown under a Model drill-down row: one row per token
 * category, in the API's order. There is no Total row: the parent row's
 * Total Native Units already shows it. Column layout mirrors the parent table
 * (7 columns): the label spans Task Type → Total Requests, and the units, with
 * their share of the row's native units (% beside, bar below), sit under Total Native Units.
 * Successful and Failed stay empty: a share there reads as a success or failure rate.
 */
export function ModelTokenBreakdownRows({ row }: Readonly<{ row: ModelConsumptionRow }>) {
  const shares = visibleShares(row.native_breakdown);
  return (
    <>
      {shares.map((share) => (
        <Tr key={share.key} bg="gray.50">
          <Td pl={12} colSpan={4} {...childTd}>
            <Text fontSize="sm" color="gray.700">
              {share.label}
            </Text>
          </Td>
          <Td {...childTd} />
          <Td {...childTd} />
          <Td textAlign="right" whiteSpace="nowrap" {...childTd} sx={TABULAR_NUMS}>
            <Box pr={VALUE_INSET}>
              <Flex justify="space-between" align="baseline" gap={1} mb={1}>
                <Tooltip
                  label={`${formatPercent(share.percentage)} ${METERING.SECTIONS.MODEL.TOKEN_SHARE_SUFFIX}`}
                  hasArrow
                  openDelay={150}
                >
                  <Text as="span" fontSize="xs" color="gray.500">
                    {formatPercent(share.percentage)}
                  </Text>
                </Tooltip>
                <Text as="span" fontSize="sm" color="gray.600">
                  {formatModelNativeUnits(share.units)}
                </Text>
              </Flex>
              <TokenShareBar pct={share.percentage} />
            </Box>
          </Td>
        </Tr>
      ))}
    </>
  );
}
