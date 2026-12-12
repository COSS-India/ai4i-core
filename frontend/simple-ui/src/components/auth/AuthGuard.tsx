/**
 * Authentication guard component - protects routes and redirects to auth page if not authenticated
 */
import React, { useEffect } from 'react';
import { useRouter } from 'next/router';
import { Center } from '@chakra-ui/react';
import LoadingSpinner from '../common/LoadingSpinner';
import { useAuth } from '../../hooks/useAuth';
import { canAccessNotificationsAlerts, canAccessUsageDashboard, canReadAgentRegistry, isPlatformAdminUser, isUsageViewerUser, userMayManageApiKeys } from '../../utils/rbac';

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
  '/agents', '/tools',
]);

// Routes that require ADMIN role
// Legacy Alerts Management removed — restore '/alerts-management' when re-enabling
const adminOnlyRoutes = new Set<string>([]);

// Platform ADMIN edits the catalog; Institution Admin manages its own subscriptions.
const notificationsAlertsRoutes = new Set(['/notifications-alerts']);

// Routes limited to Usage Dashboard eligible roles (Adopter Admin, Tenant Admin, platform ADMIN)
const usageDashboardRoutes = new Set(['/usage-dashboard']);

// Agentic framework: roles holding tools.read / agents.read.
const agenticRoutes = new Set(['/agents', '/tools']);

// Institution admins manage API keys (not self-service for plain USER role).
const apiKeyManagementRoutes = new Set(['/api-key-management']);

// Routes that allow anonymous access with limited functionality
// LLM try-it for anonymous users (replaces NMT as primary try-it surface)
const tryItRoutes = new Set(['/llm', '/nmt']);

// USAGE VIEWER is a restricted role — only these routes are reachable, everything
// else (including '/') redirects to the Usage Dashboard.
const usageViewerAllowedRoutes = new Set(['/usage-dashboard', '/profile']);

interface AuthGuardProps {
  children: React.ReactNode;
}

const AuthGuard: React.FC<AuthGuardProps> = ({ children }) => {
  const router = useRouter();
  const { isAuthenticated, isLoading, user } = useAuth();

  // Check if current route requires authentication
  const isProtectedRoute = matchesRouteSet(router.pathname, protectedRoutes);
  const isAdminOnlyRoute = matchesRouteSet(router.pathname, adminOnlyRoutes);
  const isUsageDashboardRoute = matchesRouteSet(router.pathname, usageDashboardRoutes);
  const isApiKeyManagementRoute = matchesRouteSet(router.pathname, apiKeyManagementRoutes);
  const isNotificationsAlertsRoute = matchesRouteSet(router.pathname, notificationsAlertsRoutes);
  const isTryItRoute = matchesRouteSet(router.pathname, tryItRoutes);
  const isAgenticRoute = matchesRouteSet(router.pathname, agenticRoutes);

  // Check if user is platform ADMIN
  const isAdmin = isPlatformAdminUser(user?.roles);
  const canAccessUsage = canAccessUsageDashboard(user?.roles);
  const canManageApiKeys = userMayManageApiKeys(user?.roles);
  const canAccessNotifications = canAccessNotificationsAlerts(user?.roles);
  const isUsageViewer = isUsageViewerUser(user?.roles);
  const canAccessAgentic = canReadAgentRegistry(user?.roles);
  const isBlockedForUsageViewer =
    isUsageViewer &&
    !Array.from(usageViewerAllowedRoutes).some((route) =>
      routeMatches(router.pathname, route),
    );

  // Redirect to auth page if accessing protected route without authentication
  // Allow access to try-it routes (like /nmt) for anonymous users
  useEffect(() => {
    if (!isLoading && isProtectedRoute && !isAuthenticated && !isTryItRoute) {
      console.log('AuthGuard: Protected route detected, user not authenticated, redirecting to /auth');
      router.push('/auth');
    }
  }, [isLoading, isProtectedRoute, isAuthenticated, isTryItRoute, router]);

  // Redirect non-ADMIN users away from admin-only routes
  useEffect(() => {
    if (!isLoading && isAdminOnlyRoute && (!isAuthenticated || !isAdmin)) {
      console.log('AuthGuard: Admin-only route detected, user is not ADMIN, redirecting to home');
      router.push('/');
    }
  }, [isLoading, isAdminOnlyRoute, isAuthenticated, isAdmin, router]);

  // Redirect users who can't reach Notifications & Alerts
  useEffect(() => {
    if (!isLoading && isNotificationsAlertsRoute && isAuthenticated && !canAccessNotifications) {
      router.push('/');
    }
  }, [isLoading, isNotificationsAlertsRoute, isAuthenticated, canAccessNotifications, router]);

  // Redirect roles without tools/agents read access
  useEffect(() => {
    if (!isLoading && isAgenticRoute && isAuthenticated && !canAccessAgentic) {
      router.push('/');
    }
  }, [isLoading, isAgenticRoute, isAuthenticated, canAccessAgentic, router]);

  // Redirect users without Usage Dashboard access
  useEffect(() => {
    if (!isLoading && isUsageDashboardRoute && isAuthenticated && !canAccessUsage) {
      console.log('AuthGuard: Usage dashboard route denied for current roles, redirecting to home');
      router.push('/');
    }
  }, [isLoading, isUsageDashboardRoute, isAuthenticated, canAccessUsage, router]);

  // Redirect users without API key management access
  useEffect(() => {
    if (!isLoading && isApiKeyManagementRoute && isAuthenticated && !canManageApiKeys) {
      router.push('/profile');
    }
  }, [isLoading, isApiKeyManagementRoute, isAuthenticated, canManageApiKeys, router]);

  // USAGE VIEWER is restricted to Usage Dashboard (and Profile) — redirect away from
  // any other route, including '/', which is otherwise unguarded.
  useEffect(() => {
    if (!isLoading && isAuthenticated && isBlockedForUsageViewer) {
      console.log('AuthGuard: Usage Viewer route not allowed, redirecting to usage dashboard');
      router.push('/usage-dashboard');
    }
  }, [isLoading, isAuthenticated, isBlockedForUsageViewer, router]);

  // Show loading spinner while checking auth
  if (isLoading) {
    return (
      <Center h="100vh">
        <LoadingSpinner size="xl" />
      </Center>
    );
  }

  // If protected route and not authenticated, don't render children (will redirect)
  // Allow try-it routes for anonymous users
  if (isProtectedRoute && !isAuthenticated && !isTryItRoute) {
    return null; // Will redirect via useEffect
  }

  // If admin-only route and user is not ADMIN, don't render children (will redirect)
  if (isAdminOnlyRoute && (!isAuthenticated || !isAdmin)) {
    return null; // Will redirect via useEffect
  }

  // If usage dashboard route and user lacks access, don't render children (will redirect)
  if (isUsageDashboardRoute && isAuthenticated && !canAccessUsage) {
    return null;
  }

  if (isApiKeyManagementRoute && isAuthenticated && !canManageApiKeys) {
    return null;
  }

  if (isNotificationsAlertsRoute && isAuthenticated && !canAccessNotifications) {
    return null;
  }

  if (isAgenticRoute && isAuthenticated && !canAccessAgentic) {
    return null;
  }

  // Usage Viewer on a non-allowed route — don't render children (will redirect)
  if (isAuthenticated && isBlockedForUsageViewer) {
    return null;
  }

  // Allow access if:
  // 1. User is authenticated, OR
  // 2. Route is not protected, OR
  // 3. Route is a try-it route (like /nmt for anonymous users)
  // 4. For admin-only routes, user must be ADMIN
  return <>{children}</>;
};

export default AuthGuard;
