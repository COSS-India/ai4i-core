import React from "react";
import { useRouter } from "next/router";
import AgenticPageShell from "../../components/agentic/AgenticPageShell";
import ToolServerDetail from "../../components/tools/ToolServerDetail";
import { useAuth } from "../../hooks/useAuth";
import { canManageAgentRegistry, isPlatformAdminUser } from "../../utils/rbac";

const ToolServerPage: React.FC = () => {
  const router = useRouter();
  const { user } = useAuth();
  const serverId = typeof router.query.serverId === "string" ? router.query.serverId : "";
  return (
    <AgenticPageShell title="Tool server" description="Tools discovered on a tool server">
      {serverId ? (
        <ToolServerDetail
          key={serverId}
          serverId={serverId}
          canManage={canManageAgentRegistry(user?.roles)}
          isPlatformAdmin={isPlatformAdminUser(user?.roles)}
        />
      ) : null}
    </AgenticPageShell>
  );
};

export default ToolServerPage;
