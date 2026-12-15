import { Box, Text } from "@chakra-ui/react";
import { useQuery } from "@tanstack/react-query";
import React, { useMemo, useState } from "react";
import DataTable, { DEFAULT_PAGE_SIZE_OPTIONS, type DataTableColumn } from "../common/table";
import CreateButton from "../common/CreateButton";
import ManagementPageHeader from "../common/ManagementPageHeader";
import SkillViewDrawer from "./SkillViewDrawer";
import UploadSkillDrawer from "./UploadSkillDrawer";
import { listSkills, skillsKeys, type Skill } from "../../services/skillsService";
import { formatSkillSize } from "../../utils/skillMarkdown";
import { fmtDate } from "../../utils/valueFormatters";

const COLUMNS: DataTableColumn<Skill>[] = [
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
      <Text fontSize="sm" isTruncated title={s.description}>
        {s.description}
      </Text>
    ),
  },
  {
    id: "file",
    header: "File",
    grow: 2,
    cell: (s) => (
      <Text fontSize="sm" fontFamily="mono" isTruncated title={s.file_name}>
        {s.file_name}
      </Text>
    ),
  },
  {
    id: "size",
    header: "Size",
    grow: 1,
    align: "right",
    sortable: true,
    sortAccessor: (s) => s.size_bytes,
    cell: (s) => <Text fontSize="sm">{formatSkillSize(s.size_bytes)}</Text>,
  },
  {
    id: "uploaded",
    header: "Uploaded",
    grow: 2,
    sortable: true,
    sortAccessor: (s) => s.created_at,
    cell: (s) => <Text fontSize="sm">{fmtDate(s.created_at)}</Text>,
  },
];

type SkillsManagementProps = { canManage: boolean };

export default function SkillsManagement({ canManage }: Readonly<SkillsManagementProps>) {
  const [search, setSearch] = useState("");
  const [isUploadOpen, setUploadOpen] = useState(false);
  const [selected, setSelected] = useState<Skill | null>(null);

  const skillsQuery = useQuery({ queryKey: skillsKeys.all, queryFn: listSkills });
  const skills = useMemo(() => skillsQuery.data ?? [], [skillsQuery.data]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return q
      ? skills.filter(
          (s) => s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q),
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
      <DataTable
        layout="admin"
        fillHeight
        items={filtered}
        columns={COLUMNS}
        getRowKey={(s) => s.id}
        onRowClick={setSelected}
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
      <SkillViewDrawer skill={selected} onClose={() => setSelected(null)} canManage={canManage} />
    </Box>
  );
}
