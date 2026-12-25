/**
 * Authentication guard component - protects routes and redirects to auth page if not authenticated
 */
import React, { useEffect } from 'react';
import { useRouter } from 'next/router';
import { Center } from '@chakra-ui/react';
import LoadingSpinner from '../common/LoadingSpinner';
import { useAuth } from '../../hooks/useAuth';
import { canAccessNotificationsAlerts, canAccessUsageDashboard, canReadAgents, canReadTools, isPlatformAdminUser, isUsageViewerUser, userMayManageApiKeys } from '../../utils/rbac';

function routeMatches(pathname: string, route: string): boolean {
  if (route === "/") return pathname === "/";
  return pathname === route || pathname.startsWith(`${route}/`);
}

function matchesRouteSet(pathname: string, routes: Set<string>): boolean {
  return Array.from(routes).some((route) => routeMatches(pathname, route));
}

// Routes that require authentication
// Note: /llm is excluded to allow anonymous "try-it" access
const protectedRoutes = new Set([
  '/asr', '/tts', '/pipeline', '/pipeline-builder', '/model-management',
  '/services-management', '/institution-management', '/api-key-management', '/profile',
  '/logs', '/usage-dashboard', '/traces',
  // Restore '/alerts-management' when re-enabling UI
  '/policy-management',
  '/notifications-alerts',
  '/agents', '/tools', '/skills',
]);

// Routes that require ADMIN role
// Legacy Alerts Management removed — restore '/alerts-management' when re-enabling
const adminOnlyRoutes = new Set<string>([]);

// Platform ADMIN edits the catalog; Institution Admin manages its own subscriptions.
const notificationsAlertsRoutes = new Set(['/notifications-alerts']);

// Routes limited to Usage Dashboard eligible roles (Adopter Admin, Tenant Admin, platform ADMIN)
const usageDashboardRoutes = new Set(['/usage-dashboard']);

// Agentic framework: roles holding tools.read / agents.read.
// Agentic pages: each needs the permission its sidebar entry needs.
const agentRoutes = new Set(['/agents']);
const toolRoutes = new Set(['/tools', '/skills']);

// Institution admins manage API keys (not self-service for plain USER role).
const apiKeyManagementRoutes = new Set(['/api-key-management']);

// Routes that allow anonymous access with limited functionality
// LLM try-it for anonymous users (replaces NMT as primary try-it surface)
const tryItRoutes = new Set(['/llm', '/nmt']);

// USAGE VIEWER is a restricted role — only these routes are reachable, everything
// else (including '/') redirects to the Usage Dashboard.
const usageViewerAllowedRoutes = new Set(['/usage-dashboard', '/profile']);

type Access = { roles?: string[]; permissions?: string[] };

// Gated routes: an authenticated user lacking the role or permission is sent to redirectTo.
// The route sets are disjoint, so at most one rule applies to a given path.
type AccessRule = {
  routes: Set<string>;
  allowed: (access: Access) => boolean;
  redirectTo: string;
};

const accessRules: AccessRule[] = [
  { routes: adminOnlyRoutes, allowed: ({ roles }) => isPlatformAdminUser(roles), redirectTo: '/' },
  { routes: notificationsAlertsRoutes, allowed: ({ roles }) => canAccessNotificationsAlerts(roles), redirectTo: '/' },
  { routes: agentRoutes, allowed: ({ permissions }) => canReadAgents(permissions), redirectTo: '/' },
  { routes: toolRoutes, allowed: ({ permissions }) => canReadTools(permissions), redirectTo: '/' },
  { routes: usageDashboardRoutes, allowed: ({ roles }) => canAccessUsageDashboard(roles), redirectTo: '/' },
  { routes: apiKeyManagementRoutes, allowed: ({ roles }) => userMayManageApiKeys(roles), redirectTo: '/profile' },
];

/** Where the guard must send the user for this path, or null when the page may render. */
function resolveRedirect(pathname: string, isAuthenticated: boolean, access: Access): string | null {
  const { roles } = access;
  if (!isAuthenticated) {
    // Try-it routes (like /llm, /nmt) stay reachable for anonymous users.
    if (matchesRouteSet(pathname, protectedRoutes) && !matchesRouteSet(pathname, tryItRoutes)) return '/auth';
    return matchesRouteSet(pathname, adminOnlyRoutes) ? '/' : null;
  }
  // USAGE VIEWER is restricted to Usage Dashboard (and Profile) — redirect away from
  // any other route, including '/', which is otherwise unguarded.
  if (isUsageViewerUser(roles) && !matchesRouteSet(pathname, usageViewerAllowedRoutes)) return '/usage-dashboard';
  const deniedBy = accessRules.find((rule) => matchesRouteSet(pathname, rule.routes) && !rule.allowed(access));
  return deniedBy ? deniedBy.redirectTo : null;
}

interface AuthGuardProps {
  children: React.ReactNode;
}

const AuthGuard: React.FC<AuthGuardProps> = ({ children }) => {
  const router = useRouter();
  const { isAuthenticated, isLoading, user } = useAuth();

  const redirectTo = isLoading
    ? null
    : resolveRedirect(router.pathname, isAuthenticated, { roles: user?.roles, permissions: user?.permissions });

  useEffect(() => {
    if (redirectTo) {
      console.log(`AuthGuard: access to ${router.pathname} denied, redirecting to ${redirectTo}`);
      router.push(redirectTo);
    }
  }, [redirectTo, router]);

  // Show loading spinner while checking auth
  if (isLoading) {
    return (
      <Center h="100vh">
        <LoadingSpinner size="xl" />
      </Center>
    );
  }

  // Don't render children while a redirect is pending.
  if (redirectTo) return null;

  return <>{children}</>;
};

export default AuthGuard;
