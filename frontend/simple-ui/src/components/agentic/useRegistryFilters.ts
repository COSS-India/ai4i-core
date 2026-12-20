import { useCallback, useMemo, useState } from "react";
import type { DataTableFilterDef } from "../common/table";
import type { OwnerFilter } from "../../services/agentRegistryService";
import { useAuth } from "../../hooks/useAuth";
import { useTenantsList } from "../../hooks/useTenantsList";
import { isPlatformAdminUser } from "../../utils/rbac";

type OwnerLabels = Record<Exclude<OwnerFilter, "every">, string>;

const TENANT_VALUES: readonly OwnerFilter[] = ["all", "mine", "shared"];
const ADMIN_VALUES: readonly OwnerFilter[] = [...TENANT_VALUES, "every"];

/**
 * Toolbar state for the Tools, Agents and Skills lists: whose items to show
 * and, for the adopter admin, every institution's (private ones included),
 * optionally one institution's. Institution names come from the tenant
 * directory, which only the admin loads.
 */
export function useRegistryFilters(labels: OwnerLabels) {
  const { user } = useAuth();
  const isAdmin = isPlatformAdminUser(user?.roles);
  const [owner, setOwner] = useState<OwnerFilter>("all");
  const [institution, setInstitution] = useState("");
  const tenantsQuery = useTenantsList({ enabled: isAdmin });

  const institutionNames = useMemo(
    () => new Map((tenantsQuery.data?.tenants ?? []).map((t) => [Number(t.tenant_id), t.organisation])),
    [tenantsQuery.data],
  );

  const filterDefs = useMemo<DataTableFilterDef[]>(() => {
    const values = isAdmin ? ADMIN_VALUES : TENANT_VALUES;
    const defs: DataTableFilterDef[] = [
      {
        id: "owner",
        label: "Show",
        hideLabel: true,
        param: "owner",
        type: "select",
        value: owner,
        onChange: (v) => {
          setOwner(values.find((x) => x === v) ?? "all");
          setInstitution("");
        },
        options: values.map((v) => ({ label: v === "every" ? "All institutions" : labels[v], value: v })),
      },
    ];
    if (owner === "every") {
      defs.push({
        id: "institution",
        label: "Institution",
        hideLabel: true,
        param: "tenant_id",
        type: "select",
        value: institution,
        onChange: setInstitution,
        options: [
          { label: "Every institution", value: "" },
          ...[...institutionNames.entries()]
            .sort((a, b) => a[1].localeCompare(b[1]))
            .map(([id, name]) => ({ label: name, value: String(id) })),
        ],
      });
    }
    return defs;
  }, [isAdmin, owner, institution, institutionNames, labels]);

  const institutionName = useCallback(
    (tenantId: number | null) =>
      tenantId === null ? "Platform" : (institutionNames.get(tenantId) ?? `Institution ${tenantId}`),
    [institutionNames],
  );

  return {
    owner,
    /** With owner "every": the one institution chosen, if any. */
    tenantId: owner === "every" && institution ? Number(institution) : undefined,
    filterDefs,
    isFiltered: owner !== "all",
    reset: () => {
      setOwner("all");
      setInstitution("");
    },
    isAdmin,
    /** Institution name for a row's tenant_id (admin only; "Platform" for platform-wide items). */
    institutionName,
  };
}
