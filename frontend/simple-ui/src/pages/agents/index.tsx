import React from "react";
import AgenticPageShell from "../../components/agentic/AgenticPageShell";
import AgentsManagement from "../../components/agents/AgentsManagement";
import { useAuth } from "../../hooks/useAuth";
import { canManageAgentRegistry } from "../../utils/rbac";

const AgentsPage: React.FC = () => {
  const { user } = useAuth();
  return (
    <AgenticPageShell title="Agents" description="Agents, their versions and the playground" fillHeight>
      <AgentsManagement canManage={canManageAgentRegistry(user?.roles)} />
    </AgenticPageShell>
  );
};

export default AgentsPage;
