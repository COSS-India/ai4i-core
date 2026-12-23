import React from "react";
import AgenticPageShell from "../../components/agentic/AgenticPageShell";
import SkillsManagement from "../../components/skills/SkillsManagement";
import { useAuth } from "../../hooks/useAuth";
import { AgenticPermission, hasPermission } from "../../utils/rbac";

const SkillsPage: React.FC = () => {
  const { user } = useAuth();
  return (
    <AgenticPageShell title="Skills" description="Skills agents can use" fillHeight>
      <SkillsManagement
        canManage={hasPermission(user?.permissions, AgenticPermission.toolsWrite)}
        canPublish={hasPermission(user?.permissions, AgenticPermission.toolsPublish)}
      />
    </AgenticPageShell>
  );
};

export default SkillsPage;
