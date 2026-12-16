import { Box, Text } from "@chakra-ui/react";
import { useQuery } from "@tanstack/react-query";
import React, { useMemo, useState } from "react";
import DataTable, { DEFAULT_PAGE_SIZE_OPTIONS, type DataTableColumn } from "../common/table";
import CreateButton from "../common/CreateButton";
import ManagementPageHeader from "../common/ManagementPageHeader";
import SkillViewDrawer from "./SkillViewDrawer";
import UploadSkillDrawer from "./UploadSkillDrawer";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import { listSkills, skillsKeys, type SkillListItem } from "../../services/skillsService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { fmtDate } from "../../utils/valueFormatters";
import { useAuth } from "../../hooks/useAuth";
import { isPlatformAdminUser } from "../../utils/rbac";

const COLUMNS: DataTableColumn<SkillListItem>[] = [
  {
    id: "name",
    header: "Name",
    grow: 2,
    sortable: true,
    sortAccessor: (s) => s.name,
    cell: (s) => (
      <Text fontSize="sm" fontWeight="medium" isTruncated>
        {s.name}
      </Text>
    ),
  },
  {
    id: "description",
    header: "Description",
    grow: 5,
    cell: (s) => (
      <Text fontSize="sm" isTruncated title={s.description ?? undefined}>
        {s.description}
      </Text>
    ),
  },
  {
    id: "published",
    header: "Published",
    grow: 1,
    cell: (s) =>
      s.latest_published_version === null ? (
        <Text fontSize="sm" color="ink.500">
          None
        </Text>
      ) : (
        <Text fontSize="sm">{`v${s.latest_published_version}`}</Text>
      ),
  },
  {
    id: "latest",
    header: "Latest",
    grow: 1,
    sortable: true,
    sortAccessor: (s) => s.latest_version ?? 0,
    cell: (s) => <Text fontSize="sm">{s.latest_version === null ? "" : `v${s.latest_version}`}</Text>,
  },
  {
    id: "scope",
    header: "Scope",
    grow: 1,
    cell: (s) => <Text fontSize="sm">{s.tenant_id === null ? "Global" : "Organization"}</Text>,
  },
  {
    id: "updated",
    header: "Updated",
    grow: 2,
    sortable: true,
    sortAccessor: (s) => s.updated_at,
    cell: (s) => <Text fontSize="sm">{fmtDate(s.updated_at)}</Text>,
  },
];

type SkillsManagementProps = { canManage: boolean };

export default function SkillsManagement({ canManage }: Readonly<SkillsManagementProps>) {
  const [search, setSearch] = useState("");
  const [isUploadOpen, setUploadOpen] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const { user } = useAuth();

  const skillsQuery = useQuery({ queryKey: skillsKeys.all, queryFn: listSkills });
  const skills = useMemo(() => skillsQuery.data ?? [], [skillsQuery.data]);
  const selected = useMemo(() => skills.find((s) => s.id === selectedId) ?? null, [skills, selectedId]);
  // Only a platform admin may change a global skill.
  const canManageSelected = canManage && (selected?.tenant_id !== null || isPlatformAdminUser(user?.roles));
  const loadError = skillsQuery.isError ? parseAgenticError(skillsQuery.error, "Could not load skills.") : null;
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return q
      ? skills.filter(
          (s) => s.name.toLowerCase().includes(q) || (s.description ?? "").toLowerCase().includes(q),
        )
      : skills;
  }, [skills, search]);

  return (
    <Box display="flex" flexDirection="column" minH={0}>
      <ManagementPageHeader
        crumbs={false}
        title="Skills"
        description="Upload Markdown files of instructions that agents can use."
        actions={
          canManage ? (
            <CreateButton onClick={() => setUploadOpen(true)}>Upload skill</CreateButton>
          ) : undefined
        }
      />
      {loadError ? <ApiErrorAlert error={loadError} title="Could not load skills" /> : null}
      <DataTable
        layout="admin"
        fillHeight
        items={filtered}
        columns={COLUMNS}
        getRowKey={(s) => s.id}
        onRowClick={(s) => setSelectedId(s.id)}
        rowAriaLabel={(s) => `Open skill ${s.name}`}
        showRowChevron
        isLoading={skillsQuery.isLoading}
        loadingMessage="Loading skills..."
        emptyMessage={
          canManage ? "No skills yet. Upload a .md file to add one." : "No skills yet."
        }
        noResultsMessage="No skills match your search."
        unfilteredCount={skills.length}
        hasActiveFilters={search.trim() !== ""}
        onClearFilters={() => setSearch("")}
        paginate="client"
        paginationPosition="bottom"
        pageSizeOptions={DEFAULT_PAGE_SIZE_OPTIONS}
        search={{
          label: "Search",
          value: search,
          onChange: setSearch,
          placeholder: "Search by name or description",
          fields: ["name", "description"],
          width: { base: "full", sm: "280px" },
        }}
        autoColumnSort
      />
      {canManage ? (
        <UploadSkillDrawer isOpen={isUploadOpen} onClose={() => setUploadOpen(false)} />
      ) : null}
      <SkillViewDrawer skill={selected} onClose={() => setSelectedId(null)} canManage={canManageSelected} />
    </Box>
  );
}
