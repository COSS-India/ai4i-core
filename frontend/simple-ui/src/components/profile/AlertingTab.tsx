import React, { useRef, useEffect, useState } from "react";
import {
  Box,
  Button,
  Card,
  CardBody,
  CardHeader,
  FormControl,
  FormErrorMessage,
  FormLabel,
  Heading,
  Input,
  Textarea,
  HStack,
  Text,
  VStack,
  Select,
  SimpleGrid,
  Badge,
  Drawer,
  DrawerOverlay,
  DrawerContent,
  DrawerCloseButton,
  DrawerHeader,
  DrawerBody,
  DrawerFooter,
  AlertDialog,
  AlertDialogBody,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogContent,
  AlertDialogOverlay,
  Tabs,
  TabList,
  TabPanels,
  Tab,
  TabPanel,
  IconButton,
  Switch,
  Tag,
  TagLabel,
  TagCloseButton,
  Wrap,
  WrapItem,
  Checkbox,
  NumberInput,
  NumberInputField,
  NumberInputStepper,
  NumberIncrementStepper,
  NumberDecrementStepper,
  Divider,
  Tooltip,
  Menu,
  MenuButton,
  MenuList,
  MenuItem,
  MenuDivider,
  Radio,
  RadioGroup,
  Stack,
} from "@chakra-ui/react";
import {
  AddIcon,
  DeleteIcon,
  EditIcon,
  LockIcon,
} from "@chakra-ui/icons";
import { INSTITUTION, isTenantStatus, TENANT } from "../../config/constants";
import { useTenantsList } from "../../hooks/useTenantsList";
import type { NotificationReceiver } from "../../types/alerting";
import { useAlertDefinitions } from "./hooks/useAlertDefinitions";
import { useNotificationReceivers } from "./hooks/useNotificationReceivers";
import { useRoutingRules } from "./hooks/useRoutingRules";
import { useAlertHistory } from "./hooks/useAlertHistory";
import {
  CATEGORIES,
  SEVERITIES,
  URGENCIES,
  RBAC_ROLES,
  SUB_CATEGORIES_BY_CATEGORY,
  SIGNALS_BY_SUB_CATEGORY,
  SIGNAL_METRICS_BY_SIGNAL,
  TARGET_SERVICES,
  CONDITION_OPERATORS,
  LATENCY_THRESHOLD_UNITS,
  PERCENTAGE_UNIT,
} from "../../types/alerting";
import DataTable, {
  useAdminTableSurface,
  DEFAULT_PAGE_SIZE_OPTIONS,
  createActionsColumn,
  type DataTableColumn,
} from "../common/table";
import { useDeferredColumnSort } from "../../utils/tableSort";
import type { AlertDefinition, AlertHistoryItem } from "../../types/alerting";
import StandardModal from "../common/StandardModal";
import FieldLabel from "../common/FieldLabel";
import { FIELD_HINTS } from "../../config/fieldHints";

const EVAL_INTERVALS = ["30s", "1m", "5m"] as const;
const FOR_DURATIONS = ["1m", "2m", "5m", "10m"] as const;

/** Allowed "For Duration" options per "Evaluation Interval" (for_duration should be >= eval interval). */
const FOR_DURATION_BY_EVAL_INTERVAL: Record<string, readonly string[]> = {
  "30s": ["1m", "2m", "5m"],
  "1m": ["2m", "5m", "10m"],
  "5m": ["5m", "10m"],
};

function getAllowedForDurations(evalInterval: string | null | undefined): string[] {
  const key = evalInterval ?? "30s";
  return [...(FOR_DURATION_BY_EVAL_INTERVAL[key] ?? FOR_DURATION_BY_EVAL_INTERVAL["30s"])];
}

function expandServices(raw: string[]): string[] {
  return raw.includes("all") ? TARGET_SERVICES.map((t) => t.value) : raw;
}

function normalizeServiceValue(raw: string): string {
  const v0 = String(raw ?? "").trim().toLowerCase();
  if (!v0) return v0;
  let v = v0.replaceAll(/_+/g, "-").replaceAll(/\/+/g, "-");
  if (v.endsWith("-service")) v = v.slice(0, -"-service".length);
  if (v === "audio-lang-detection") v = "audio-language-detection";
  return v;
}

function extractServicesFromPromql(expr: string | null | undefined): string[] {
  const text = String(expr ?? "");
  if (!text) return [];
  const out: string[] = [];
  const re = /service\s*=\s*"([^"]+)"/g;
  let match: RegExpExecArray | null = re.exec(text);
  while (match) {
    if (match[1]) out.push(match[1]);
    match = re.exec(text);
  }
  return out;
}

/** Visible mandatory-field marker used with `FormControl isRequired`. */
const FORM_REQUIRED_ASTERISK = (
  <Text as="span" color="red.500" ml={1} aria-hidden>
    *
  </Text>
);

const ALERT_TYPES_BY_CATEGORY: Record<string, { value: string; label: string }[]> = {
  application: [
    { value: "latency", label: "Latency" },
    { value: "error_rate", label: "Error Rate" },
  ],
  infrastructure: [
    { value: "CPU", label: "CPU" },
    { value: "Memory", label: "Memory" },
    { value: "Disk", label: "Disk" },
  ],
};

function OptionSelector({
  options,
  value,
  onChange,
}: {
  options: readonly string[];
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <HStack spacing={2}>
      {options.map((opt) => {
        const isActive = value === opt;
        return (
          <Box
            key={opt}
            as="button"
            type="button"
            flex="1"
            py={2}
            px={3}
            fontSize="sm"
            fontWeight="semibold"
            textAlign="center"
            cursor="pointer"
            borderRadius="lg"
            borderWidth="2px"
            borderColor={isActive ? "ink.900" : "ink.200"}
            bg={isActive ? "ink.900" : "surface"}
            color={isActive ? "surface" : "ink.500"}
            _hover={{ bg: isActive ? "ink.800" : "ink.50", borderColor: isActive ? "ink.800" : "ink.300" }}
            transition="all 0.15s"
            onClick={() => onChange(opt)}
            textTransform="capitalize"
          >
            {opt}
          </Box>
        );
      })}
    </HStack>
  );
}

export interface AlertingTabProps {
  isActive?: boolean;
}

export default function AlertingTab({ isActive = false }: AlertingTabProps) {
  const { cardBg, borderColor: cardBorder } = useAdminTableSurface();
  const [subTabIndex, setSubTabIndex] = useState(0);
  const [createRuleDef, setCreateRuleDef] = useState("");

  // Create Routing Rule — extended form state
  const [createRuleScope, setCreateRuleScope] = useState<"" | "global" | "specific_tenant">("");
  const [createRuleTenant, setCreateRuleTenant] = useState("");
  const [createRuleErrors, setCreateRuleErrors] = useState<Record<string, string>>({});
  const tenantsQuery = useTenantsList({ enabled: isActive });
  const tenants = (tenantsQuery.data?.tenants ?? []).filter((t) =>
    isTenantStatus(t.status, TENANT.STATUS.ACTIVE)
  );
  const isLoadingTenants = tenantsQuery.isLoading;

  // Edit Routing Rule — extended form state (UI-only fields not in update API)
  const [editRuleCategory, setEditRuleCategory] = useState("");
  const [editRuleSeverity, setEditRuleSeverity] = useState("");
  const [editRuleDef, setEditRuleDef] = useState("");
  const [editRuleScope, setEditRuleScope] = useState<"global" | "specific_tenant">("global");
  const [editRuleErrors, setEditRuleErrors] = useState<Record<string, string>>({});

  const resetCreateRuleExtras = () => {
    setCreateRuleScope("");
    setCreateRuleTenant("");
    setCreateRuleErrors({});
    setCreateRuleDef("");
  };

  const resetEditRuleExtras = () => {
    setEditRuleCategory("");
    setEditRuleSeverity("");
    setEditRuleDef("");
    setEditRuleScope("global");
    setEditRuleErrors({});
  };

  const initEditRuleExtras = (item: NotificationReceiver) => {
    // Prefer direct category/severity from the receiver (backend may return them)
    const cat = item.category ?? null;
    const sev = item.severity ?? null;

    // Also try to resolve from the linked alert definition (alert_names[0])
    const firstName = item.alert_names?.[0];
    const linkedDef = firstName ? defs.definitions.find((d) => d.name === firstName) : null;

    const resolvedCat = cat ?? linkedDef?.category ?? "";
    setEditRuleCategory(resolvedCat);
    setEditRuleSeverity(sev ?? linkedDef?.severity ?? "");
    setEditRuleDef(linkedDef ? String(linkedDef.id) : "");
    setEditRuleScope(resolvedCat === "infrastructure" ? "global" : item.tenant ? "specific_tenant" : "global");
  };

  const validateAndCreate = async () => {
    const errors: Record<string, string> = {};
    const isInfrastructure = rules.createForm.category === "infrastructure";
    if (!rules.createForm.rule_name.trim()) errors.ruleName = "Rule name is required.";
    if (!rules.createForm.category) errors.category = "Please select a category.";
    if (!rules.createForm.severity) errors.severity = "Please select a severity.";
    if (!isInfrastructure && !createRuleScope) errors.scope = "Please select a scope.";
    if (!isInfrastructure && createRuleScope === "specific_tenant" && !createRuleTenant) {
      errors.tenant = `Please select a target ${INSTITUTION.toLowerCase()}.`;
    }
    setCreateRuleErrors(errors);
    if (Object.keys(errors).length > 0) return;
    const tenantName =
      isInfrastructure
        ? null
        : createRuleScope === "specific_tenant" && createRuleTenant
          ? tenants.find((t) => t.tenant_id === createRuleTenant)?.organisation ?? createRuleTenant
          : null;
    await rules.handleCreate({
      tenant: tenantName,
      // Infra rules are org-wide: tenant null, notify global admins via RBAC ADMIN (no tenant-scoped delivery).
      ...(isInfrastructure ? { tenant: null, rbac_role: "ADMIN" as const, email_to: [] as string[] } : {}),
    });
    resetCreateRuleExtras();
  };

  const defs = useAlertDefinitions();
  const recvs = useNotificationReceivers();
  const rules = useRoutingRules();
  const history = useAlertHistory(isActive && subTabIndex === 2);
  const expandedUpdateServices = (() => {
    // If form state has been initialized (including explicit empty []), always honor it.
    if (defs.updateForm.service !== undefined) {
      const raw = Array.isArray(defs.updateForm.service) ? defs.updateForm.service : [];
      return expandServices(raw).map(normalizeServiceValue).filter(Boolean);
    }
    const fromForm = expandServices(defs.updateForm.service ?? []).map(normalizeServiceValue).filter(Boolean);
    if (fromForm.length > 0) return fromForm;
    const fromItem = (defs.updateItem?.service ?? []).map(normalizeServiceValue).filter(Boolean);
    if (fromItem.length > 0) return fromItem;
    const fromExpr = extractServicesFromPromql(defs.updateItem?.promql_expr).map(normalizeServiceValue).filter(Boolean);
    return fromExpr;
  })();

  const definitionsSortAccessors = React.useMemo(
    () => ({
      name: (d: AlertDefinition) => d.name ?? "",
      sub_category: (d: AlertDefinition) => d.sub_category ?? "",
      created: (d: AlertDefinition) =>
        d.created_at ? new Date(d.created_at).getTime() : 0,
    }),
    [],
  );
  const definitionsSort = useDeferredColumnSort("name", definitionsSortAccessors);

  const receiversSortAccessors = React.useMemo(
    () => ({
      name: (r: NotificationReceiver) => r.receiver_name ?? "",
      recipient: (r: NotificationReceiver) =>
        r.rbac_role
          ? `role:${r.rbac_role}`
          : (r.email_to ?? []).join(", "),
      created: (r: NotificationReceiver) =>
        r.created_at ? new Date(r.created_at).getTime() : 0,
    }),
    [],
  );
  const receiversSort = useDeferredColumnSort("name", receiversSortAccessors);

  const rulesSortAccessors = React.useMemo(
    () => ({
      name: (rule: NotificationReceiver) =>
        (rule.rule_name ?? rule.receiver_name ?? "") as string,
      definitions: (rule: NotificationReceiver) =>
        (rule.alert_names ?? []).join(", "),
      tenant: (rule: NotificationReceiver) => rule.tenant ?? "",
    }),
    [],
  );
  const rulesSort = useDeferredColumnSort("name", rulesSortAccessors);

  const historySortAccessors = React.useMemo(
    () => ({
      name: (row: AlertHistoryItem) => row.alert_name ?? "",
      triggered: (row: AlertHistoryItem) => {
        const t = row.triggered_at ?? row.created_at ?? "";
        return t ? new Date(t).getTime() : 0;
      },
      notified: (row: AlertHistoryItem) => row.notified_display ?? "",
    }),
    [],
  );
  const historySort = useDeferredColumnSort("name", historySortAccessors);
  const [receiversSearchQuery, setReceiversSearchQuery] = useState("");

  const defDeleteRef = useRef<HTMLButtonElement>(null);
  const recvDeleteRef = useRef<HTMLButtonElement>(null);
  const ruleDeleteRef = useRef<HTMLButtonElement>(null);

  // Track the item id we last initialized so we don't overwrite user changes during the same open session
  const editRuleInitRef = useRef<number | null>(null);

  useEffect(() => {
    if (isActive) {
      defs.fetchDefinitions();
      recvs.fetchReceivers();
      rules.fetchRules();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isActive]);

  const sortedDefinitions = React.useMemo(
    () => definitionsSort.apply(defs.filteredDefinitions),
    [defs.filteredDefinitions, definitionsSort],
  );

  const filteredReceiversWithSearch = React.useMemo(() => {
    const q = receiversSearchQuery.trim().toLowerCase();
    if (!q) return recvs.filteredReceivers;
    return recvs.filteredReceivers.filter((r) => {
      const name = (r.receiver_name ?? "").toLowerCase();
      const description = (r.description ?? "").toLowerCase();
      const role = (r.rbac_role ?? "").toLowerCase();
      const emails = (r.email_to ?? []).join(" ").toLowerCase();
      return name.includes(q) || description.includes(q) || role.includes(q) || emails.includes(q);
    });
  }, [recvs.filteredReceivers, receiversSearchQuery]);

  const sortedReceivers = React.useMemo(
    () => receiversSort.apply(filteredReceiversWithSearch),
    [filteredReceiversWithSearch, receiversSort],
  );

  const sortedRules = React.useMemo(
    () => rulesSort.apply(rules.filteredRules),
    [rules.filteredRules, rulesSort],
  );

  const activeAlertDefinitions = React.useMemo(
    () => defs.definitions.filter((d) => d.enabled),
    [defs.definitions]
  );

  const sortedHistoryItems = React.useMemo(
    () => historySort.apply(history.items),
    [history.items, historySort],
  );

  // Re-initialize edit-rule category / severity / linked-def once definitions are available
  // (they may not be loaded yet when the drawer first opens — this effect fires again once they arrive)
  useEffect(() => {
    if (!rules.isUpdateOpen) {
      editRuleInitRef.current = null;
      return;
    }
    if (!rules.updateItem) return;
    // Only initialize once per open session for this item to avoid overwriting user changes
    if (editRuleInitRef.current === rules.updateItem.id) return;
    // Wait until definitions are actually populated
    if (defs.definitions.length === 0) return;

    editRuleInitRef.current = rules.updateItem.id;
    const item = rules.updateItem;
    const cat = item.category ?? null;
    const sev = item.severity ?? null;
    const firstName = item.alert_names?.[0];
    const linkedDef = firstName
      ? (defs.definitions.find((d) => d.name === firstName) ?? null)
      : null;
    const resolvedCat = cat ?? linkedDef?.category ?? "";
    const resolvedSev = sev ?? linkedDef?.severity ?? "";
    setEditRuleCategory(resolvedCat);
    setEditRuleSeverity(resolvedSev);
    setEditRuleDef(linkedDef ? String(linkedDef.id) : "");
    setEditRuleScope(resolvedCat === "infrastructure" ? "global" : item.tenant ? "specific_tenant" : "global");
    // Keep updateForm in sync so the resolved values are included in the save payload
    rules.setUpdateForm((prev) => ({
      ...prev,
      category: resolvedCat || null,
      severity: resolvedSev || null,
      ...(resolvedCat === "infrastructure" ? { tenant: null } : {}),
    }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rules.isUpdateOpen, rules.updateItem, defs.definitions]);

  const severityColor = (s: string) => {
    switch (s) {
      case "critical": return "red";
      case "warning": return "orange";
      case "info": return "blue";
      default: return "gray";
    }
  };
  const categoryColor = (c: string | null | undefined) => {
    if (c === "application") return "orange";
    if (c === "infrastructure") return "purple";
    return "gray";
  };

  const titleCase = (s: string) => s.charAt(0).toUpperCase() + s.slice(1).toLowerCase();

  const alertTypeLabel = (val: string | null | undefined) => {
    if (!val) return "—";
    for (const types of Object.values(ALERT_TYPES_BY_CATEGORY)) {
      const found = types.find((t) => t.value === val);
      if (found) return found.label;
    }
    return val.replaceAll("_", " ").replaceAll(/\b\w/g, (c) => c.toUpperCase());
  };

  const formatThreshold = (d: { threshold_value?: number | null; threshold_unit?: string | null; promql_expr?: string }) => {
    const val = d.threshold_value;
    const unit = (d.threshold_unit || "").trim().toLowerCase();
    if (typeof val === "number" && !Number.isNaN(val)) {
      if (unit === "percentage") return `${val}%`;
      if (unit === "seconds") return `${val} s`;
      if (unit) return `${val} ${(d.threshold_unit || "").trim()}`;
      return String(val);
    }
    return d.promql_expr || "—";
  };

  const definitionColumns: DataTableColumn<AlertDefinition>[] = [
    {
      id: "name",
      header: "Name",
      sortable: true,
      sortAccessor: (d) => d.name ?? "",
      cell: (d) => <Text fontWeight="semibold">{d.name}</Text>,
    },
    {
      id: "category",
      header: "Category",
      cell: (d) => (
        <Badge colorScheme={categoryColor(d.category)} textTransform="capitalize">
          {d.category}
        </Badge>
      ),
    },
    {
      id: "severity",
      header: "Severity",
      cell: (d) => (
        <Badge colorScheme={severityColor(d.severity)} textTransform="capitalize">
          {d.severity}
        </Badge>
      ),
    },
    {
      id: "sub_category",
      header: "Subcategory",
      sortable: true,
      sortAccessor: (d) => d.sub_category ?? "",
      cell: (d) => (
        <Text fontSize="sm">
          {d.sub_category ? titleCase(d.sub_category.replaceAll("_", " ")) : "—"}
        </Text>
      ),
    },
    {
      id: "status",
      header: "Status",
      cell: (d) => (
        <Badge
          colorScheme={d.enabled ? "green" : "gray"}
          variant="subtle"
          fontSize="xs"
          px={2}
          py={0.5}
          borderRadius="full"
        >
          {d.enabled ? "Active" : "Inactive"}
        </Badge>
      ),
    },
    {
      id: "created",
      header: "Created",
      sortable: true,
      sortAccessor: (d) =>
        d.created_at ? new Date(d.created_at).getTime() : 0,
      cell: (d) => <Text fontSize="sm">{new Date(d.created_at).toLocaleDateString()}</Text>,
    },
    createActionsColumn<AlertDefinition>({
      actionCount: 2,
      getActions: (d) => [
        { id: "edit", label: "Edit", icon: <EditIcon />, onClick: () => defs.openUpdate(d) },
        { id: "delete", label: "Delete", icon: <DeleteIcon />, onClick: () => defs.openDelete(d) },
      ],
    }),
  ];

  const receiverColumns: DataTableColumn<NotificationReceiver>[] = [
    {
      id: "name",
      header: "Name",
      sortable: true,
      sortAccessor: (r) => r.receiver_name ?? "",
      cell: (r) => <Text fontWeight="semibold" fontSize="sm">{r.receiver_name}</Text>,
    },
    {
      id: "recipient",
      header: "Recipient",
      sortable: true,
      sortAccessor: (r) =>
        r.rbac_role ? `role:${r.rbac_role}` : (r.email_to ?? []).join(", "),
      cell: (r) =>
        r.rbac_role ? (
          <Badge colorScheme="purple">Role: {r.rbac_role}</Badge>
        ) : r.email_to && r.email_to.length > 0 ? (
          <Wrap spacing={1}>
            {r.email_to.slice(0, 2).map((e) => (
              <WrapItem key={e}>
                <Badge colorScheme="blue" fontSize="xs">{e}</Badge>
              </WrapItem>
            ))}
            {r.email_to.length > 2 && (
              <WrapItem>
                <Badge colorScheme="gray" fontSize="xs">+{r.email_to.length - 2}</Badge>
              </WrapItem>
            )}
          </Wrap>
        ) : (
          <Text fontSize="sm" color="ink.500">—</Text>
        ),
    },
    {
      id: "status",
      header: "Status",
      cell: (r) => <Switch size="sm" colorScheme="green" isChecked={r.enabled} isReadOnly />,
    },
    {
      id: "created",
      header: "Created",
      sortable: true,
      sortAccessor: (r) =>
        r.created_at ? new Date(r.created_at).getTime() : 0,
      cell: (r) => <Text fontSize="sm">{new Date(r.created_at).toLocaleDateString()}</Text>,
    },
    createActionsColumn<NotificationReceiver>({
      actionCount: 2,
      getActions: (r) => [
        { id: "edit", label: "Edit", icon: <EditIcon />, onClick: () => recvs.openUpdate(r) },
        { id: "delete", label: "Delete", icon: <DeleteIcon />, onClick: () => recvs.openDelete(r) },
      ],
    }),
  ];

  const routingRuleColumns: DataTableColumn<NotificationReceiver>[] = [
    {
      id: "name",
      header: "Rule Name",
      sortable: true,
      sortAccessor: (rule) =>
        (rule.rule_name ?? rule.receiver_name ?? "") as string,
      cell: (rule) => <Text fontWeight="semibold">{rule.rule_name ?? rule.receiver_name}</Text>,
    },
    {
      id: "definitions",
      header: "Alert Definitions",
      sortable: true,
      sortAccessor: (rule) => (rule.alert_names ?? []).join(", "),
      cell: (rule) =>
        rule.alert_names && rule.alert_names.length > 0 ? (
          <Text fontSize="sm" color="ink.700">
            {rule.alert_names.slice(0, 2).join(", ")}
            {rule.alert_names.length > 2 ? ` +${rule.alert_names.length - 2}` : ""}
          </Text>
        ) : (
          <Text fontSize="sm" color="ink.500">All</Text>
        ),
    },
    {
      id: "tenant",
      header: INSTITUTION,
      sortable: true,
      sortAccessor: (rule) => rule.tenant ?? "",
      cell: (rule) =>
        rule.tenant ? (
          <Badge colorScheme="purple" variant="subtle" textTransform="none">{rule.tenant}</Badge>
        ) : (
          <Text fontSize="sm" color="ink.500">Global</Text>
        ),
    },
    {
      id: "status",
      header: "Status",
      cell: (rule) => (
        <Badge colorScheme={rule.enabled ? "green" : "gray"} variant="subtle" fontSize="xs" px={2} py={0.5} borderRadius="full">
          {rule.enabled ? "Active" : "Inactive"}
        </Badge>
      ),
    },
    createActionsColumn<NotificationReceiver>({
      actionCount: 2,
      getActions: (rule) => [
        {
          id: "edit",
          label: "Edit",
          icon: <EditIcon />,
          onClick: () => {
            defs.fetchDefinitions();
            resetEditRuleExtras();
            initEditRuleExtras(rule);
            rules.openUpdate(rule);
          },
        },
        { id: "delete", label: "Delete", icon: <DeleteIcon />, onClick: () => rules.openDelete(rule) },
      ],
    }),
  ];

  const historyColumns: DataTableColumn<AlertHistoryItem>[] = [
    {
      id: "name",
      header: "Name",
      sortable: true,
      sortAccessor: (row) => row.alert_name ?? "",
      cell: (row) => (
        <Text fontWeight="semibold" noOfLines={2} title={row.alert_name} maxW="260px">
          {row.alert_name}
        </Text>
      ),
    },
    {
      id: "category",
      header: "Category",
      cell: (row) => (
        <Badge colorScheme={categoryColor(row.category)} textTransform="capitalize">
          {row.category || "—"}
        </Badge>
      ),
    },
    {
      id: "severity",
      header: "Severity",
      cell: (row) => (
        <Badge colorScheme={severityColor(row.severity)} textTransform="capitalize">
          {row.severity || "—"}
        </Badge>
      ),
    },
    {
      id: "triggered",
      header: "Triggered At",
      sortable: true,
      sortAccessor: (row) => {
        const t = row.triggered_at ?? row.created_at ?? "";
        return t ? new Date(t).getTime() : 0;
      },
      cell: (row) => <Text fontSize="sm">{row.triggered_at ?? "—"}</Text>,
    },
    {
      id: "notified",
      header: "Notified",
      sortable: true,
      sortAccessor: (row) => row.notified_display ?? "",
      cell: (row) => (
        <Text fontSize="sm" noOfLines={2} title={row.notified_display ?? undefined} maxW="220px">
          {row.notified_display || "—"}
        </Text>
      ),
    },
    // Row click + chevron open history detail; no separate View action.
  ];

  // ═══════════════════════════════════════════════
  //  ALERT DEFINITIONS SECTION
  // ═══════════════════════════════════════════════
  const renderDefinitionsSection = () => (
    <>
      <Card bg={cardBg} borderColor={cardBorder} borderWidth="1px" boxShadow="none">
        <CardBody>
          <DataTable
            layout="admin"
            items={sortedDefinitions}
            columns={definitionColumns}
            sort={definitionsSort.sort}
            onSortChange={definitionsSort.onSortChange}
            getRowKey={(d) => String(d.id)}
            onRowClick={defs.openView}
            paginate="client"
            pageSizeOptions={DEFAULT_PAGE_SIZE_OPTIONS}
            isLoading={defs.isLoading}
            loadingMessage="Loading alert definitions..."
            emptyMessage="No alert definitions found. Click 'Create Alert Definition' to get started."
            noResultsMessage="No definitions match the current filters."
            unfilteredCount={defs.definitions.length}
            hasActiveFilters={
              !!defs.searchQuery.trim() ||
              defs.filterSeverity !== "all" ||
              defs.filterCategory !== "all" ||
              defs.filterEnabled !== "all"
            }
            onClearFilters={() => defs.resetFilters()}
            filterToolbarRightContent={(
              <Button
                size="sm"
                colorScheme="orange"
                leftIcon={<AddIcon />}
                onClick={defs.openCreate}
              >
                Create Alert Definition
              </Button>
            )}
            search={{
              value: defs.searchQuery,
              onChange: defs.setSearchQuery,
              placeholder: "Search alerts...",
              fields: ["name", "description"],
            }}
            filterDefs={[
              {
                id: "severity",
                label: "Severity",
                type: "select",
                param: "severity",
                value: defs.filterSeverity,
                onChange: defs.setFilterSeverity,
                options: [
                  { label: "Severity", value: "all" },
                  ...SEVERITIES.map((s) => ({
                    label: titleCase(s),
                    value: s,
                  })),
                ],
              },
              {
                id: "category",
                label: "Category",
                type: "select",
                param: "category",
                value: defs.filterCategory,
                onChange: defs.setFilterCategory,
                options: [
                  { label: "Category", value: "all" },
                  ...CATEGORIES.map((c) => ({
                    label: titleCase(c),
                    value: c,
                  })),
                ],
              },
              {
                id: "status",
                label: "Status",
                type: "select",
                param: "enabled",
                value: defs.filterEnabled,
                onChange: defs.setFilterEnabled,
                options: [
                  { label: "Status", value: "all" },
                  { label: "Active", value: "enabled" },
                  { label: "Inactive", value: "disabled" },
                ],
              },
            ]}
          />
        </CardBody>
      </Card>

      {/* ── Create Definition Drawer ── */}
      <Drawer isOpen={defs.isCreateOpen} onClose={defs.closeCreate} placement="right" size="md">
        <DrawerOverlay />
        <DrawerContent>
          <DrawerCloseButton />
          <DrawerHeader borderBottomWidth="1px" borderColor="ink.200">
            <Text fontSize="lg" fontWeight="bold">Create Alert Definition</Text>
          </DrawerHeader>
          <DrawerBody py={6}>
            <VStack spacing={5} align="stretch">
              <FormControl isRequired isInvalid={!!defs.createErrors?.name}>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Alert Name
                </FormLabel>
                <Input
                  placeholder="e.g. High Latency — ASR Global"
                  value={defs.createForm.name}
                  onChange={(e) => defs.setCreateForm({ ...defs.createForm, name: e.target.value })}
                  bg="surface"
                />
                <FormErrorMessage>{defs.createErrors?.name}</FormErrorMessage>
              </FormControl>

              <FormControl>
                <FormLabel fontWeight="semibold" fontSize="sm">Description</FormLabel>
                <Textarea
                  placeholder="Additional context about this alert and why it exists."
                  value={defs.createForm.description ?? ""}
                  onChange={(e) => defs.setCreateForm({ ...defs.createForm, description: e.target.value || null })}
                  bg="surface"
                  rows={2}
                />
              </FormControl>

              <Divider />

              <FormControl isRequired isInvalid={!!defs.createErrors?.category}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.category.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Category
                </FieldLabel>
                <OptionSelector
                  options={CATEGORIES}
                  value={defs.createForm.category ?? ""}
                  onChange={(v) => defs.setCreateForm({
                    ...defs.createForm,
                    category: v,
                    sub_category: null,
                    signal: null,
                    signal_metric: null,
                  })}
                />
                <FormErrorMessage>{defs.createErrors?.category}</FormErrorMessage>
              </FormControl>

              <FormControl isRequired isInvalid={!!defs.createErrors?.sub_category}>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Subcategory
                </FormLabel>
                <Select
                  value={defs.createForm.sub_category ?? ""}
                  onChange={(e) => defs.setCreateForm({
                    ...defs.createForm,
                    sub_category: e.target.value || null,
                    signal: null,
                    signal_metric: null,
                    threshold_value: null,
                    threshold_unit: undefined,
                  })}
                  bg="surface"
                  placeholder={defs.createForm.category ? "Select subcategory..." : "Select a category first"}
                  isDisabled={!defs.createForm.category}
                >
                  {(SUB_CATEGORIES_BY_CATEGORY[defs.createForm.category ?? ""] ?? []).map((opt) => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </Select>
                <FormErrorMessage>{defs.createErrors?.sub_category}</FormErrorMessage>
              </FormControl>

              <FormControl isRequired isInvalid={!!defs.createErrors?.signal}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.signal.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Signal
                </FieldLabel>
                <Select
                  value={defs.createForm.signal ?? ""}
                  onChange={(e) => {
                    const sig = e.target.value || null;
                    defs.setCreateForm({
                      ...defs.createForm,
                      signal: sig,
                      signal_metric: null,
                      threshold_value: null,
                      threshold_unit: sig === "latency" ? "ms" : sig ? PERCENTAGE_UNIT : undefined,
                    });
                  }}
                  bg="surface"
                  placeholder={defs.createForm.sub_category ? "Select signal..." : "Select a subcategory first"}
                  isDisabled={!defs.createForm.sub_category}
                >
                  {(SIGNALS_BY_SUB_CATEGORY[defs.createForm.sub_category ?? ""] ?? []).map((opt) => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </Select>
                <FormErrorMessage>{defs.createErrors?.signal}</FormErrorMessage>
              </FormControl>

              <FormControl isRequired isInvalid={!!defs.createErrors?.signal_metric}>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Signal Metric
                </FormLabel>
                <Select
                  value={defs.createForm.signal_metric ?? ""}
                  onChange={(e) => defs.setCreateForm({ ...defs.createForm, signal_metric: e.target.value || null })}
                  bg="surface"
                  placeholder={defs.createForm.signal ? "Select metric..." : "Select a signal type first"}
                  isDisabled={!defs.createForm.signal}
                >
                  {(SIGNAL_METRICS_BY_SIGNAL[defs.createForm.signal ?? ""] ?? []).map((opt) => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </Select>
                <FormErrorMessage>{defs.createErrors?.signal_metric}</FormErrorMessage>
              </FormControl>

              <FormControl isRequired={defs.createForm.category !== "infrastructure"} isInvalid={!!defs.createErrors?.service}>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Target
                </FormLabel>
                {defs.createForm.category === "infrastructure" ? (
                  <Box
                    px={3}
                    py={2}
                    bg="ink.100"
                    borderRadius="md"
                    borderWidth="1px"
                    borderColor="ink.200"
                    color="ink.600"
                    fontSize="sm"
                  >
                    All services (infrastructure monitors the full stack)
                  </Box>
                ) : (
                  <Menu closeOnSelect={false} matchWidth>
                    <MenuButton
                      as={Button}
                      variant="outline"
                      w="100%"
                      bg="surface"
                      color="ink.700"
                      borderWidth="1px"
                      borderColor="ink.200"
                      borderRadius="md"
                      fontWeight="normal"
                      textAlign="left"
                      _hover={{ borderColor: "ink.400" }}
                      _active={{ bg: "surface" }}
                      rightIcon={<Text fontSize="xs" color="ink.500">▾</Text>}
                    >
                      {(() => {
                        const sel = defs.createForm.service ?? [];
                        if (sel.length === 0) {
                          return <Text color="ink.400">Select targets</Text>;
                        }
                        if (sel.length === TARGET_SERVICES.length) {
                          return <Text color="ink.700">All services selected</Text>;
                        }
                        if (sel.length === 1) {
                          const v = sel[0];
                          return <Text color="ink.700">{TARGET_SERVICES.find((t) => t.value === v)?.label ?? v}</Text>;
                        }
                        return <Text color="ink.700">{`${sel.length} services selected`}</Text>;
                      })()}
                    </MenuButton>
                    <MenuList w="100%" maxH="300px" overflowY="auto">
                      <MenuItem closeOnSelect={false} px={4} py={2}>
                        <Checkbox
                          isChecked={(defs.createForm.service ?? []).length === TARGET_SERVICES.length}
                          isIndeterminate={
                            (defs.createForm.service ?? []).length > 0 &&
                            (defs.createForm.service ?? []).length < TARGET_SERVICES.length
                          }
                          onChange={(e) => {
                            defs.setCreateForm({
                              ...defs.createForm,
                              service: e.target.checked ? TARGET_SERVICES.map((t) => t.value) : [],
                            });
                          }}
                          fontWeight="semibold"
                        >
                          All services
                        </Checkbox>
                      </MenuItem>
                      <MenuDivider my={1} />
                      {TARGET_SERVICES.map((opt) => (
                        <MenuItem key={opt.value} closeOnSelect={false} px={4} py={2}>
                          <Checkbox
                            isChecked={(defs.createForm.service ?? []).includes(opt.value)}
                            onChange={(e) => {
                              const current = defs.createForm.service ?? [];
                              defs.setCreateForm({
                                ...defs.createForm,
                                service: e.target.checked
                                  ? [...current, opt.value]
                                  : current.filter((s) => s !== opt.value),
                              });
                            }}
                          >
                            {opt.label}
                          </Checkbox>
                        </MenuItem>
                      ))}
                    </MenuList>
                  </Menu>
                )}
                <FormErrorMessage>{defs.createErrors?.service}</FormErrorMessage>
              </FormControl>

              <Divider />

              <FormControl isRequired isInvalid={!!defs.createErrors?.condition_operator || !!defs.createErrors?.threshold_value || !!defs.createErrors?.threshold_unit}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.threshold.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Condition + Threshold
                </FieldLabel>
                <SimpleGrid columns={3} spacing={3} mb={1}>
                  <Text fontSize="xs" color="ink.500" fontWeight="medium">Condition</Text>
                  <Text fontSize="xs" color="ink.500" fontWeight="medium">Threshold</Text>
                  <Text fontSize="xs" color="ink.500" fontWeight="medium">Unit</Text>
                </SimpleGrid>
                <SimpleGrid columns={3} spacing={3}>
                  <Select
                    value={defs.createForm.condition_operator ?? ""}
                    onChange={(e) => defs.setCreateForm({ ...defs.createForm, condition_operator: e.target.value || null })}
                    bg="surface"
                    placeholder="—"
                  >
                    {CONDITION_OPERATORS.map((opt) => (
                      <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                  </Select>
                  <NumberInput
                    value={defs.createForm.threshold_value ?? ""}
                    onChange={(_s, val) => {
                      const next = Number.isNaN(val) ? null : val;
                      const capped =
                        defs.createForm.signal && defs.createForm.signal !== "latency" && typeof next === "number"
                          ? Math.min(100, next)
                          : next;
                      defs.setCreateForm({ ...defs.createForm, threshold_value: capped });
                    }}
                    min={0}
                    max={defs.createForm.signal && defs.createForm.signal !== "latency" ? 100 : undefined}
                    bg="surface"
                  >
                    <NumberInputField placeholder="Enter value" />
                    <NumberInputStepper>
                      <NumberIncrementStepper />
                      <NumberDecrementStepper />
                    </NumberInputStepper>
                  </NumberInput>
                  {defs.createForm.signal === "latency" ? (
                    <Select
                      value={defs.createForm.threshold_unit ?? "ms"}
                      onChange={(e) => defs.setCreateForm({ ...defs.createForm, threshold_unit: e.target.value || "ms" })}
                      bg="surface"
                    >
                      {LATENCY_THRESHOLD_UNITS.map((opt) => (
                        <option key={opt.value} value={opt.value}>{opt.label}</option>
                      ))}
                    </Select>
                  ) : (
                    <Box
                      px={3}
                      py={2}
                      bg="ink.100"
                      borderRadius="md"
                      borderWidth="1px"
                      borderColor="ink.200"
                      textAlign="center"
                      fontSize="sm"
                      color={defs.createForm.signal ? "ink.700" : "ink.400"}
                      fontWeight="medium"
                    >
                      {defs.createForm.signal ? PERCENTAGE_UNIT : "—"}
                    </Box>
                  )}
                </SimpleGrid>
                <FormErrorMessage>
                  {defs.createErrors?.condition_operator ?? defs.createErrors?.threshold_value ?? defs.createErrors?.threshold_unit}
                </FormErrorMessage>
              </FormControl>

              <Divider />

              <FormControl isRequired isInvalid={!!defs.createErrors?.severity}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.severity.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Severity
                </FieldLabel>
                <HStack spacing={2}>
                  {SEVERITIES.map((s) => {
                    const isActive = defs.createForm.severity === s;
                    const colors = s === "critical"
                      ? { activeBg: "red.100", activeBorder: "red.600", activeText: "red.700", hoverBg: "red.50" }
                      : s === "warning"
                      ? { activeBg: "yellow.100", activeBorder: "yellow.600", activeText: "yellow.700", hoverBg: "yellow.50" }
                      : { activeBg: "blue.100", activeBorder: "blue.600", activeText: "blue.700", hoverBg: "blue.50" };
                    return (
                      <Box
                        key={s}
                        as="button"
                        type="button"
                        flex="1"
                        py={2}
                        px={3}
                        fontSize="sm"
                        fontWeight="semibold"
                        textAlign="center"
                        cursor="pointer"
                        borderRadius="full"
                        borderWidth="2px"
                        borderColor={isActive ? colors.activeBorder : "ink.200"}
                        bg={isActive ? colors.activeBg : "surface"}
                        color={isActive ? colors.activeText : "ink.500"}
                        _hover={{ bg: isActive ? colors.activeBg : colors.hoverBg, borderColor: colors.activeBorder }}
                        transition="all 0.15s"
                        onClick={() => defs.setCreateForm({ ...defs.createForm, severity: s })}
                        textTransform="capitalize"
                      >
                        {s}
                      </Box>
                    );
                  })}
                </HStack>
                <FormErrorMessage>{defs.createErrors?.severity}</FormErrorMessage>
              </FormControl>

              <Divider />

              <SimpleGrid columns={2} spacing={4}>
                <FormControl isRequired isInvalid={!!defs.createErrors?.evaluation_interval}>
                  <FieldLabel
                    hint={FIELD_HINTS.alerting.evalInterval.tip}
                    formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                  >
                    Evaluation Interval
                  </FieldLabel>
                  <Select
                    value={defs.createForm.evaluation_interval ?? "30s"}
                    onChange={(e) => {
                    const newEval = e.target.value;
                    defs.setCreateForm({ ...defs.createForm, evaluation_interval: newEval, for_duration: "" });
                    }}
                    bg="surface"
                  placeholder="Select evaluation interval"
                  >
                    {EVAL_INTERVALS.map((v) => (<option key={v} value={v}>{v}</option>))}
                  </Select>
                  <FormErrorMessage>{defs.createErrors?.evaluation_interval}</FormErrorMessage>
                </FormControl>

                <FormControl isRequired isInvalid={!!defs.createErrors?.for_duration}>
                  <FieldLabel
                    hint={FIELD_HINTS.alerting.forDuration.tip}
                    formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                  >
                    For Duration
                  </FieldLabel>
                  <Select
                    value={defs.createForm.for_duration ?? ""}
                    onChange={(e) => defs.setCreateForm({ ...defs.createForm, for_duration: e.target.value })}
                    bg="surface"
                    placeholder={
                      defs.createForm.evaluation_interval ? "Select for duration" : "Select an evaluation interval first"
                    }
                    isDisabled={!defs.createForm.evaluation_interval}
                  >
                    {getAllowedForDurations(defs.createForm.evaluation_interval).map((v) => (
                      <option key={v} value={v}>{v}</option>
                    ))}
                  </Select>
                  <FormErrorMessage>{defs.createErrors?.for_duration}</FormErrorMessage>
                </FormControl>
              </SimpleGrid>

              <Divider />

              <FormControl isRequired>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Status
                </FormLabel>
                <HStack>
                  <Switch
                    isChecked={defs.createForm.enabled !== false}
                    onChange={(e) => defs.setCreateForm({ ...defs.createForm, enabled: e.target.checked })}
                    colorScheme="green"
                  />
                  <Text fontSize="sm">Enable this alert</Text>
                </HStack>
              </FormControl>
            </VStack>
          </DrawerBody>
          <DrawerFooter borderTopWidth="1px" borderColor="ink.200">
            <Button variant="outline" mr={3} onClick={defs.closeCreate} isDisabled={defs.isCreating}>Cancel</Button>
            <Button colorScheme="orange" onClick={defs.handleCreate} isLoading={defs.isCreating} loadingText="Saving...">Save Alert Definition</Button>
          </DrawerFooter>
        </DrawerContent>
      </Drawer>

      {/* ── View Definition Drawer ── */}
      <Drawer isOpen={defs.isViewOpen} onClose={defs.closeView} placement="right" size="md">
        <DrawerOverlay />
        <DrawerContent>
          <DrawerCloseButton />
          <DrawerHeader borderBottomWidth="1px" borderColor="ink.200">
            <Text fontSize="lg" fontWeight="bold">Alert Definition Details</Text>
          </DrawerHeader>
          <DrawerBody py={6}>
            {defs.viewItem && (() => {
              const v = defs.viewItem;
              const signalMetricLabel = v.signal_metric
                ? (SIGNAL_METRICS_BY_SIGNAL[v.signal ?? ""]?.find((m) => m.value === v.signal_metric)?.label
                    ?? titleCase(v.signal_metric.replaceAll("_", " ")))
                : "—";
              const signalLabel = v.signal
                ? titleCase(v.signal.replaceAll("_", " "))
                : v.alert_type ? alertTypeLabel(v.alert_type) : "—";
              const targetLabel = v.service && v.service.length > 0
                ? v.service.map((s) => TARGET_SERVICES.find((t) => t.value === normalizeServiceValue(s))?.label ?? s).join(", ")
                : "All services";
              const conditionThreshold = v.condition_operator && v.threshold_value != null
                ? `${v.condition_operator} ${v.threshold_value} ${v.threshold_unit ?? ""}`.trim()
                : formatThreshold(v);
              const DetailRow = ({ label, children }: { label: string; children: React.ReactNode }) => (
                <Box borderBottomWidth="1px" borderColor="ink.100" pb={3}>
                  <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wider" mb={1}>{label}</Text>
                  {children}
                </Box>
              );
              return (
                <VStack spacing={4} align="stretch">
                  <DetailRow label="Alert Name">
                    <Text fontWeight="semibold" fontSize="md">{v.name}</Text>
                  </DetailRow>
                  <DetailRow label="Description">
                    <Text color={v.description ? "ink.800" : "ink.400"}>{v.description || "—"}</Text>
                  </DetailRow>
                  <DetailRow label="Category">
                    <Text>{titleCase(v.category)}</Text>
                  </DetailRow>
                  <DetailRow label="Severity">
                    <Badge colorScheme={severityColor(v.severity)} textTransform="capitalize" px={3} py={1} borderRadius="full" fontSize="sm">{v.severity}</Badge>
                  </DetailRow>
                  <DetailRow label="Signal">
                    <Text>{signalLabel}</Text>
                  </DetailRow>
                  <DetailRow label="Signal Metric">
                    <Text>{signalMetricLabel}</Text>
                  </DetailRow>
                  <DetailRow label="Target">
                    <Text>{targetLabel}</Text>
                  </DetailRow>
                  <DetailRow label="Condition & Threshold">
                    <Text fontFamily="mono" fontWeight="semibold" fontSize="md">{conditionThreshold}</Text>
                  </DetailRow>
                  <DetailRow label="Evaluation Interval">
                    <Text fontFamily="mono">{v.evaluation_interval}</Text>
                  </DetailRow>
                  <DetailRow label="For Duration">
                    <Text fontFamily="mono">{v.for_duration}</Text>
                  </DetailRow>
                  <DetailRow label="Status">
                    <Badge
                      colorScheme={v.enabled ? "green" : "gray"}
                      variant="subtle"
                      fontSize="sm"
                      px={3}
                      py={1}
                      borderRadius="full"
                    >
                      {v.enabled ? "Active" : "Inactive"}
                    </Badge>
                  </DetailRow>
                </VStack>
              );
            })()}
          </DrawerBody>
          <DrawerFooter borderTopWidth="1px" borderColor="ink.200">
            <Button variant="outline" mr={3} onClick={() => { defs.closeView(); if (defs.viewItem) defs.openUpdate(defs.viewItem); }}>Edit</Button>
            <Button onClick={defs.closeView}>Close</Button>
          </DrawerFooter>
        </DrawerContent>
      </Drawer>

      {/* ── Update Definition Drawer ── */}
      <Drawer isOpen={defs.isUpdateOpen} onClose={defs.closeUpdate} placement="right" size="md">
        <DrawerOverlay />
        <DrawerContent>
          <DrawerCloseButton />
          <DrawerHeader borderBottomWidth="1px" borderColor="ink.200">
            <Text fontSize="lg" fontWeight="bold">Update Alert Definition</Text>
          </DrawerHeader>
          <DrawerBody py={6}>
            <VStack spacing={5} align="stretch">
              <FormControl>
                <FormLabel fontWeight="semibold" fontSize="sm">Name</FormLabel>
                <Input value={defs.updateItem?.name ?? ""} isReadOnly bg="ink.50" cursor="not-allowed" />
              </FormControl>
              <FormControl>
                <FormLabel fontWeight="semibold" fontSize="sm">Description</FormLabel>
                <Textarea value={defs.updateForm.description ?? ""} onChange={(e) => defs.setUpdateForm({ ...defs.updateForm, description: e.target.value || null })} bg="surface" rows={2} />
              </FormControl>
              <FormControl isRequired isInvalid={Boolean(defs.updateErrors.category)}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.category.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Category
                </FieldLabel>
                <OptionSelector
                  options={CATEGORIES}
                  value={defs.updateForm.category ?? "application"}
                  onChange={(v) => defs.setUpdateForm({
                    ...defs.updateForm,
                    category: v,
                    sub_category: null,
                    signal: null,
                    signal_metric: null,
                    condition_operator: null,
                    service: v === "infrastructure" ? undefined : defs.updateForm.service,
                  })}
                />
                <FormErrorMessage>{defs.updateErrors.category}</FormErrorMessage>
              </FormControl>
              <Divider />
              <FormControl isRequired isInvalid={Boolean(defs.updateErrors.sub_category)}>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Subcategory
                </FormLabel>
                <Select
                  value={defs.updateForm.sub_category ?? ""}
                  onChange={(e) => defs.setUpdateForm({
                    ...defs.updateForm,
                    sub_category: e.target.value || null,
                    signal: null,
                    signal_metric: null,
                    threshold_value: undefined,
                    threshold_unit: undefined,
                  })}
                  bg="surface"
                  placeholder={defs.updateForm.category ? "Select subcategory..." : "Select a category first"}
                  isDisabled={!defs.updateForm.category}
                >
                  {(SUB_CATEGORIES_BY_CATEGORY[defs.updateForm.category ?? ""] ?? []).map((opt) => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </Select>
                <FormErrorMessage>{defs.updateErrors.sub_category}</FormErrorMessage>
              </FormControl>
              <FormControl isRequired isInvalid={Boolean(defs.updateErrors.signal)}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.signal.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Signal
                </FieldLabel>
                <Select
                  value={defs.updateForm.signal ?? ""}
                  onChange={(e) => {
                    const sig = e.target.value || null;
                    defs.setUpdateForm({
                      ...defs.updateForm,
                      signal: sig,
                      signal_metric: null,
                      threshold_value: undefined,
                      threshold_unit: sig === "latency" ? "ms" : sig ? PERCENTAGE_UNIT : undefined,
                    });
                  }}
                  bg="surface"
                  placeholder={defs.updateForm.sub_category ? "Select signal..." : "Select a subcategory first"}
                  isDisabled={!defs.updateForm.sub_category}
                >
                  {(SIGNALS_BY_SUB_CATEGORY[defs.updateForm.sub_category ?? ""] ?? []).map((opt) => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </Select>
                <FormErrorMessage>{defs.updateErrors.signal}</FormErrorMessage>
              </FormControl>
              <FormControl isRequired isInvalid={Boolean(defs.updateErrors.signal_metric)}>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Signal Metric
                </FormLabel>
                <Select
                  value={defs.updateForm.signal_metric ?? ""}
                  onChange={(e) => defs.setUpdateForm({ ...defs.updateForm, signal_metric: e.target.value || null })}
                  bg="surface"
                  placeholder={defs.updateForm.signal ? "Select metric..." : "Select a signal first"}
                  isDisabled={!defs.updateForm.signal}
                >
                  {(SIGNAL_METRICS_BY_SIGNAL[defs.updateForm.signal ?? ""] ?? []).map((opt) => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </Select>
                <FormErrorMessage>{defs.updateErrors.signal_metric}</FormErrorMessage>
              </FormControl>
              <Divider />
              <FormControl
                isRequired={defs.updateForm.category !== "infrastructure"}
                isInvalid={Boolean(defs.updateErrors.service)}
              >
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Target
                </FormLabel>
                {defs.updateForm.category === "infrastructure" ? (
                  <Box
                    px={3}
                    py={2}
                    bg="ink.100"
                    borderRadius="md"
                    borderWidth="1px"
                    borderColor="ink.200"
                    color="ink.600"
                    fontSize="sm"
                  >
                    All services (infrastructure monitors the full stack)
                  </Box>
                ) : (
                  <Menu closeOnSelect={false} matchWidth>
                    <MenuButton
                      as={Button}
                      variant="outline"
                      w="100%"
                      bg="surface"
                      color="ink.700"
                      borderWidth="1px"
                      borderColor="ink.200"
                      borderRadius="md"
                      fontWeight="normal"
                      textAlign="left"
                      _hover={{ borderColor: "ink.400" }}
                      _active={{ bg: "surface" }}
                      rightIcon={<Text fontSize="xs" color="ink.500">▾</Text>}
                    >
                      {expandedUpdateServices.length === 0 ? (
                        <Text color="ink.400">Select targets...</Text>
                      ) : expandedUpdateServices.length === TARGET_SERVICES.length ? (
                        <Text color="ink.700">All services selected</Text>
                      ) : expandedUpdateServices.length === 1 ? (
                        <Text color="ink.700">
                          {TARGET_SERVICES.find((t) => t.value === expandedUpdateServices[0])?.label ?? expandedUpdateServices[0]}
                        </Text>
                      ) : (
                        <Text color="ink.700">{`${expandedUpdateServices.length} services selected`}</Text>
                      )}
                    </MenuButton>
                    <MenuList w="100%" maxH="300px" overflowY="auto">
                      <MenuItem closeOnSelect={false} px={4} py={2}>
                        <Checkbox
                          isChecked={expandedUpdateServices.length === TARGET_SERVICES.length}
                          isIndeterminate={
                            expandedUpdateServices.length > 0 &&
                            expandedUpdateServices.length < TARGET_SERVICES.length
                          }
                          onChange={(e) => {
                            defs.setUpdateForm({
                              ...defs.updateForm,
                              service: e.target.checked ? ["all"] : [],
                            });
                          }}
                          fontWeight="semibold"
                        >
                          All services
                        </Checkbox>
                      </MenuItem>
                      <MenuDivider my={1} />
                      {TARGET_SERVICES.map((opt) => (
                        <MenuItem key={opt.value} closeOnSelect={false} px={4} py={2}>
                          <Checkbox
                            isChecked={expandedUpdateServices.includes(opt.value)}
                            onChange={(e) => {
                              const current = expandedUpdateServices;
                              defs.setUpdateForm({
                                ...defs.updateForm,
                                // Once user makes an explicit selection, drop the "all" sentinel.
                                service: e.target.checked
                                  ? [...current, opt.value]
                                  : current.filter((s) => s !== opt.value),
                              });
                            }}
                          >
                            {opt.label}
                          </Checkbox>
                        </MenuItem>
                      ))}
                    </MenuList>
                  </Menu>
                )}
                <FormErrorMessage>{defs.updateErrors.service}</FormErrorMessage>
              </FormControl>
              <FormControl
                isRequired
                isInvalid={Boolean(defs.updateErrors.condition_operator) || Boolean(defs.updateErrors.threshold_value)}
              >
                <FieldLabel
                  hint={FIELD_HINTS.alerting.threshold.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Condition + Threshold
                </FieldLabel>
                <SimpleGrid columns={3} spacing={3} mb={1}>
                  <Text fontSize="xs" color="ink.500" fontWeight="medium">Condition</Text>
                  <Text fontSize="xs" color="ink.500" fontWeight="medium">Threshold</Text>
                  <Text fontSize="xs" color="ink.500" fontWeight="medium">Unit</Text>
                </SimpleGrid>
                <SimpleGrid columns={3} spacing={3}>
                  <Select
                    value={defs.updateForm.condition_operator ?? ""}
                    onChange={(e) => defs.setUpdateForm({ ...defs.updateForm, condition_operator: e.target.value || undefined })}
                    bg="surface"
                    placeholder="—"
                  >
                    {CONDITION_OPERATORS.map((opt) => (
                      <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                  </Select>
                  <NumberInput
                    value={defs.updateForm.threshold_value ?? ""}
                    onChange={(_s, val) => {
                      const next = Number.isNaN(val) ? undefined : val;
                      const capped =
                        defs.updateForm.signal && defs.updateForm.signal !== "latency" && typeof next === "number"
                          ? Math.min(100, next)
                          : next;
                      defs.setUpdateForm({ ...defs.updateForm, threshold_value: capped });
                    }}
                    min={0}
                    max={defs.updateForm.signal && defs.updateForm.signal !== "latency" ? 100 : undefined}
                    bg="surface"
                  >
                    <NumberInputField placeholder="Value" />
                    <NumberInputStepper>
                      <NumberIncrementStepper />
                      <NumberDecrementStepper />
                    </NumberInputStepper>
                  </NumberInput>
                  {defs.updateForm.signal === "latency" ? (
                    <Select
                      value={defs.updateForm.threshold_unit ?? "ms"}
                      onChange={(e) => defs.setUpdateForm({ ...defs.updateForm, threshold_unit: e.target.value || "ms" })}
                      bg="surface"
                    >
                      {LATENCY_THRESHOLD_UNITS.map((opt) => (
                        <option key={opt.value} value={opt.value}>{opt.label}</option>
                      ))}
                    </Select>
                  ) : (
                    <Box
                      px={3}
                      py={2}
                      bg="ink.100"
                      borderRadius="md"
                      borderWidth="1px"
                      borderColor="ink.200"
                      textAlign="center"
                      fontSize="sm"
                      color={defs.updateForm.signal ? "ink.700" : "ink.400"}
                      fontWeight="medium"
                    >
                      {defs.updateForm.signal ? PERCENTAGE_UNIT : "—"}
                    </Box>
                  )}
                </SimpleGrid>
                <FormErrorMessage>
                  {defs.updateErrors.condition_operator ?? defs.updateErrors.threshold_value}
                </FormErrorMessage>
              </FormControl>
              <FormControl isRequired isInvalid={Boolean(defs.updateErrors.severity)}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.severity.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Severity
                </FieldLabel>
                <HStack spacing={2}>
                  {SEVERITIES.map((s) => {
                    const isActive = (defs.updateForm.severity ?? "") === s;
                    const colors = s === "critical"
                      ? { activeBg: "red.100", activeBorder: "red.600", activeText: "red.700", hoverBg: "red.50" }
                      : s === "warning"
                      ? { activeBg: "yellow.100", activeBorder: "yellow.600", activeText: "yellow.700", hoverBg: "yellow.50" }
                      : { activeBg: "blue.100", activeBorder: "blue.600", activeText: "blue.700", hoverBg: "blue.50" };
                    return (
                      <Box
                        key={s}
                        as="button"
                        type="button"
                        flex="1"
                        py={2}
                        px={3}
                        fontSize="sm"
                        fontWeight="semibold"
                        textAlign="center"
                        cursor="pointer"
                        borderRadius="full"
                        borderWidth="2px"
                        borderColor={isActive ? colors.activeBorder : "ink.200"}
                        bg={isActive ? colors.activeBg : "surface"}
                        color={isActive ? colors.activeText : "ink.500"}
                        _hover={{ bg: isActive ? colors.activeBg : colors.hoverBg, borderColor: colors.activeBorder }}
                        transition="all 0.15s"
                        onClick={() => defs.setUpdateForm({ ...defs.updateForm, severity: s })}
                        textTransform="capitalize"
                      >
                        {s}
                      </Box>
                    );
                  })}
                </HStack>
                <FormErrorMessage>{defs.updateErrors.severity}</FormErrorMessage>
              </FormControl>
              <FormControl isRequired isInvalid={Boolean(defs.updateErrors.evaluation_interval)}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.evalInterval.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  Evaluation Interval
                </FieldLabel>
                <Select
                  value={defs.updateForm.evaluation_interval ?? "30s"}
                  onChange={(e) => {
                    const newEval = e.target.value;
                    const allowed = getAllowedForDurations(newEval);
                    const currentFor = defs.updateForm.for_duration ?? "5m";
                    const newFor = allowed.includes(currentFor) ? currentFor : allowed[0];
                    defs.setUpdateForm({ ...defs.updateForm, evaluation_interval: newEval, for_duration: newFor });
                  }}
                  bg="surface"
                >
                  {EVAL_INTERVALS.map((v) => (<option key={v} value={v}>{v}</option>))}
                </Select>
                <FormErrorMessage>{defs.updateErrors.evaluation_interval}</FormErrorMessage>
              </FormControl>
              <FormControl isRequired isInvalid={Boolean(defs.updateErrors.for_duration)}>
                <FieldLabel
                  hint={FIELD_HINTS.alerting.forDuration.tip}
                  formLabelProps={{ fontWeight: "semibold", fontSize: "sm", requiredIndicator: FORM_REQUIRED_ASTERISK }}
                >
                  For Duration
                </FieldLabel>
                <Select
                  value={(() => {
                    const allowed = getAllowedForDurations(defs.updateForm.evaluation_interval);
                    const cur = defs.updateForm.for_duration ?? "5m";
                    return allowed.includes(cur) ? cur : allowed[0];
                  })()}
                  onChange={(e) => defs.setUpdateForm({ ...defs.updateForm, for_duration: e.target.value })}
                  bg="surface"
                >
                  {getAllowedForDurations(defs.updateForm.evaluation_interval).map((v) => (
                    <option key={v} value={v}>{v}</option>
                  ))}
                </Select>
                <FormErrorMessage>{defs.updateErrors.for_duration}</FormErrorMessage>
              </FormControl>
              <FormControl isRequired>
                <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                  Status
                </FormLabel>
                <HStack>
                  <Switch
                    isChecked={defs.updateForm.enabled ?? true}
                    onChange={(e) => defs.setUpdateForm({ ...defs.updateForm, enabled: e.target.checked })}
                    colorScheme="green"
                  />
                  <Text fontSize="sm">Enable this alert</Text>
                </HStack>
              </FormControl>
            </VStack>
          </DrawerBody>
          <DrawerFooter borderTopWidth="1px" borderColor="ink.200">
            <Button variant="outline" mr={3} onClick={defs.closeUpdate} isDisabled={defs.isUpdating}>Cancel</Button>
            <Button
              colorScheme="orange"
              onClick={defs.handleUpdate}
              isLoading={defs.isUpdating}
              loadingText="Saving..."
              isDisabled={defs.isUpdating || (defs.updateForm.category !== "infrastructure" && expandedUpdateServices.length === 0)}
            >
              Save Changes
            </Button>
          </DrawerFooter>
        </DrawerContent>
      </Drawer>

      {/* ── Delete Definition Dialog ── */}
      <AlertDialog isOpen={defs.isDeleteOpen} leastDestructiveRef={defDeleteRef} onClose={defs.closeDelete}>
        <AlertDialogOverlay>
          <AlertDialogContent>
            <AlertDialogHeader fontSize="lg" fontWeight="bold">Delete Alert Definition</AlertDialogHeader>
            <AlertDialogBody><Text>Are you sure you want to delete &quot;{defs.deleteItem?.name}&quot;? This action cannot be undone.</Text></AlertDialogBody>
            <AlertDialogFooter>
              <Button ref={defDeleteRef} onClick={defs.closeDelete} isDisabled={defs.isDeleting}>Cancel</Button>
              <Button colorScheme="red" onClick={defs.handleDelete} ml={3} isLoading={defs.isDeleting} loadingText="Deleting...">Delete</Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialogOverlay>
      </AlertDialog>
    </>
  );

  // ═══════════════════════════════════════════════
  //  NOTIFICATION RECEIVERS SECTION
  // ═══════════════════════════════════════════════
  const renderReceiversSection = () => (
    <>
      <Card bg={cardBg} borderColor={cardBorder} borderWidth="1px" boxShadow="none">
        <CardHeader>
          <HStack justify="space-between">
            <Heading size="md" color="ink.700" userSelect="none" cursor="default">
              Notification Receivers
            </Heading>
            <HStack spacing={2}>
              <Button size="sm" colorScheme="orange" leftIcon={<AddIcon />} onClick={recvs.openCreate}>
                Create
              </Button>
              <Button size="sm" colorScheme="blue" onClick={recvs.fetchReceivers} isLoading={recvs.isLoading} loadingText="Loading...">Refresh</Button>
            </HStack>
          </HStack>
        </CardHeader>
        <CardBody>
          <DataTable
            layout="admin"
            items={sortedReceivers}
            columns={receiverColumns}
            sort={receiversSort.sort}
            onSortChange={receiversSort.onSortChange}
            getRowKey={(r) => String(r.id)}
            onRowClick={recvs.openView}
            paginate="client"
            pageSizeOptions={DEFAULT_PAGE_SIZE_OPTIONS}
            isLoading={recvs.isLoading}
            loadingMessage="Loading receivers..."
            emptyMessage="No notification receivers found. Click 'Create' to add one."
            noResultsMessage="No receivers match the current filters."
            unfilteredCount={recvs.receivers.length}
            hasActiveFilters={recvs.filterEnabled !== "all" || !!receiversSearchQuery.trim()}
            onClearFilters={() => {
              recvs.setFilterEnabled("all");
              setReceiversSearchQuery("");
            }}
            search={{
              label: "Search",
              value: receiversSearchQuery,
              onChange: setReceiversSearchQuery,
              placeholder: "Search receivers...",
              fields: ["name", "email", "role"],
            }}
            filterDefs={[
              {
                id: "status",
                label: "Status",
                type: "select",
                param: "enabled",
                value: recvs.filterEnabled,
                onChange: recvs.setFilterEnabled,
                options: [
                  { label: "All", value: "all" },
                  { label: "Enabled", value: "enabled" },
                  { label: "Disabled", value: "disabled" },
                ],
              },
            ]}
          />
        </CardBody>
      </Card>

      {/* ── Create Receiver Modal ── */}
      <StandardModal
        isOpen={recvs.isCreateOpen}
        onClose={recvs.closeCreate}
        size="lg"
        title="Create Notification Receiver"
        modalProps={{ scrollBehavior: "inside" }}
        footer={
          <>
            <Button variant="ghost" mr={3} onClick={recvs.closeCreate} isDisabled={recvs.isCreating}>Cancel</Button>
            <Button colorScheme="blue" onClick={recvs.handleCreate} isLoading={recvs.isCreating} loadingText="Creating...">Create</Button>
          </>
        }
      >
        <VStack spacing={4} align="stretch">
              <SimpleGrid columns={2} spacing={4}>
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold">Category</FormLabel>
                  <Select value={recvs.createForm.category} onChange={(e) => recvs.setCreateForm({ ...recvs.createForm, category: e.target.value })} bg="surface" placeholder="Select category">
                    {CATEGORIES.map((c) => (<option key={c} value={c}>{c}</option>))}
                  </Select>
                </FormControl>
                <FormControl isRequired>
                  <FieldLabel hint={FIELD_HINTS.alerting.severity.tip} formLabelProps={{ fontWeight: "semibold" }}>
                    Severity
                  </FieldLabel>
                  <Select value={recvs.createForm.severity} onChange={(e) => recvs.setCreateForm({ ...recvs.createForm, severity: e.target.value })} bg="surface" placeholder="Select severity">
                    {SEVERITIES.map((s) => (<option key={s} value={s}>{s}</option>))}
                  </Select>
                </FormControl>
              </SimpleGrid>
              <FormControl>
                <FormLabel fontWeight="semibold">Alert Type</FormLabel>
                <Input placeholder="e.g. latency (optional)" value={recvs.createForm.alert_type ?? ""} onChange={(e) => recvs.setCreateForm({ ...recvs.createForm, alert_type: e.target.value || null })} bg="surface" />
              </FormControl>
              <Divider />
              <FormControl isRequired>
                <FormLabel fontWeight="semibold">Recipient Type</FormLabel>
                <RadioGroup value={recvs.recipientMode} onChange={(v) => recvs.setRecipientMode(v as "email" | "role")}>
                  <Stack direction="row" spacing={6}>
                    <Radio value="email">Email Addresses</Radio>
                    <Radio value="role">RBAC Role</Radio>
                  </Stack>
                </RadioGroup>
              </FormControl>
              {recvs.recipientMode === "email" ? (
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold">Email Addresses</FormLabel>
                  <HStack>
                    <Input
                      placeholder="Enter email and press Add"
                      value={recvs.emailInput}
                      onChange={(e) => recvs.setEmailInput(e.target.value)}
                      onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); recvs.addEmail(recvs.emailInput); recvs.setEmailInput(""); } }}
                      bg="surface"
                    />
                    <Button size="sm" colorScheme="blue" onClick={() => { recvs.addEmail(recvs.emailInput); recvs.setEmailInput(""); }}>Add</Button>
                  </HStack>
                  <Wrap mt={2} spacing={1}>
                    {(recvs.createForm.email_to ?? []).map((email) => (
                      <WrapItem key={email}>
                        <Tag size="md" colorScheme="blue" borderRadius="full"><TagLabel>{email}</TagLabel><TagCloseButton onClick={() => recvs.removeEmail(email)} /></Tag>
                      </WrapItem>
                    ))}
                  </Wrap>
                </FormControl>
              ) : (
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold">RBAC Role</FormLabel>
                  <Select value={recvs.createForm.rbac_role ?? ""} onChange={(e) => recvs.setCreateForm({ ...recvs.createForm, rbac_role: e.target.value || null })} bg="surface" placeholder="Select a role">
                    {RBAC_ROLES.map((r) => (<option key={r} value={r}>{r}</option>))}
                  </Select>
                </FormControl>
              )}
              <Divider />
              <FormControl>
                <FormLabel fontWeight="semibold">Email Subject Template</FormLabel>
                <Input placeholder="Optional custom subject" value={recvs.createForm.email_subject_template ?? ""} onChange={(e) => recvs.setCreateForm({ ...recvs.createForm, email_subject_template: e.target.value || null })} bg="surface" />
              </FormControl>
              <FormControl>
                <FormLabel fontWeight="semibold">Email Body Template</FormLabel>
                <Textarea placeholder="Optional HTML body template" value={recvs.createForm.email_body_template ?? ""} onChange={(e) => recvs.setCreateForm({ ...recvs.createForm, email_body_template: e.target.value || null })} bg="surface" rows={3} />
              </FormControl>
        </VStack>
      </StandardModal>

      {/* ── View Receiver Modal ── */}
      <StandardModal
        isOpen={recvs.isViewOpen}
        onClose={recvs.closeView}
        size="xl"
        title="Notification Receiver Details"
        modalProps={{ scrollBehavior: "inside" }}
        footer={<Button onClick={recvs.closeView}>Close</Button>}
      >
        {recvs.viewItem && (
          <SimpleGrid columns={{ base: 1, md: 2 }} spacing={4}>
                <Box><Text fontWeight="semibold" color="ink.600" fontSize="sm" mb={1}>Receiver Name</Text><Text fontSize="sm">{recvs.viewItem.receiver_name}</Text></Box>
                <Box><Text fontWeight="semibold" color="ink.600" fontSize="sm" mb={1}>Status</Text><Badge colorScheme={recvs.viewItem.enabled ? "green" : "red"} fontSize="sm" p={1}>{recvs.viewItem.enabled ? "Enabled" : "Disabled"}</Badge></Box>
                <Box gridColumn={{ base: "span 1", md: "span 2" }}>
                  <Text fontWeight="semibold" color="ink.600" fontSize="sm" mb={1}>Recipient</Text>
                  {recvs.viewItem.rbac_role ? (
                    <Badge colorScheme="purple" fontSize="sm" p={1}>Role: {recvs.viewItem.rbac_role}</Badge>
                  ) : (
                    <Wrap spacing={1}>{(recvs.viewItem.email_to ?? []).map((e) => (<WrapItem key={e}><Badge colorScheme="blue">{e}</Badge></WrapItem>))}</Wrap>
                  )}
                </Box>
                {recvs.viewItem.email_subject_template && (
                  <Box gridColumn={{ base: "span 1", md: "span 2" }}><Text fontWeight="semibold" color="ink.600" fontSize="sm" mb={1}>Subject Template</Text><Text fontSize="sm">{recvs.viewItem.email_subject_template}</Text></Box>
                )}
                {recvs.viewItem.email_body_template && (
                  <Box gridColumn={{ base: "span 1", md: "span 2" }}><Text fontWeight="semibold" color="ink.600" fontSize="sm" mb={1}>Body Template</Text><Box bg="ink.50" p={3} borderRadius="md" fontSize="sm" whiteSpace="pre-wrap">{recvs.viewItem.email_body_template}</Box></Box>
                )}
                <Box><Text fontWeight="semibold" color="ink.600" fontSize="sm" mb={1}>Created At</Text><Text fontSize="sm">{new Date(recvs.viewItem.created_at).toLocaleString()}</Text></Box>
                <Box><Text fontWeight="semibold" color="ink.600" fontSize="sm" mb={1}>Updated At</Text><Text fontSize="sm">{new Date(recvs.viewItem.updated_at).toLocaleString()}</Text></Box>
          </SimpleGrid>
        )}
      </StandardModal>

      {/* ── Update Receiver Modal ── */}
      <StandardModal
        isOpen={recvs.isUpdateOpen}
        onClose={recvs.closeUpdate}
        size="lg"
        title="Update Notification Receiver"
        modalProps={{ scrollBehavior: "inside" }}
        footer={
          <>
            <Button variant="ghost" mr={3} onClick={recvs.closeUpdate} isDisabled={recvs.isUpdating}>Cancel</Button>
            <Button colorScheme="blue" onClick={recvs.handleUpdate} isLoading={recvs.isUpdating} loadingText="Updating...">Update</Button>
          </>
        }
      >
        <VStack spacing={4} align="stretch">
              <FormControl>
                <FormLabel fontWeight="semibold">Receiver Name</FormLabel>
                <Input value={recvs.updateForm.rule_name ?? ""} onChange={(e) => recvs.setUpdateForm({ ...recvs.updateForm, rule_name: e.target.value })} bg="surface" />
              </FormControl>
              <FormControl>
                <FormLabel fontWeight="semibold">Recipient Type</FormLabel>
                <RadioGroup value={recvs.updateRecipientMode} onChange={(v) => recvs.setUpdateRecipientMode(v as "email" | "role")}>
                  <Stack direction="row" spacing={6}><Radio value="email">Email Addresses</Radio><Radio value="role">RBAC Role</Radio></Stack>
                </RadioGroup>
              </FormControl>
              {recvs.updateRecipientMode === "email" ? (
                <FormControl>
                  <FormLabel fontWeight="semibold">Email Addresses</FormLabel>
                  <HStack>
                    <Input
                      placeholder="Enter email and press Add"
                      value={recvs.updateEmailInput}
                      onChange={(e) => recvs.setUpdateEmailInput(e.target.value)}
                      onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); recvs.addUpdateEmail(recvs.updateEmailInput); recvs.setUpdateEmailInput(""); } }}
                      bg="surface"
                    />
                    <Button size="sm" colorScheme="blue" onClick={() => { recvs.addUpdateEmail(recvs.updateEmailInput); recvs.setUpdateEmailInput(""); }}>Add</Button>
                  </HStack>
                  <Wrap mt={2} spacing={1}>
                    {(recvs.updateForm.email_to ?? []).map((email) => (
                      <WrapItem key={email}><Tag size="md" colorScheme="blue" borderRadius="full"><TagLabel>{email}</TagLabel><TagCloseButton onClick={() => recvs.removeUpdateEmail(email)} /></Tag></WrapItem>
                    ))}
                  </Wrap>
                </FormControl>
              ) : (
                <FormControl>
                  <FormLabel fontWeight="semibold">RBAC Role</FormLabel>
                  <Select value={recvs.updateForm.rbac_role ?? ""} onChange={(e) => recvs.setUpdateForm({ ...recvs.updateForm, rbac_role: e.target.value || null })} bg="surface" placeholder="Select a role">
                    {RBAC_ROLES.map((r) => (<option key={r} value={r}>{r}</option>))}
                  </Select>
                </FormControl>
              )}
              <FormControl>
                <FormLabel fontWeight="semibold">Email Subject Template</FormLabel>
                <Input value={recvs.updateForm.email_subject_template ?? ""} onChange={(e) => recvs.setUpdateForm({ ...recvs.updateForm, email_subject_template: e.target.value || null })} bg="surface" />
              </FormControl>
              <FormControl>
                <FormLabel fontWeight="semibold">Email Body Template</FormLabel>
                <Textarea value={recvs.updateForm.email_body_template ?? ""} onChange={(e) => recvs.setUpdateForm({ ...recvs.updateForm, email_body_template: e.target.value || null })} bg="surface" rows={3} />
              </FormControl>
              <FormControl display="flex" alignItems="center">
                <FormLabel fontWeight="semibold" mb={0}>Enabled</FormLabel>
                <Switch isChecked={recvs.updateForm.enabled ?? true} onChange={(e) => recvs.setUpdateForm({ ...recvs.updateForm, enabled: e.target.checked })} colorScheme="green" />
              </FormControl>
        </VStack>
      </StandardModal>

      {/* ── Delete Receiver Dialog ── */}
      <AlertDialog isOpen={recvs.isDeleteOpen} leastDestructiveRef={recvDeleteRef} onClose={recvs.closeDelete}>
        <AlertDialogOverlay>
          <AlertDialogContent>
            <AlertDialogHeader fontSize="lg" fontWeight="bold">Delete Notification Receiver</AlertDialogHeader>
            <AlertDialogBody><Text>Are you sure you want to delete &quot;{recvs.deleteItem?.receiver_name}&quot;? This action cannot be undone.</Text></AlertDialogBody>
            <AlertDialogFooter>
              <Button ref={recvDeleteRef} onClick={recvs.closeDelete} isDisabled={recvs.isDeleting}>Cancel</Button>
              <Button colorScheme="red" onClick={recvs.handleDelete} ml={3} isLoading={recvs.isDeleting} loadingText="Deleting...">Delete</Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialogOverlay>
      </AlertDialog>
    </>
  );

  // ═══════════════════════════════════════════════
  //  ROUTING RULES SECTION
  // ═══════════════════════════════════════════════
  const renderRoutingRulesSection = () => (
    <>
      <Box bg={cardBg} borderColor={cardBorder} borderWidth="1px" borderRadius="lg" p={4}>
        <DataTable
          layout="admin"
          items={sortedRules}
          columns={routingRuleColumns}
          sort={rulesSort.sort}
          onSortChange={rulesSort.onSortChange}
          getRowKey={(rule) => String(rule.id)}
          onRowClick={(rule) => {
            defs.fetchDefinitions();
            rules.openView(rule);
          }}
          paginate="client"
          pageSizeOptions={DEFAULT_PAGE_SIZE_OPTIONS}
          isLoading={rules.isLoading}
          loadingMessage="Loading alert routing..."
          emptyMessage="No alert routing configured. Click 'Create Routing Rule' to add one."
          noResultsMessage="No entries match the current filters."
          unfilteredCount={rules.rules.length}
          hasActiveFilters={!!rules.searchQuery.trim() || rules.filterEnabled !== "all"}
          onClearFilters={() => {
            rules.setSearchQuery("");
            rules.setFilterEnabled("all");
          }}
          filterToolbarRightContent={(
            <Button
              size="sm"
              colorScheme="orange"
              leftIcon={<AddIcon />}
              onClick={() => { resetCreateRuleExtras(); defs.fetchDefinitions(); rules.openCreate(); }}
            >
              Create Routing Rule
            </Button>
          )}
          search={{
            value: rules.searchQuery,
            onChange: rules.setSearchQuery,
            placeholder: "Search routing rules...",
            fields: ["rule_name", "category"],
          }}
          filterDefs={[
            {
              id: "status",
              label: "Status",
              type: "select",
              param: "enabled",
              value: rules.filterEnabled,
              onChange: rules.setFilterEnabled,
              options: [
                { label: "Status", value: "all" },
                { label: "Active", value: "enabled" },
                { label: "Inactive", value: "disabled" },
              ],
            },
          ]}
        />
      </Box>

      {/* ── Create Routing Rule Drawer ── */}
      <Drawer isOpen={rules.isCreateOpen} onClose={() => { rules.closeCreate(); resetCreateRuleExtras(); }} placement="right" size="md">
        <DrawerOverlay />
        <DrawerContent>
          <DrawerCloseButton />
          <DrawerHeader borderBottomWidth="1px" borderColor="ink.200">
            <Text fontSize="lg" fontWeight="bold">Create Routing Rule</Text>
          </DrawerHeader>
          <DrawerBody py={6}>
            <VStack spacing={0} align="stretch">

              {/* ── Rule Name + Description ── */}
              <VStack spacing={4} align="stretch" pb={6}>
                <FormControl isRequired isInvalid={!!createRuleErrors.ruleName}>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Rule Name
                  </FormLabel>
                  <Input
                    placeholder="e.g. Route Critical ASR Alerts"
                    value={rules.createForm.rule_name}
                    onChange={(e) => { rules.setCreateForm({ ...rules.createForm, rule_name: e.target.value }); if (e.target.value.trim()) setCreateRuleErrors((prev) => { const n = { ...prev }; delete n.ruleName; return n; }); }}
                    bg="surface"
                  />
                  <FormErrorMessage>{createRuleErrors.ruleName}</FormErrorMessage>
                </FormControl>
              </VStack>

              <Divider mb={6} />

              {/* ── Category + Severity + Alert Definition ── */}
              <VStack spacing={4} align="stretch" pb={6}>
                <FormControl isRequired isInvalid={!!createRuleErrors.category}>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Category
                  </FormLabel>
                  <OptionSelector
                    options={CATEGORIES}
                    value={rules.createForm.category ?? ""}
                    onChange={(v) => {
                      rules.setCreateForm({ ...rules.createForm, category: v });
                      if (v === "infrastructure") {
                        setCreateRuleScope("global");
                        setCreateRuleTenant("");
                        setCreateRuleErrors((prev) => {
                          const n = { ...prev };
                          delete n.category;
                          delete n.tenant;
                          return n;
                        });
                      } else {
                        setCreateRuleErrors((prev) => {
                          const n = { ...prev };
                          delete n.category;
                          return n;
                        });
                      }
                    }}
                  />
                  <FormErrorMessage>{createRuleErrors.category}</FormErrorMessage>
                </FormControl>
                <FormControl isRequired isInvalid={!!createRuleErrors.severity}>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Severity
                  </FormLabel>
                  <HStack spacing={2}>
                    {SEVERITIES.map((s) => {
                      const isActive = rules.createForm.severity === s;
                      const colors = s === "critical"
                        ? { activeBg: "red.100", activeBorder: "red.600", activeText: "red.700", hoverBg: "red.50" }
                        : s === "warning"
                        ? { activeBg: "yellow.100", activeBorder: "yellow.600", activeText: "yellow.700", hoverBg: "yellow.50" }
                        : { activeBg: "blue.100", activeBorder: "blue.600", activeText: "blue.700", hoverBg: "blue.50" };
                      return (
                        <Box
                          key={s}
                          as="button"
                          type="button"
                          flex="1"
                          py={2}
                          px={3}
                          fontSize="sm"
                          fontWeight="semibold"
                          textAlign="center"
                          cursor="pointer"
                          borderRadius="full"
                          borderWidth="2px"
                          borderColor={isActive ? colors.activeBorder : "ink.200"}
                          bg={isActive ? colors.activeBg : "surface"}
                          color={isActive ? colors.activeText : "ink.500"}
                          _hover={{ bg: isActive ? colors.activeBg : colors.hoverBg, borderColor: colors.activeBorder }}
                          transition="all 0.15s"
                          onClick={() => { rules.setCreateForm({ ...rules.createForm, severity: s }); setCreateRuleErrors((prev) => { const n = { ...prev }; delete n.severity; return n; }); }}
                          textTransform="capitalize"
                        >
                          {s}
                        </Box>
                      );
                    })}
                  </HStack>
                  <FormErrorMessage>{createRuleErrors.severity}</FormErrorMessage>
                </FormControl>
                <FormControl>
                  <FormLabel fontWeight="semibold" fontSize="sm">Alert Definitions</FormLabel>
                  {(() => {
                    const cat = rules.createForm.category;
                    const sev = rules.createForm.severity;
                    const hasFilter = !!cat && !!sev;
                    const matchingDefs = activeAlertDefinitions.filter((d) =>
                      (!cat || d.category === cat) &&
                      (!sev || d.severity === sev)
                    );
                    return (
                      <Select
                        bg="surface"
                        value={createRuleDef}
                        isDisabled={!hasFilter}
                        onChange={(e) => setCreateRuleDef(e.target.value)}
                        placeholder={!hasFilter ? "Select Category and Severity first" : matchingDefs.length === 0 ? "No definitions match" : `${matchingDefs.length} alert definition${matchingDefs.length !== 1 ? "s" : ""} affected`}
                      >
                        {matchingDefs.map((d) => (
                          <option key={d.id} value={String(d.id)}>{d.name}</option>
                        ))}
                      </Select>
                    );
                  })()}
                </FormControl>
              </VStack>

              <Divider mb={6} />

              {/* ── Scope ── */}
              <VStack spacing={4} align="stretch" pb={6}>
                <FormControl isRequired isInvalid={!!createRuleErrors.scope}>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Scope
                  </FormLabel>
                  {rules.createForm.category === "infrastructure" ? (
                    <>
                      <Select value="global" isDisabled bg="ink.50">
                        <option value="global">Global</option>
                      </Select>

                    </>
                  ) : (
                    <Select
                      value={createRuleScope}
                      onChange={(e) => {
                        setCreateRuleScope(e.target.value as "" | "global" | "specific_tenant");
                        setCreateRuleTenant("");
                        setCreateRuleErrors((prev) => {
                          const n = { ...prev };
                          delete n.scope;
                          delete n.tenant;
                          return n;
                        });
                      }}
                      bg="surface"
                      placeholder="Select scope"
                    >
                      <option value="global">Global</option>
                      <option value="specific_tenant">Specific {INSTITUTION}</option>
                    </Select>
                  )}
                  <FormErrorMessage>{createRuleErrors.scope}</FormErrorMessage>
                </FormControl>
                {rules.createForm.category !== "infrastructure" && createRuleScope === "specific_tenant" && (
                  <FormControl isRequired isInvalid={!!createRuleErrors.tenant}>
                    <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                      Target {INSTITUTION}
                    </FormLabel>
                    <Select
                      value={createRuleTenant}
                      onChange={(e) => { setCreateRuleTenant(e.target.value); if (e.target.value) setCreateRuleErrors((prev) => { const n = { ...prev }; delete n.tenant; return n; }); }}
                      bg="surface"
                      placeholder={`Select ${INSTITUTION.toLowerCase()}`}
                      isDisabled={isLoadingTenants}
                    >
                      {tenants.map((t) => (
                        <option key={t.tenant_id} value={t.tenant_id}>{t.organisation || t.tenant_id}</option>
                      ))}
                    </Select>
                    <FormErrorMessage>{createRuleErrors.tenant}</FormErrorMessage>
                  </FormControl>
                )}
              </VStack>

              <Divider mb={6} />

              {/* ── Delivery Channel ── */}
              <VStack spacing={2} align="stretch" pb={6}>
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Delivery Channel
                  </FormLabel>
                  <Box
                    bg="ink.50"
                    border="1px solid"
                    borderColor="ink.200"
                    borderRadius="md"
                    px={4}
                    py={3}
                    cursor="not-allowed"
                  >
                    <HStack spacing={2}>
                      <LockIcon color="ink.400" boxSize={3} />
                      <Text fontSize="sm" color="ink.400" fontWeight="medium">Email</Text>
                    </HStack>
                  </Box>
                  <Text fontSize="xs" color="ink.500" mt={1}>Email delivery is automatically configured. Additional channels coming soon.</Text>
                </FormControl>
              </VStack>

            </VStack>
          </DrawerBody>
          <DrawerFooter borderTopWidth="1px" borderColor="ink.200">
            <Button variant="outline" mr={3} onClick={() => { rules.closeCreate(); resetCreateRuleExtras(); }} isDisabled={rules.isCreating}>Cancel</Button>
            <Button colorScheme="orange" onClick={validateAndCreate} isLoading={rules.isCreating} loadingText="Saving...">Save Routing Rule</Button>
          </DrawerFooter>
        </DrawerContent>
      </Drawer>

      {/* ── View Routing Rule Drawer ── */}
      <Drawer isOpen={rules.isViewOpen} onClose={rules.closeView} placement="right" size="md">
        <DrawerOverlay />
        <DrawerContent>
          <DrawerCloseButton />
          <DrawerHeader borderBottomWidth="1px" borderColor="ink.200">
            <Text fontSize="lg" fontWeight="bold">View Routing Rule</Text>
          </DrawerHeader>
          <DrawerBody py={6}>
            {rules.viewItem && (() => {
              const item = rules.viewItem;
              const firstName = item.alert_names?.[0];
              const linkedDef = firstName
                ? (defs.definitions.find((d) => d.name === firstName) ?? null)
                : null;
              const category = item.category ?? linkedDef?.category ?? null;
              const severity = item.severity ?? linkedDef?.severity ?? null;
              const sevColors =
                severity === "critical" ? { bg: "red.100", color: "red.700", border: "red.300" }
                : severity === "warning" ? { bg: "yellow.100", color: "yellow.700", border: "yellow.300" }
                : severity === "info" ? { bg: "blue.100", color: "blue.700", border: "blue.300" }
                : { bg: "ink.100", color: "ink.600", border: "ink.300" };
              const catColor = category === "application" ? "orange" : category === "infrastructure" ? "purple" : "gray";
              return (
                <VStack spacing={0} align="stretch">

                  {/* Rule Name */}
                  <Box pb={5}>
                    <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={1}>Rule Name</Text>
                    <Text fontWeight="semibold" fontSize="sm" color="ink.800">{item.rule_name ?? item.receiver_name}</Text>
                  </Box>

                  <Divider mb={5} />

                  {/* Category + Severity */}
                  <SimpleGrid columns={2} spacing={5} pb={5}>
                    <Box>
                      <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={2}>Category</Text>
                      {category ? (
                        <Badge colorScheme={catColor} variant="subtle" textTransform="capitalize" fontSize="xs" px={2} py={0.5} borderRadius="full">{category}</Badge>
                      ) : (
                        <Text fontSize="sm" color="ink.400">—</Text>
                      )}
                    </Box>
                    <Box>
                      <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={2}>Severity</Text>
                      {severity ? (
                        <Box
                          display="inline-block"
                          bg={sevColors.bg}
                          color={sevColors.color}
                          fontSize="xs"
                          fontWeight="semibold"
                          px={2}
                          py={0.5}
                          borderRadius="full"
                          textTransform="capitalize"
                          border="1px solid"
                          borderColor={sevColors.border}
                        >{severity}</Box>
                      ) : (
                        <Text fontSize="sm" color="ink.400">—</Text>
                      )}
                    </Box>
                  </SimpleGrid>

                  {/* Alert Definition */}
                  <Box pb={5}>
                    <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={2}>Alert Definition</Text>
                    {item.alert_names && item.alert_names.length > 0 ? (
                      <VStack spacing={1} align="stretch">
                        {item.alert_names.map((name) => (
                          <Text key={name} fontSize="sm" color="ink.700">{name}</Text>
                        ))}
                      </VStack>
                    ) : (() => {
                      const matchCount = defs.definitions.filter(
                        (d) => (!category || d.category === category) && (!severity || d.severity === severity)
                      ).length;
                      const hasFilter = category || severity;
                      return (
                        <HStack spacing={2}>
                          <Text fontSize="sm" color="ink.500">
                            {hasFilter
                              ? `All matching definitions`
                              : "All definitions"}
                          </Text>
                          {matchCount > 0 && (
                            <Badge colorScheme="gray" variant="subtle" fontSize="xs">{matchCount}</Badge>
                          )}
                        </HStack>
                      );
                    })()}
                  </Box>

                  <Divider mb={5} />

                  {/* Scope */}
                  <Box pb={5}>
                    <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={2}>Scope</Text>
                    {item.tenant ? (
                      <HStack spacing={1.5}>
                        <Text fontSize="sm" color="ink.700" fontWeight="medium">Specific Tenant</Text>
                        <Text fontSize="sm" color="ink.400">—</Text>
                        <Badge colorScheme="purple" variant="subtle" textTransform="none" fontSize="xs">{item.tenant}</Badge>
                      </HStack>
                    ) : (
                      <HStack spacing={1.5}>
                        <Badge colorScheme="gray" variant="subtle" fontSize="xs" textTransform="none">Global</Badge>
                        <Text fontSize="xs" color="ink.400">All tenants</Text>
                      </HStack>
                    )}
                  </Box>

                  {/* Notify — only show when there is meaningful recipient info */}
                  {((item.rbac_role && item.tenant) || (item.email_to && item.email_to.length > 0)) && (
                    <Box pb={5}>
                      <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={2}>Notify</Text>
                      {item.rbac_role && item.tenant ? (
                        <HStack spacing={1.5}>
                          <Badge colorScheme="blue" variant="subtle" fontSize="xs" textTransform="capitalize">{item.rbac_role}</Badge>
                          <Text fontSize="sm" color="ink.400">—</Text>
                          <Text fontSize="sm" color="ink.600" fontWeight="medium">{item.tenant}</Text>
                        </HStack>
                      ) : (
                        <Wrap spacing={1}>
                          {(item.email_to ?? []).map((e) => (
                            <WrapItem key={e}><Badge colorScheme="blue" variant="subtle" fontSize="xs">{e}</Badge></WrapItem>
                          ))}
                        </Wrap>
                      )}
                    </Box>
                  )}

                  <Divider mb={5} />

                  {/* Delivery Channel */}
                  <Box pb={5}>
                    <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={2}>Delivery Channel</Text>
                    <HStack spacing={2}>
                      <LockIcon color="ink.400" boxSize={3} />
                      <Text fontSize="sm" color="ink.700" fontWeight="medium">Email</Text>
                    </HStack>
                  </Box>

                  {/* Status */}
                  <Box>
                    <Text fontWeight="semibold" color="ink.500" fontSize="xs" textTransform="uppercase" letterSpacing="wide" mb={2}>Status</Text>
                    <Badge
                      colorScheme={item.enabled ? "green" : "gray"}
                      variant="subtle"
                      fontSize="xs"
                      px={2}
                      py={0.5}
                      borderRadius="full"
                    >{item.enabled ? "Active" : "Inactive"}</Badge>
                  </Box>

                </VStack>
              );
            })()}
          </DrawerBody>
          <DrawerFooter borderTopWidth="1px" borderColor="ink.200">
            <Button variant="outline" mr={3} onClick={() => {
                rules.closeView();
                if (rules.viewItem) {
                  defs.fetchDefinitions();
                  resetEditRuleExtras();
                  initEditRuleExtras(rules.viewItem);
                  rules.openUpdate(rules.viewItem);
                }
              }}>Edit</Button>
            <Button onClick={rules.closeView}>Close</Button>
          </DrawerFooter>
        </DrawerContent>
      </Drawer>

      {/* ── Update Routing Rule Drawer ── */}
      <Drawer isOpen={rules.isUpdateOpen} onClose={() => { rules.closeUpdate(); resetEditRuleExtras(); }} placement="right" size="md">
        <DrawerOverlay />
        <DrawerContent>
          <DrawerCloseButton />
          <DrawerHeader borderBottomWidth="1px" borderColor="ink.200">
            <Text fontSize="lg" fontWeight="bold">Edit Routing Rule</Text>
          </DrawerHeader>
          <DrawerBody py={6}>
            <VStack spacing={0} align="stretch">

              {/* ── Rule Name ── */}
              <VStack spacing={4} align="stretch" pb={6}>
                <FormControl isRequired isInvalid={!!editRuleErrors.ruleName}>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Rule Name
                  </FormLabel>
                  <Input
                    value={rules.updateForm.rule_name ?? ""}
                    onChange={(e) => {
                      rules.setUpdateForm({ ...rules.updateForm, rule_name: e.target.value });
                      if (e.target.value.trim()) setEditRuleErrors((prev) => { const n = { ...prev }; delete n.ruleName; return n; });
                    }}
                    bg="surface"
                    placeholder="e.g. Route Critical ASR Alerts"
                  />
                  <FormErrorMessage>{editRuleErrors.ruleName}</FormErrorMessage>
                </FormControl>
              </VStack>

              <Divider mb={6} />

              {/* ── Category + Severity + Alert Definition ── */}
              <VStack spacing={4} align="stretch" pb={6}>
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Category
                  </FormLabel>
                  <OptionSelector
                    options={CATEGORIES}
                    value={editRuleCategory}
                    onChange={(v) => {
                      setEditRuleCategory(v);
                      setEditRuleDef("");
                      if (v === "infrastructure") {
                        setEditRuleScope("global");
                        rules.setUpdateForm({
                          ...rules.updateForm,
                          category: v || null,
                          alert_names: null,
                          tenant: null,
                        });
                        setEditRuleErrors((prev) => {
                          const n = { ...prev };
                          delete n.tenant;
                          return n;
                        });
                      } else {
                        rules.setUpdateForm({ ...rules.updateForm, category: v || null, alert_names: null });
                      }
                    }}
                  />
                </FormControl>
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Severity
                  </FormLabel>
                  <HStack spacing={2}>
                    {SEVERITIES.map((s) => {
                      const isActive = editRuleSeverity === s;
                      const colors = s === "critical"
                        ? { activeBg: "red.100", activeBorder: "red.600", activeText: "red.700", hoverBg: "red.50" }
                        : s === "warning"
                        ? { activeBg: "yellow.100", activeBorder: "yellow.600", activeText: "yellow.700", hoverBg: "yellow.50" }
                        : { activeBg: "blue.100", activeBorder: "blue.600", activeText: "blue.700", hoverBg: "blue.50" };
                      return (
                        <Box
                          key={s}
                          as="button"
                          type="button"
                          flex="1"
                          py={2}
                          px={3}
                          fontSize="sm"
                          fontWeight="semibold"
                          textAlign="center"
                          cursor="pointer"
                          borderRadius="full"
                          borderWidth="2px"
                          borderColor={isActive ? colors.activeBorder : "ink.200"}
                          bg={isActive ? colors.activeBg : "surface"}
                          color={isActive ? colors.activeText : "ink.500"}
                          _hover={{ bg: isActive ? colors.activeBg : colors.hoverBg, borderColor: colors.activeBorder }}
                          transition="all 0.15s"
                          onClick={() => {
                            setEditRuleSeverity(s);
                            setEditRuleDef("");
                            rules.setUpdateForm({ ...rules.updateForm, severity: s, alert_names: null });
                          }}
                          textTransform="capitalize"
                        >
                          {s}
                        </Box>
                      );
                    })}
                  </HStack>
                </FormControl>
                <FormControl>
                  <FormLabel fontWeight="semibold" fontSize="sm">Alert Definition</FormLabel>
                  {(() => {
                    const cat = editRuleCategory;
                    const sev = editRuleSeverity;
                    const filtered = activeAlertDefinitions.filter((d) =>
                      (!cat || d.category === cat) && (!sev || d.severity === sev)
                    );
                    const displayDefs = cat || sev ? filtered : activeAlertDefinitions;
                    return (
                      <Select
                        bg="surface"
                        value={editRuleDef}
                        onChange={(e) => {
                          setEditRuleDef(e.target.value);
                          const chosen = activeAlertDefinitions.find((d) => String(d.id) === e.target.value);
                          rules.setUpdateForm({
                            ...rules.updateForm,
                            alert_names: chosen ? [chosen.name] : null,
                            category: chosen ? chosen.category : (rules.updateForm.category ?? null),
                            severity: chosen ? chosen.severity : (rules.updateForm.severity ?? null),
                          });
                        }}
                        placeholder={displayDefs.length === 0 ? "No definitions match" : `${displayDefs.length} alert definition${displayDefs.length !== 1 ? "s" : ""} affected`}
                      >
                        {displayDefs.map((d) => (
                          <option key={d.id} value={String(d.id)}>{d.name}</option>
                        ))}
                      </Select>
                    );
                  })()}
                  <Text fontSize="xs" color="ink.500" mt={1}>Filter by category/severity, then select a specific definition (optional).</Text>
                </FormControl>
              </VStack>

              <Divider mb={6} />

              {/* ── Scope ── */}
              <VStack spacing={4} align="stretch" pb={6}>
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Scope
                  </FormLabel>
                  {editRuleCategory === "infrastructure" ? (
                    <>
                      <Select value="global" isDisabled bg="ink.50">
                        <option value="global">Global</option>
                      </Select>

                    </>
                  ) : (
                    <Select
                      value={editRuleScope}
                      onChange={(e) => {
                        const v = e.target.value as "global" | "specific_tenant";
                        setEditRuleScope(v);
                        if (v === "global") {
                          // Backend expects global scope to be expressed as tenant="" + rbac_role=ADMIN.
                          rules.setUpdateForm({ ...rules.updateForm, tenant: "", rbac_role: "ADMIN" });
                          setEditRuleErrors((prev) => { const n = { ...prev }; delete n.tenant; return n; });
                        } else {
                          rules.setUpdateForm({
                            ...rules.updateForm,
                            tenant: rules.updateItem?.tenant ?? "",
                            // Routing rules always use RBAC delivery with ADMIN.
                            rbac_role: "ADMIN",
                          });
                        }
                      }}
                      bg="surface"
                    >
                      <option value="global">Global</option>
                      <option value="specific_tenant">Specific {INSTITUTION}</option>
                    </Select>
                  )}
                </FormControl>
                {editRuleCategory !== "infrastructure" && editRuleScope === "specific_tenant" && (
                  <FormControl isRequired isInvalid={!!editRuleErrors.tenant}>
                    <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                      Target {INSTITUTION}
                    </FormLabel>
                    <Select
                      value={
                        tenants.find(
                          (t) =>
                            t.tenant_id === rules.updateForm.tenant || t.organisation === rules.updateForm.tenant
                        )?.tenant_id ?? rules.updateForm.tenant ?? ""
                      }
                      onChange={(e) => {
                        const selectedName =
                          tenants.find((t) => t.tenant_id === e.target.value)?.organisation ?? e.target.value;
                        rules.setUpdateForm({ ...rules.updateForm, tenant: e.target.value ? selectedName : null });
                        if (e.target.value) setEditRuleErrors((prev) => { const n = { ...prev }; delete n.tenant; return n; });
                      }}
                      bg="surface"
                      placeholder={`Select ${INSTITUTION.toLowerCase()}`}
                      isDisabled={isLoadingTenants}
                    >
                      {tenants.map((t) => (
                        <option key={t.tenant_id} value={t.tenant_id}>{t.organisation || t.tenant_id}</option>
                      ))}
                    </Select>
                    <FormErrorMessage>{editRuleErrors.tenant}</FormErrorMessage>
                  </FormControl>
                )}
              </VStack>

              <Divider mb={6} />

              {/* ── Delivery Channel ── */}
              <VStack spacing={2} align="stretch" pb={6}>
                <FormControl>
                  <FormLabel fontWeight="semibold" fontSize="sm">Delivery Channel</FormLabel>
                  <Box
                    bg="ink.50"
                    border="1px solid"
                    borderColor="ink.200"
                    borderRadius="md"
                    px={4}
                    py={3}
                    cursor="not-allowed"
                  >
                    <HStack spacing={2}>
                      <LockIcon color="ink.400" boxSize={3} />
                      <Text fontSize="sm" color="ink.400" fontWeight="medium">Email</Text>
                    </HStack>
                  </Box>
                  <Text fontSize="xs" color="ink.500" mt={1}>Email delivery is automatically configured. Additional channels coming soon.</Text>
                </FormControl>
              </VStack>

              <Divider mb={6} />

              {/* ── Status ── */}
              <VStack spacing={2} align="stretch">
                <FormControl isRequired>
                  <FormLabel fontWeight="semibold" fontSize="sm" requiredIndicator={FORM_REQUIRED_ASTERISK}>
                    Status
                  </FormLabel>
                  <HStack>
                    <Switch
                      isChecked={rules.updateForm.enabled ?? true}
                      onChange={(e) => rules.setUpdateForm({ ...rules.updateForm, enabled: e.target.checked })}
                      colorScheme="green"
                    />
                    <Text fontSize="sm">Enable this rule</Text>
                  </HStack>
                </FormControl>
              </VStack>

            </VStack>
          </DrawerBody>
          <DrawerFooter borderTopWidth="1px" borderColor="ink.200">
            <Button
              variant="outline"
              mr={3}
              onClick={() => { rules.closeUpdate(); resetEditRuleExtras(); }}
              isDisabled={rules.isUpdating}
            >
              Cancel
            </Button>
            <Button
              colorScheme="orange"
              isLoading={rules.isUpdating}
              loadingText="Saving..."
              onClick={() => {
                const errors: Record<string, string> = {};
                const isInfrastructure = editRuleCategory === "infrastructure";
                if (!rules.updateForm.rule_name?.trim()) errors.ruleName = "Rule name is required.";
                if (!isInfrastructure && editRuleScope === "specific_tenant" && !rules.updateForm.tenant) {
                  errors.tenant = `Please select a target ${INSTITUTION.toLowerCase()}.`;
                }
                setEditRuleErrors(errors);
                if (Object.keys(errors).length > 0) return;
                rules.handleUpdate(
                  isInfrastructure
                    ? { tenant: null }
                    : undefined
                );
              }}
            >
              Save Changes
            </Button>
          </DrawerFooter>
        </DrawerContent>
      </Drawer>

      {/* ── Delete Routing Rule Dialog ── */}
      <AlertDialog isOpen={rules.isDeleteOpen} leastDestructiveRef={ruleDeleteRef} onClose={rules.closeDelete}>
        <AlertDialogOverlay>
          <AlertDialogContent>
            <AlertDialogHeader fontSize="lg" fontWeight="bold">Delete Routing Rule</AlertDialogHeader>
            <AlertDialogBody><Text>Are you sure you want to delete &quot;{rules.deleteItem?.rule_name}&quot;? This action cannot be undone.</Text></AlertDialogBody>
            <AlertDialogFooter>
              <Button ref={ruleDeleteRef} onClick={rules.closeDelete} isDisabled={rules.isDeleting}>Cancel</Button>
              <Button colorScheme="red" onClick={rules.handleDelete} ml={3} isLoading={rules.isDeleting} loadingText="Deleting...">Delete</Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialogOverlay>
      </AlertDialog>
    </>
  );

  // ═══════════════════════════════════════════════
  //  ALERT HISTORY (read-only)
  // ═══════════════════════════════════════════════
  const renderAlertHistorySection = () => (
    <>
      {/* Same shell + filter toolbar pattern as Alert Definitions (Card, toolbar, Reset) */}
      <Card bg={cardBg} borderColor={cardBorder} borderWidth="1px" boxShadow="none">
        <CardBody>
          <DataTable
            layout="admin"
            items={sortedHistoryItems}
            columns={historyColumns}
            sort={historySort.sort}
            onSortChange={historySort.onSortChange}
            getRowKey={(row) => String(row.id)}
            onRowClick={history.openView}
            paginate="server"
            paginationPosition="top"
            pageSizeOptions={DEFAULT_PAGE_SIZE_OPTIONS}
            initialPageSize={history.pageSize}
            serverPagination={{
              page: history.currentPage,
              pageSize: history.pageSize,
              totalItems: history.total,
              onPageChange: history.goToPage,
              onPageSizeChange: history.setPageSize,
            }}
            isLoading={history.isLoading}
            loadingMessage="Loading alert history..."
            emptyMessage="No alert history yet. Triggered alerts will appear here once your alerting pipeline records them."
            noResultsMessage="No entries match the current filters."
            hasActiveFilters={history.hasActiveFilters}
            onClearFilters={() => history.clearFilters()}
            search={{
              value: history.searchQuery,
              onChange: history.setSearchQuery,
              placeholder: "Search alerts...",
              fields: ["name", "message"],
            }}
            filterDefs={[
              {
                id: "severity",
                label: "Severity",
                type: "select",
                param: "severity",
                value: history.filterSeverity,
                onChange: history.setFilterSeverity,
                options: [
                  { label: "Severity", value: "all" },
                  ...SEVERITIES.map((s) => ({
                    label: titleCase(s),
                    value: s,
                  })),
                ],
              },
              {
                id: "category",
                label: "Category",
                type: "select",
                param: "category",
                value: history.filterCategory,
                onChange: history.setFilterCategory,
                options: [
                  { label: "Category", value: "all" },
                  ...CATEGORIES.map((c) => ({
                    label: titleCase(c),
                    value: c,
                  })),
                ],
              },
              {
                id: "dateFrom",
                label: "From",
                type: "date",
                param: "from",
                value: history.dateFrom,
                onChange: history.setDateFrom,
                inputType: "date",
              },
              {
                id: "dateTo",
                label: "To",
                type: "date",
                param: "to",
                value: history.dateTo,
                onChange: history.setDateTo,
                inputType: "date",
              },
            ]}
          />
        </CardBody>
      </Card>

      <StandardModal
        isOpen={history.isViewOpen}
        onClose={history.closeView}
        size="lg"
        title={
          <>
            <Text fontSize="lg" fontWeight="bold">Alert event</Text>
            {history.viewItem ? (
              <Text fontSize="sm" fontWeight="normal" color="ink.600" mt={1} noOfLines={2}>
                {history.viewItem.alert_name}
              </Text>
            ) : null}
          </>
        }
        headerProps={{ borderBottomWidth: "1px", borderColor: "ink.200" }}
        bodyProps={{ py: 6 }}
        footerProps={{ borderTopWidth: "1px", borderColor: "ink.200" }}
        footer={<Button onClick={history.closeView}>Close</Button>}
      >
        {history.viewItem ? (
          <SimpleGrid columns={{ base: 1, md: 2 }} spacing={4}>
                {[
                  ["Category", titleCase(history.viewItem.category || "—")],
                  ["Severity", titleCase(history.viewItem.severity || "—")],
                  ["Status", (history.viewItem.status || "—").replaceAll("_", " ")],
                  ["Triggered", history.viewItem.triggered_at ?? "—"],
                  ["Resolved", history.viewItem.resolved_at ?? "—"],
                  ["Receiver", history.viewItem.receiver ?? "—"],
                  ["Notified", history.viewItem.notified_display || "—"],
                  [INSTITUTION, history.viewItem.tenant ?? "—"],
                  ["Recorded", history.viewItem.created_at ?? "—"],
                  ["Id", String(history.viewItem.id)],
                ].map(([label, val]) => (
                  <Box key={label}>
                    <Text fontSize="xs" fontWeight="bold" color="ink.500" textTransform="uppercase" letterSpacing="wider">
                      {label}
                    </Text>
                    <Text fontSize="sm" mt={1} wordBreak="break-word">{val}</Text>
                  </Box>
                ))}
          </SimpleGrid>
        ) : null}
      </StandardModal>
    </>
  );

  // ═══════════════════════════════════════════════
  //  MAIN RENDER — underline tabs with yellow indicator
  // ═══════════════════════════════════════════════
  return (
    <Box>
      <Tabs
        variant="unstyled"
        index={subTabIndex}
        onChange={setSubTabIndex}
        mb={6}
      >
        <TabList borderBottom="2px solid" borderColor="ink.200">
          {["Alert Definitions", "Alert Routing", "Alert History"].map(
            (label, idx) => (
              <Tab
                key={label}
                fontWeight="semibold"
                fontSize="md"
                color={subTabIndex === idx ? "ink.800" : "ink.500"}
                pb={3}
                px={5}
                position="relative"
                _after={{
                  content: '""',
                  position: "absolute",
                  bottom: "-2px",
                  left: 0,
                  right: 0,
                  height: "3px",
                  borderRadius: "3px 3px 0 0",
                  bg: subTabIndex === idx ? "orange.500" : "transparent",
                  transition: "background 0.2s",
                }}
                _hover={{ color: "ink.700" }}
                _focus={{ boxShadow: "none" }}
                transition="color 0.2s"
              >
                {label}
              </Tab>
            )
          )}
        </TabList>
        <TabPanels>
          <TabPanel px={0} pt={6}>{renderDefinitionsSection()}</TabPanel>
          <TabPanel px={0} pt={6}>
            <VStack spacing={8} align="stretch">
              {/* {renderReceiversSection()} */}
              {renderRoutingRulesSection()}
            </VStack>
          </TabPanel>
          <TabPanel px={0} pt={6}>{renderAlertHistorySection()}</TabPanel>
        </TabPanels>
      </Tabs>
    </Box>
  );
}
