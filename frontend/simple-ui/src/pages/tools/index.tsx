import React from "react";
import AgenticPageShell from "../../components/agentic/AgenticPageShell";
import ToolServersManagement from "../../components/tools/ToolServersManagement";
import { useAuth } from "../../hooks/useAuth";
import { AgenticPermission, hasPermission } from "../../utils/rbac";

const ToolsPage: React.FC = () => {
  const { user } = useAuth();
  return (
    <AgenticPageShell
      title="Tools"
      description="Tool servers and the tool versions agents can call"
      fillHeight
    >
      <ToolServersManagement
        canManage={hasPermission(user?.permissions, AgenticPermission.toolsWrite)}
        canPublish={hasPermission(user?.permissions, AgenticPermission.toolsPublish)}
      />
    </AgenticPageShell>
  );
};

export default ToolsPage;
