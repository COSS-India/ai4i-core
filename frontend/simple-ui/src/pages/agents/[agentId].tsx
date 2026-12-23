import React from "react";
import { useRouter } from "next/router";
import AgenticPageShell from "../../components/agentic/AgenticPageShell";
import AgentDetail from "../../components/agents/AgentDetail";
import { useAuth } from "../../hooks/useAuth";
import { AgenticPermission, hasPermission } from "../../utils/rbac";

const AgentPage: React.FC = () => {
  const router = useRouter();
  const { user } = useAuth();
  const agentId = typeof router.query.agentId === "string" ? router.query.agentId : "";
  return (
    <AgenticPageShell title="Agent" description="Agent versions and playground">
      {agentId ? (
        <AgentDetail
          key={agentId}
          agentId={agentId}
          canManage={hasPermission(user?.permissions, AgenticPermission.agentsWrite)}
          canPublish={hasPermission(user?.permissions, AgenticPermission.agentsPublish)}
          canRun={hasPermission(user?.permissions, AgenticPermission.agentsRun)}
        />
      ) : null}
    </AgenticPageShell>
  );
};

export default AgentPage;
