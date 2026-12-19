import React from "react";
import AgenticPageShell from "../../components/agentic/AgenticPageShell";
import SkillsManagement from "../../components/skills/SkillsManagement";
import { useAuth } from "../../hooks/useAuth";
import { canManageAgentRegistry } from "../../utils/rbac";

const SkillsPage: React.FC = () => {
  const { user } = useAuth();
  return (
    <AgenticPageShell title="Skills" description="Skills agents can use" fillHeight>
      <SkillsManagement canManage={canManageAgentRegistry(user?.roles)} />
    </AgenticPageShell>
  );
};

export default SkillsPage;
