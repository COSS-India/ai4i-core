"""
SQLAlchemy ORM models for platform-core-service.

All tables live in the `ai4iplatform_core` database and share the single
`Base` declared here. The sub-packages (`model_management/`, `alert_management/`,
`pay_per_use/`) exist for organisation only — Alembic
autogenerate picks up everything that imports `Base`.

Import order:
  - Model first (FK dependency for Service).
  - Alert tables next — AlertDefinition before AlertAnnotation (FK), then
    NotificationReceiver before RoutingRule (FK), then AlertHistory (no FKs).
  - Pay-per-use tables last (Tier before TierQuota FK).
"""

from sqlalchemy.orm import declarative_base

Base = declarative_base()

# Model-management tables
from app.models.model_management.model import Model  # noqa: E402
from app.models.model_management.service import Service  # noqa: E402

# Alert-management tables (FK-ordered)
from app.models.alert_management.alert_definition import (  # noqa: E402
    AlertAnnotation,
    AlertDefinition,
)
from app.models.alert_management.notification_receiver import (  # noqa: E402
    NotificationReceiver,
)
from app.models.alert_management.routing_rule import RoutingRule  # noqa: E402
from app.models.alert_management.alert_history import AlertHistory  # noqa: E402

# Policy-management tables (Category before SubCategory before Policy FKs)
from app.models.policy_management.category import Category  # noqa: E402
from app.models.policy_management.sub_category import SubCategory  # noqa: E402
from app.models.policy_management.policy_type import PolicyType  # noqa: E402
from app.models.policy_management.policy import Policy  # noqa: E402
from app.models.policy_management.audit_log import PolicyAuditLog  # noqa: E402

# Notification-management tables (no cross-domain FKs; subscription after
# catalog for its FK)
from app.models.notification_management.config_notification_alert import (  # noqa: E402
    ConfigNotificationAlert,
)
from app.models.notification_management.tenant_notification_subscription import (  # noqa: E402
    TenantNotificationSubscription,
)
from app.models.notification_management.notification_alert_threshold import (  # noqa: E402
    NotificationAlertThreshold,
)
from app.models.notification_management.ledger_notification_alert import (  # noqa: E402
    LedgerNotificationAlert,
)
from app.models.notification_management.notification_alert_failure_log import (  # noqa: E402
    NotificationAlertFailureLog,
)

# Pay-per-use tables (Tier before TierQuota FK)
# Pay-per-use tables (InferenceType before the tables that FK to it;
# Tier before TierQuota/TenantTierAssignment FK)
from app.models.pay_per_use.inference_type import InferenceType  # noqa: E402
from app.models.pay_per_use.tier import Tier, TierQuota  # noqa: E402
from app.models.pay_per_use.quota_usage import QuotaUsage  # noqa: E402
from app.models.pay_per_use.budget_usage import BudgetUsage  # noqa: E402
# Range-partitioned (usage_events by day, daily_usage by month); the partitions
# themselves are DDL (pay_per_use/partitioning.py)
from app.models.pay_per_use.usage_event import UsageEvent  # noqa: E402
from app.models.pay_per_use.daily_usage import DailyUsage  # noqa: E402

# Tool, skill and agent registry (credentials before servers before tools
# before versions; agents before versions before bindings; skills before
# skill versions before agent_skill_bindings)
from app.models.agent_registry.tool import (  # noqa: E402
    Tool,
    ToolCredential,
    ToolServer,
    ToolVersion,
)
from app.models.agent_registry.agent import (  # noqa: E402
    Agent,
    AgentToolBinding,
    AgentVersion,
    RegistryAudit,
)
from app.models.agent_registry.skill import (  # noqa: E402
    AgentSkillBinding,
    Skill,
    SkillVersion,
)

# Usage Viewer report (AI4IDS-3278) — next release (retry + send log):
# from app.models.usage_report.send_log import UsageReportSendLog  # noqa: E402

__all__ = [
    "Base",
    # model-management
    "Model",
    "Service",
    # alert-management
    "AlertAnnotation",
    "AlertDefinition",
    "AlertHistory",
    "NotificationReceiver",
    "RoutingRule",
    # policy-management
    "Category",
    "SubCategory",
    "PolicyType",
    "Policy",
    "PolicyAuditLog",
    # notification-management
    "ConfigNotificationAlert",
    "TenantNotificationSubscription",
    "NotificationAlertThreshold",
    "LedgerNotificationAlert",
    "NotificationAlertFailureLog",
    # pay-per-use
    "InferenceType",
    "Tier",
    "TierQuota",
    "QuotaUsage",
    "BudgetUsage",
    "UsageEvent",
    "DailyUsage",
    # agent registry
    "ToolCredential",
    "ToolServer",
    "Tool",
    "ToolVersion",
    "Agent",
    "AgentVersion",
    "AgentToolBinding",
    "RegistryAudit",
    # usage report — next release (retry + send log):
    # "UsageReportSendLog",
    # config-management
    "Config",
]

# Config management (no cross-domain FKs)
from app.models.config_management.config import Config  # noqa: E402
