/** Shared RBAC role helpers for the simple-ui app. */

export function normalizeRole(role?: string | null): string {
  return (role ?? "").trim().toUpperCase().replaceAll("_", " ");
}

export function userHasRole(roles: string[] | undefined, target: string): boolean {
  const normalized = normalizeRole(target);
  return (roles ?? []).some((r) => normalizeRole(r) === normalized);
}

export function isTenantAdminUser(roles?: string[]): boolean {
  return userHasRole(roles, "TENANT ADMIN");
}

export function isPlatformAdminUser(roles?: string[]): boolean {
  return userHasRole(roles, "ADMIN");
}

/**
 * ADMIN or TENANT ADMIN — matches auth-service route gates for API key
 * create / update / delete (keys are managed per Application by institution admins).
 */
export function userMayManageApiKeys(roles?: string[] | null): boolean {
  return isPlatformAdminUser(roles ?? undefined) || isTenantAdminUser(roles ?? undefined);
}

/** Usage Viewer — restricted role, sees Usage Dashboard (and Profile) only. */
export function isUsageViewerUser(roles?: string[]): boolean {
  return userHasRole(roles, "USAGE VIEWER");
}

/** Tenant Admin without platform ADMIN — model registry is read-only. */
export function isRegistryReadOnlyUser(roles?: string[]): boolean {
  return isTenantAdminUser(roles) && !isPlatformAdminUser(roles);
}

/** Services Management is not available to tenant-scoped admins (platform ADMIN still can). */
export function canAccessServicesManagement(roles?: string[]): boolean {
  return !isRegistryReadOnlyUser(roles);
}

/**
 * Restricted roles whose entire nav surface is the Usage Dashboard (plus Profile).
 * Callers gate every other nav item off this.
 */
export function isUsageDashboardOnlyUser(roles?: string[]): boolean {
  return isUsageViewerUser(roles);
}

/** Usage Dashboard — platform ADMIN (adopter view), Tenant Admin, or Usage Viewer. */
export function canAccessUsageDashboard(roles?: string[]): boolean {
  if (!roles?.length) return false;
  return isDefaultAdminUser(roles) || isTenantAdminUser(roles) || isUsageViewerUser(roles);
}

/** Platform-wide metering tabs (tenant ranking, adoption) — ADMIN/MODERATOR only. */
export function canAccessPlatformMetering(roles?: string[]): boolean {
  return isPlatformAdminUser(roles) || userHasRole(roles, "MODERATOR");
}

/**
 * Platform ADMIN or Adopter Admin (MODERATOR): sees the admin-only Service List
 * columns (Tier, Created At, prices, Published On). Matches platform-core's
 * `is_platform_admin`, which decides who gets that data.
 */
export function seesAdminServiceListColumns(roles?: string[]): boolean {
  return isPlatformAdminUser(roles) || userHasRole(roles, "MODERATOR");
}

/**
 * Logs Dashboard adopter view: platform ADMIN or Adopter Admin (MODERATOR) see
 * logs across every institution, with the institution filter and the Error
 * field. Matches platform-core telemetry `_is_admin`, which decides that scope.
 */
export function seesAllInstitutionLogs(roles?: string[]): boolean {
  return isPlatformAdminUser(roles) || userHasRole(roles, "MODERATOR");
}

/** Default / platform ADMIN — adopter-wide metering view. */
export function isDefaultAdminUser(roles?: string[]): boolean {
  return isPlatformAdminUser(roles);
}

/** Adopter Admin (MODERATOR) without platform ADMIN. */
export function isAdopterAdminUser(roles?: string[]): boolean {
  return userHasRole(roles, "MODERATOR") && !isPlatformAdminUser(roles);
}

/**
 * Adopter-side institution managers: Default Admin (platform ADMIN) or Adopter Admin
 * (MODERATOR). They pick an institution, then manage users and applications there.
 */
export function isAdopterInstitutionManager(roles?: string[]): boolean {
  return isDefaultAdminUser(roles) || isAdopterAdminUser(roles);
}

/** Institution Management nav/page — platform ADMIN or Institution Admin only. */
export function canAccessInstitutionManagement(roles?: string[]): boolean {
  return isDefaultAdminUser(roles) || isTenantAdminUser(roles);
}

/**
 * Notifications & Alerts page — platform ADMIN edits the catalog; an
 * Institution Admin manages their own institution's subscriptions.
 */
export function canAccessNotificationsAlerts(roles?: string[]): boolean {
  return isPlatformAdminUser(roles) || isTenantAdminUser(roles);
}

/** Tenant Admin without platform ADMIN or MODERATOR. */
export function isTenantAdminOnlyUser(roles?: string[]): boolean {
  return isTenantAdminUser(roles) && !canAccessPlatformMetering(roles);
}

/**
 * Profile self-service account deletion — available to tenant-scoped USER,
 * TENANT ADMIN, USAGE VIEWER and Adopter Admin (MODERATOR) roles. Hidden for
 * platform ADMIN, GUEST, and MODERATOR paired with TENANT ADMIN.
 */
export function canSelfDeleteAccount(roles?: string[]): boolean {
  if (!roles?.length) return false;
  if (isPlatformAdminUser(roles)) return false;
  if (userHasRole(roles, "MODERATOR") && isTenantAdminUser(roles)) return false;
  if (userHasRole(roles, "GUEST")) return false;
  return (
    userHasRole(roles, "USER") ||
    isTenantAdminUser(roles) ||
    isUsageViewerUser(roles) ||
    userHasRole(roles, "MODERATOR")
  );
}

/** Profile User Details edit — guests cannot update their profile (API denies it). */
export function canEditOwnProfile(roles?: string[]): boolean {
  if (!roles?.length) return false;
  return !userHasRole(roles, "GUEST");
}

/** Change Password tab — hidden for shared Guest accounts. */
export function canChangeOwnPassword(roles?: string[]): boolean {
  if (!roles?.length) return false;
  return !userHasRole(roles, "GUEST");
}

export type MeteringRoleView = "adopter" | "tenant";

export interface MeteringRoleViewConfig {
  availableViews: MeteringRoleView[];
  defaultView: MeteringRoleView;
}

/** Resolve the single Usage Dashboard view for the signed-in role (no view toggle). */
export function getMeteringRoleViewConfig(roles?: string[]): MeteringRoleViewConfig {
  if (isTenantAdminOnlyUser(roles)) {
    return {
      availableViews: ["tenant"],
      defaultView: "tenant",
    };
  }
  return {
    availableViews: ["adopter"],
    defaultView: "adopter",
  };
}

/**
 * Agentic framework permissions (auth-service). The UI gates on the user's
 * permission names from GET /auth/me, never on role names, so a change to
 * which roles hold them needs no UI change.
 */
export const AgenticPermission = {
  toolsRead: "tools.read",
  toolsWrite: "tools.write",
  toolsPublish: "tools.publish",
  agentsRead: "agents.read",
  agentsWrite: "agents.write",
  agentsPublish: "agents.publish",
  agentsRun: "agents.run",
} as const;

export type AgenticPermissionName = (typeof AgenticPermission)[keyof typeof AgenticPermission];

export function hasPermission(permissions: readonly string[] | undefined, name: AgenticPermissionName): boolean {
  return Boolean(permissions?.includes(name));
}

/** Tools and skills pages (tools.read). */
export function canReadTools(permissions?: readonly string[]): boolean {
  return hasPermission(permissions, AgenticPermission.toolsRead);
}

/** Agents pages (agents.read). */
export function canReadAgents(permissions?: readonly string[]): boolean {
  return hasPermission(permissions, AgenticPermission.agentsRead);
}

/** Any agentic page. */
export function canReadAgentRegistry(permissions?: readonly string[]): boolean {
  return canReadTools(permissions) || canReadAgents(permissions);
}

/** PATCH /models/{id}/tool-capability: model.update at the edge and ADMIN in platform-core. */
export function canSetModelToolCapability(roles?: string[]): boolean {
  return isPlatformAdminUser(roles);
}
