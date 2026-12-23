import { Box, Text } from "@chakra-ui/react";
import { useQuery } from "@tanstack/react-query";
import React, { useMemo, useState } from "react";
import DataTable, { DEFAULT_PAGE_SIZE_OPTIONS, type DataTableColumn } from "../common/table";
import CreateButton from "../common/CreateButton";
import ManagementPageHeader from "../common/ManagementPageHeader";
import SkillViewDrawer from "./SkillViewDrawer";
import UploadSkillDrawer from "./UploadSkillDrawer";
import LoadErrorAlert from "../agentic/LoadErrorAlert";
import { ListCutNotice } from "../agentic/agenticDisplay";
import { OwnerCell, VisibilityBadge } from "../agentic/VisibilityControl";
import { useRegistryFilters } from "../agentic/useRegistryFilters";
import { listSkills, skillsKeys, type SkillListItem } from "../../services/skillsService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { fmtDate } from "../../utils/valueFormatters";

/** Built outside the component so the cell renderers are not recreated as nested components. */
function buildColumns(
  institutionName: ((tenantId: number | null) => string) | undefined,
): DataTableColumn<SkillListItem>[] {
  return [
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
      id: "owner",
      header: "Owner",
      grow: 1,
      truncate: false,
      cell: (s) => <OwnerCell owned={s.owned} tenantId={s.tenant_id} institutionName={institutionName} />,
    },
    {
      id: "visibility",
      header: "Visibility",
      grow: 1,
      truncate: false,
      // Another institution's skill is shared by definition, except in the adopter admin's view.
      cell: (s) =>
        s.tenant_id !== null ? <VisibilityBadge visibility={s.visibility} /> : null,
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
}

const OWNER_LABELS = {
  all: "All skills",
  mine: "My skills",
  shared: "Platform and shared",
};

type SkillsManagementProps = {
  /** tools.write: upload skills and versions, retire. */
  canManage: boolean;
  /** tools.publish: publish and deprecate versions, change visibility. */
  canPublish: boolean;
};

export default function SkillsManagement({ canManage, canPublish }: Readonly<SkillsManagementProps>) {
  const [search, setSearch] = useState("");
  const [isUploadOpen, setUploadOpen] = useState(false);
  const filters = useRegistryFilters(OWNER_LABELS);
  const { owner, tenantId } = filters;
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const skillsQuery = useQuery({
    queryKey: skillsKeys.list(owner, tenantId),
    queryFn: () => listSkills(owner, tenantId),
  });
  const skills = useMemo(() => skillsQuery.data?.items ?? [], [skillsQuery.data]);
  const selected = useMemo(() => skills.find((s) => s.id === selectedId) ?? null, [skills, selectedId]);
  // The institution's own skills; a global skill only by a platform admin; never another institution's.
  const mayChangeSelected = selected !== null && (selected.owned || (selected.tenant_id === null && filters.isAdmin));
  const institutionName = filters.isAdmin ? filters.institutionName : undefined;
  const columns = useMemo(() => buildColumns(institutionName), [institutionName]);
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
        description="Upload Markdown files of instructions that agents can use. Skills other institutions share are listed too."
        actions={
          canManage ? (
            <CreateButton onClick={() => setUploadOpen(true)}>Upload skill</CreateButton>
          ) : undefined
        }
      />
      <DataTable
        layout="admin"
        fillHeight
        items={filtered}
        columns={columns}
        getRowKey={(s) => s.id}
        onRowClick={(s) => setSelectedId(s.id)}
        rowAriaLabel={(s) => `Open skill ${s.name}`}
        showRowChevron
        isLoading={skillsQuery.isLoading}
        loadingMessage="Loading skills..."
        emptyMessage={
          canManage ? "No skills yet. Upload a .md file to add one." : "No skills yet."
        }
        emptyContent={
          loadError ? <LoadErrorAlert error={loadError} onRetry={() => void skillsQuery.refetch()} /> : undefined
        }
        noResultsMessage="No skills match your search."
        unfilteredCount={skills.length}
        hasActiveFilters={search.trim() !== "" || filters.isFiltered}
        onClearFilters={() => {
          setSearch("");
          filters.reset();
        }}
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
        filterDefs={filters.filterDefs}
        filterToolbarRightContent={
          skillsQuery.data?.truncated ? <ListCutNotice count={skills.length} what="skills" /> : undefined
        }
        autoColumnSort
      />
      {canManage ? (
        <UploadSkillDrawer isOpen={isUploadOpen} onClose={() => setUploadOpen(false)} />
      ) : null}
      <SkillViewDrawer
        skill={selected}
        onClose={() => setSelectedId(null)}
        canManage={canManage && mayChangeSelected}
        canPublish={canPublish && mayChangeSelected}
      />
    </Box>
  );
}
