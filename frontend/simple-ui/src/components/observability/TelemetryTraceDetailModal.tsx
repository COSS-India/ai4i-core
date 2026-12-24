import {
  Alert,
  AlertDescription,
  AlertIcon,
  Badge,
  Box,
  Code,
  HStack,
  SimpleGrid,
  Text,
  VStack,
} from "@chakra-ui/react";
import React, { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import StandardModal from "../common/StandardModal";
import DataTable, { type DataTableColumn } from "../common/table";
import { sortHeaderTrailingWidthPx } from "../common/TableControls";
import { getTelemetryTraceById } from "../../services/observabilityService";
import { INSTITUTION } from "../../config/constants";
import { isFallbackSpan, toDisplayAttributes } from "../../utils/spanAttributes";
import type { TelemetrySpan } from "../../types/observability";

export type TelemetryTraceDetailModalProps = {
  traceId: string | null;
  isOpen: boolean;
  onClose: () => void;
  /**
   * Maps a tenant ID to its institution name. The trace API returns only the
   * ID; the Logs page owns the tenants list, so it passes its lookup in.
   * Without one, the ID is shown as is.
   */
  resolveTenantName?: (tenantId: string | null | undefined) => string;
};

function formatTimestamp(value: string): string {
  try {
    return new Date(value).toLocaleString();
  } catch {
    return value;
  }
}

function spanStatusColor(span: TelemetrySpan): string {
  const status = String(span.attributes?.status ?? "").toLowerCase();
  if (status === "success" || status === "ok") return "green";
  if (status === "fail" || status === "error" || status === "failure") return "red";
  return "gray";
}

const FALLBACK_ROW_BG = "orange.50";

/*
 * The span table is fixed-layout and fills the modal. Shares that add up to
 * 100% keep the same proportions at every modal width (pixel widths would be
 * stretched to fill anyway). Below SPAN_TABLE_MIN_WIDTH the table scrolls
 * rather than squeezing the duration header and timestamps; long span names
 * truncate with an ellipsis.
 */
const SPAN_COLUMN_WIDTHS = {
  span: "44%",
  timestamp: "20%",
  duration: "16%",
  status: "20%",
} as const;
const SPAN_TABLE_MIN_WIDTH = "960px";

function FallbackBadge() {
  return (
    <Badge colorScheme="orange" variant="solid" fontSize="2xs">
      Fallback
    </Badge>
  );
}

function formatAttributes(attrs: Record<string, unknown>): string {
  try {
    return JSON.stringify(toDisplayAttributes(attrs), null, 2);
  } catch {
    return String(attrs);
  }
}

function spanDurationMs(span: TelemetrySpan): number {
  const raw = span.attributes?.total_time_ms;
  return raw != null ? Number(raw) : -1;
}

const TelemetryTraceDetailModal: React.FC<TelemetryTraceDetailModalProps> = ({
  traceId,
  isOpen,
  onClose,
  resolveTenantName,
}) => {
  const { data, isLoading, error } = useQuery({
    queryKey: ["telemetry-trace-detail", traceId],
    queryFn: () => getTelemetryTraceById(traceId!),
    enabled: isOpen && !!traceId,
    staleTime: 60 * 1000,
  });

  const columns = useMemo<DataTableColumn<TelemetrySpan>[]>(
    () => [
      {
        id: "span",
        header: "Span",
        width: SPAN_COLUMN_WIDTHS.span,
        sortable: true,
        sortAccessor: (span) => span.name ?? "",
        cell: (span) => (
          <>
            <HStack spacing={2}>
              <Text fontWeight="medium" fontSize="sm">
                {span.name}
              </Text>
              {isFallbackSpan(span.attributes) ? <FallbackBadge /> : null}
            </HStack>
            {span.context?.span_id ? (
              <Text fontSize="xs" color="neutral.500" fontFamily="mono">
                {span.context.span_id}
              </Text>
            ) : null}
          </>
        ),
      },
      {
        id: "timestamp",
        header: "Timestamp",
        width: SPAN_COLUMN_WIDTHS.timestamp,
        sortable: true,
        sortAccessor: (span) =>
          span.timestamp ? new Date(span.timestamp).getTime() : 0,
        cell: (span) => (
          <Text fontSize="sm" color="neutral.600">
            {span.timestamp ? formatTimestamp(span.timestamp) : "—"}
          </Text>
        ),
      },
      {
        id: "duration",
        header: "Duration (ms)",
        width: SPAN_COLUMN_WIDTHS.duration,
        sortable: true,
        align: "right",
        sortAccessor: (span) => spanDurationMs(span),
        cell: (span) => {
          const ms = span.attributes?.total_time_ms;
          return (
            // Values end under the header text, not under its sort icon.
            <Text
              fontSize="sm"
              pr={`${sortHeaderTrailingWidthPx(false)}px`}
              sx={{ fontVariantNumeric: "tabular-nums" }}
            >
              {ms != null
                ? Number(ms).toLocaleString(undefined, {
                    maximumFractionDigits: 2,
                  })
                : "—"}
            </Text>
          );
        },
      },
      {
        id: "status",
        header: "Status",
        width: SPAN_COLUMN_WIDTHS.status,
        sortable: true,
        sortAccessor: (span) => String(span.attributes?.status ?? ""),
        cell: (span) =>
          span.attributes?.status != null ? (
            <Badge colorScheme={spanStatusColor(span)} fontSize="xs">
              {String(span.attributes.status)}
            </Badge>
          ) : (
            <Text color="neutral.400" fontSize="sm">
              —
            </Text>
          ),
      },
    ],
    [],
  );

  return (
    <StandardModal
      isOpen={isOpen}
      onClose={onClose}
      title="Trace details"
      size="6xl"
      bodyProps={{ maxH: "80vh", overflowY: "auto" }}
    >
      {error ? (
        <Alert status="error" borderRadius="md">
          <AlertIcon />
          <AlertDescription>
            {(error as Error).message || "Failed to load trace"}
          </AlertDescription>
        </Alert>
      ) : null}
      {!error && (data || isLoading) ? (
        <VStack align="stretch" spacing={5}>
          {!isLoading && data ? (
            <>
              <Box>
                <Text fontSize="xs" color="neutral.500" fontWeight="medium" mb={1}>
                  Trace ID
                </Text>
                <Code
                  fontSize="sm"
                  p={2}
                  borderRadius="md"
                  display="block"
                  whiteSpace="pre-wrap"
                >
                  {data.trace_id}
                </Code>
              </Box>

              <SimpleGrid columns={{ base: 1, md: 2, lg: 3 }} spacing={4}>
                <MetaField label="Service" value={data.service || "—"} />
                <MetaField
                  label={INSTITUTION}
                  value={
                    data.tenant_id
                      ? (resolveTenantName?.(data.tenant_id) ?? data.tenant_id)
                      : "—"
                  }
                />
                <MetaField label="Environment" value={data.environment || "—"} />
                <MetaField label="Version" value={data.service_version || "—"} />
                <MetaField label="Hostname" value={data.hostname || "—"} />
                <MetaField label="Spans" value={String(data.spans.length)} />
              </SimpleGrid>
            </>
          ) : null}

          <DataTable
            columns={columns}
            rows={data?.spans ?? []}
            rowKey={(span) => span.context?.span_id ?? span.name}
            rowBg={(span) =>
              isFallbackSpan(span.attributes) ? FALLBACK_ROW_BG : undefined
            }
            defaultSortKey="timestamp"
            defaultSortDirection="asc"
            isLoading={isLoading}
            isEmpty={!isLoading && (data?.spans.length ?? 0) === 0}
            emptyMessage="No spans in this trace."
            asyncStateHeight="160px"
            borderRadius="md"
            theadBg="neutral.50"
            cellPy={2}
            containerMt={0}
            tableMinWidth={SPAN_TABLE_MIN_WIDTH}
            scrollX
          />

          {!isLoading && data ? (
            <VStack align="stretch" spacing={3}>
              <Text fontSize="sm" fontWeight="semibold" color="neutral.700">
                Span attributes
              </Text>
              {data.spans.map((span, index) => {
                const fallback = isFallbackSpan(span.attributes);
                return (
                  <Box key={`attrs-${span.context?.span_id ?? index}`}>
                    <HStack spacing={2} mb={1}>
                      <Text fontSize="xs" fontWeight="medium" color="neutral.600">
                        {span.name}
                      </Text>
                      {fallback ? <FallbackBadge /> : null}
                    </HStack>
                    <Code
                      display="block"
                      whiteSpace="pre-wrap"
                      fontSize="xs"
                      p={3}
                      borderRadius="md"
                      bg={fallback ? FALLBACK_ROW_BG : "neutral.50"}
                      borderLeftWidth={fallback ? "4px" : undefined}
                      borderLeftColor={fallback ? "orange.400" : undefined}
                    >
                      {formatAttributes(span.attributes ?? {})}
                    </Code>
                  </Box>
                );
              })}
            </VStack>
          ) : null}
        </VStack>
      ) : null}
    </StandardModal>
  );
};

function MetaField({ label, value }: { label: string; value: string }) {
  return (
    <Box>
      <Text fontSize="xs" color="neutral.500" fontWeight="medium" mb={0.5}>
        {label}
      </Text>
      <Text fontSize="sm" color="neutral.800">
        {value}
      </Text>
    </Box>
  );
}

export default TelemetryTraceDetailModal;
