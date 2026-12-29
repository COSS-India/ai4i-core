"""The two databases, and the tables inside them.

An arrow goes from a column to the table it points to. Solid is a foreign key, dashed is an id or a
list of ids that the services check in code.
"""

from style import (INK, MINT, NAVY, ORANGE_D, PALE, PANEL_EDGE, SLATE, SLATE_D, TEAL, TEAL_D, TEAL_M, WHITE, label, line, rect,
                   svg, text)

WIDTH = 290                     # of a table
COLUMNS = {1: 0, 2: 355, 3: 710}  # left edge of each column of tables
HEAD, ROW = 30, 19


class Table:
    def __init__(self, name, column, y, rows):
        """rows: one "name type [PK|FK|UK] [note]" per column, split on two spaces."""
        self.name, self.x, self.y = name, COLUMNS[column], y
        self.rows = [r.split("  ") for r in rows]
        self.h = HEAD + ROW * len(rows) + 8

    def row_y(self, column):
        return self.y + HEAD + ROW * [r[0] for r in self.rows].index(column) + ROW / 2 + 3

    def side(self, column, side):
        return (self.x if side == "left" else self.x + WIDTH, self.row_y(column))

    def draw(self):
        x, y = self.x, self.y
        out = [rect(x, y, WIDTH, self.h, WHITE, TEAL, 1.8),
               f'<path d="M{x + 0.9},{y + HEAD} v-{HEAD - 8.9} a7,7 0 0 1 7,-7 h{WIDTH - 15.8} a7,7 0 0 1 7,7 v{HEAD - 8.9} z" '
               f'fill="{MINT}"/>',
               f'<line x1="{x}" y1="{y + HEAD}" x2="{x + WIDTH}" y2="{y + HEAD}" stroke="{TEAL}" stroke-width="1"/>',
               text(x + 12, y + 20, self.name, 12.8, TEAL_D, "bold", "start", True)]
        for name, *rest in self.rows:
            base = self.row_y(name) + 4
            key = rest[1] if len(rest) > 1 and rest[1] in ("PK", "FK", "UK") else ""
            note = rest[-1] if len(rest) > (2 if key else 1) else ""
            if key:
                out.append(text(x + 12, base, key, 10.5, {"PK": NAVY, "UK": NAVY, "FK": ORANGE_D}[key], "bold", "start"))
            out.append(text(x + 34, base, name, 11.8, INK, anchor="start", mono=True))
            out.append(text(x + WIDTH - 12, base, f"{rest[0]}, {note}" if note else rest[0], 11.5, SLATE_D, anchor="end"))
        return out


def pointer(start, end, via, colour=SLATE_D, dash=False, one=False):
    """From a column to the table it points to, through a vertical run at x = via."""
    (x1, y1), (x2, y2) = start, end
    d1, d2 = (1 if via > x1 else -1), (1 if via > x2 else -1)
    points = [(x1, y1), (x2 + 3 * d2, y2)] if y1 == y2 else [(x1, y1), (via, y1), (via, y2), (x2 + 3 * d2, y2)]
    many = text(x1 + 8 * d1, y1 - 5, "0..1" if one else "n", 11, colour, "bold", "start" if d1 > 0 else "end")
    return line(points, colour, 1.8, dash) + many


def draw(tables, pointers, title):
    height = max(t.y + t.h for t in tables) + 4
    return svg(1000, height, pointers + [s for t in tables for s in t.draw()], title)


def overview():
    b = [rect(4, 8, 375, 640, PALE, PANEL_EDGE, 1.5, 14), text(191, 34, "ai4iplatform_auth", 15.5, NAVY, "bold", mono=True),
         text(191, 54, "12 tables, owned by auth-service", 13, SLATE_D),
         rect(600, 8, 396, 640, PALE, PANEL_EDGE, 1.5, 14), text(798, 34, "ai4iplatform_core", 15.5, NAVY, "bold", mono=True),
         text(798, 54, "26 tables, owned by platform-core-service", 13, SLATE_D)]

    def group(x, y, w, h, title, names):
        b.append(rect(x, y, w, h, WHITE, TEAL, 1.8))
        b.append(text(x + 14, y + 22, title, 14, TEAL_D, "bold", "start"))
        b.extend(text(x + 14, y + 43 + i * 19, n, 12.2, INK, anchor="start", mono=True) for i, n in enumerate(names))

    group(21, 70, 341, 106, "Users and roles", ["users, user_credentials", "roles, permissions", "user_role, role_permission"])
    group(21, 192, 341, 350, "Institutions and keys", [])
    for y, table, column in [(234, "tenants", "id"), (312, "", "tier_id"), (356, "api_key", "id"),
                             (418, "applications", "service_fallbacks"), (494, "", "policy_id"), (526, "tenant_plans", "")]:
        b.extend([text(35, y, table, 12.2, INK, anchor="start", mono=True), text(350, y, column, 12.2, SLATE_D, anchor="end", mono=True)])
    group(21, 558, 341, 74, "Sessions", ["refresh, token_verification"])
    group(617, 70, 362, 56, "Platform", ["configs, audit_logs"])
    group(617, 140, 362, 129, "Notifications", ["configs_notification_alert", "notification_alert_threshold",
                                                "tenant_notification_subscription", "ledger_notification_alert",
                                                "notification_alert_failure_log"])
    group(617, 283, 362, 91, "Tiers and usage", ["tiers, tier_quotas, inference_types", "quota_usage, budget_usage",
                                                 "usage_events, daily_usage"])
    group(617, 388, 362, 53, "Catalogue", ["mm_models, mm_services"])
    group(617, 455, 362, 72, "PII policies", ["category, sub_category, policy", "policy_type, audit_log"])
    group(617, 541, 362, 91, "Alert rules", ["alert_definitions, alert_annotations", "alert_history, notification_receivers",
                                             "routing_rules"])

    def link(y, s, to_core):
        """An ID kept in one database that names a row in the other."""
        b.extend([line([(362, y), (614, y)] if to_core else [(617, y), (365, y)], SLATE, dash=True),
                  label(490, y - 8, s, 12.5, SLATE_D)])

    link(98, "performed_by", False)
    link(158, "recipients", False)
    link(230, "tenant_id", False)
    link(308, "tier_id", True)
    link(352, "tenant, application, key IDs", False)
    link(414, "service_fallbacks", True)
    link(490, "policy_id", True)
    return svg(1000, 656, b, "The two databases and the IDs that link them")


def auth():
    plans = Table("tenant_plans", 1, 4, ["id  uuid  PK", "tenant_id  int  FK", "plan_id  uuid", "plan_name  varchar",
                                         "quota_config  jsonb", "rate_limit_config  jsonb", "allowed_services  jsonb"])
    tenants = Table("tenants", 2, 4, ["id  int  PK", "name  varchar", "organisation  varchar", "email  text  encrypted",
                                      "phone_number  text  encrypted", "status  enum", "tier_id  uuid  core: tiers.id",
                                      "allocated_budget  numeric", "budget_effective_from  timestamptz", "budget_effective_to  timestamptz"])
    apps = Table("applications", 3, 4, ["id  int  PK", "tenant_id  int  FK", "name  varchar", "domain  varchar", "status  enum",
                                        "allocated_percentage  numeric", "allocated_budget  numeric",
                                        "policy_id  int[]  core: policy.id", "service_fallbacks  jsonb  core"])
    keys = Table("api_key", 3, 260, ["id  int  PK", "application_id  int  FK", "key_name  varchar", "api_key  varchar",
                                     "permissions  json", "is_active  bool", "expires_at  timestamptz", "allocated_budget  numeric",
                                     "rotated_key  varchar", "rotated_key_expires_at  timestamptz"])
    users = Table("users", 2, 270, ["id  uuid  PK", "tenant_id  int  FK", "email  text  encrypted", "username  varchar",
                                    "full_name  varchar", "phone_number  text  encrypted", "is_active  bool", "is_delete  bool",
                                    "creation_type  enum", "last_login  timestamptz"])
    creds = Table("user_credentials", 1, 215, ["id  int  PK", "user_id  uuid  FK", "password_hash  varchar", "password_salt  varchar"])
    refresh = Table("refresh", 1, 365, ["id  int  PK", "user_id  uuid  FK", "refresh_token  varchar"])
    user_role = Table("user_role", 2, 536, ["id  int  PK", "user_id  uuid  FK", "role_id  int  FK"])
    roles = Table("roles", 1, 536, ["id  int  PK", "name  varchar", "description  text"])
    grants = Table("role_permission", 1, 668, ["id  int  PK", "role_id  int  FK", "permission_id  int  FK"])
    perms = Table("permissions", 2, 668, ["id  int  PK", "name  varchar", "resource  varchar", "action  varchar"])
    tokens = Table("token_verification", 3, 536, ["id  int  PK", "token  text", "is_active  bool", "expires_at  timestamptz"])
    links = [pointer(plans.side("tenant_id", "right"), tenants.side("id", "left"), 316),
             pointer(users.side("tenant_id", "left"), tenants.side("id", "left"), 332, TEAL_M),
             pointer(creds.side("user_id", "right"), users.side("id", "left"), 316, one=True),
             pointer(refresh.side("user_id", "right"), users.side("id", "left"), 316, one=True),
             pointer(apps.side("tenant_id", "left"), tenants.side("id", "right"), 686),
             pointer(keys.side("application_id", "left"), apps.side("id", "left"), 672, TEAL_M),
             pointer(user_role.side("user_id", "right"), users.side("id", "right"), 686),
             pointer(user_role.side("role_id", "left"), roles.side("id", "right"), 332),
             pointer(grants.side("role_id", "right"), roles.side("id", "right"), 316),
             pointer(grants.side("permission_id", "right"), perms.side("id", "left"), 332)]
    return draw([plans, tenants, apps, keys, users, creds, refresh, user_role, roles, grants, perms, tokens], links,
                "Tables of ai4iplatform_auth")


def catalogue_usage():
    events = Table("usage_events", 1, 4, ["correlation_id  varchar  PK", "occurred_at  timestamptz  PK", "tenant_id  int  auth: tenants.id",
                                          "application_id  int  auth: applications.id", "api_key_id  int  auth: api_key.id",
                                          "tier_id  uuid  FK", "service_id  varchar  FK", "inference_type_id  int  FK",
                                          "status_code  smallint", "total_units  numeric", "total_cost  numeric", "response_time_ms  int"])
    daily = Table("daily_usage", 1, 300, ["id  bigint  PK", "usage_date  date  PK", "tenant_id  int  auth: tenants.id",
                                          "application_id  int  auth: applications.id", "api_key_id  int  auth: api_key.id",
                                          "tier_id  uuid  FK", "service_id  varchar  FK", "inference_type_id  int  FK",
                                          "request_count  bigint", "total_units  numeric", "cost  numeric"])
    services = Table("mm_services", 2, 4, ["id  uuid  PK", "service_id  varchar  UK", "name  varchar", "model_id  varchar  FK",
                                           "model_version  varchar", "endpoint  varchar", "inference_server_type  varchar",
                                           "llm_auth_token  text  encrypted", "is_published  bool", "tier_ids  varchar[]  tiers.id",
                                           "cost_per_unit  numeric"])
    types = Table("inference_types", 2, 278, ["id  int  PK", "name  varchar", "endpoint_patterns  text[]", "unit  varchar", "pricing  varchar"])
    tiers = Table("tiers", 2, 444, ["id  uuid  PK", "name  varchar", "status  enum", "rate_limit  int", "is_active  bool"])
    models = Table("mm_models", 3, 4, ["id  uuid  PK", "model_id  varchar  UK", "version  varchar", "version_status  enum", "name  varchar",
                                       "task  jsonb", "languages  jsonb", "inference_endpoint  jsonb", "submitter  jsonb"])
    quotas = Table("tier_quotas", 3, 243, ["id  uuid  PK", "tier_id  uuid  FK", "inference_type_id  int  FK", "monthly_quota  numeric",
                                           "pending_monthly_quota  numeric"])
    used = Table("quota_usage", 3, 392, ["id  uuid  PK", "tenant_id  varchar  auth: tenants.id", "billing_month  varchar", "tier_id  uuid  FK",
                                         "inference_type_id  int  FK", "monthly_quota_snap  numeric", "monthly_quota_used  numeric"])
    budget = Table("budget_usage", 1, 575, ["id  uuid  PK", "api_key_id  int  auth: api_key.id", "api_key_budget_snap  numeric",
                                            "api_key_budget_used  numeric"])
    links = []
    for child in (events, daily):
        links += [pointer(child.side("service_id", "right"), services.side("service_id", "left"), 340),
                  pointer(child.side("inference_type_id", "right"), types.side("id", "left"), 326, TEAL_M),
                  pointer(child.side("tier_id", "right"), tiers.side("id", "left"), 312, SLATE)]
    for child in (quotas, used):
        links += [pointer(child.side("inference_type_id", "left"), types.side("id", "right"), 676, TEAL_M),
                  pointer(child.side("tier_id", "left"), tiers.side("id", "right"), 662, SLATE)]
    links.append(pointer(services.side("model_id", "right"), models.side("model_id", "left"), 676))
    return draw([events, daily, services, types, tiers, models, quotas, used, budget], links,
                "Catalogue, tier and usage tables of ai4iplatform_core")


def policies_platform():
    category = Table("category", 1, 4, ["id  int  PK", "name  varchar", "is_active  bool"])
    sub = Table("sub_category", 1, 140, ["id  int  PK", "category_id  int  FK", "name  varchar", "is_active  bool"])
    policy = Table("policy", 2, 60, ["id  int  PK", "policy_id  varchar  UK", "name  varchar", "sub_category_id  int  FK",
                                     "policy_type_id  int[]  policy_type.id", "guardrail_scope  enum", "is_global  bool", "is_active  bool"])
    kind = Table("policy_type", 3, 4, ["id  int  PK", "policy_type  varchar", "policy_fields  jsonb"])
    log = Table("audit_log", 3, 140, ["id  int  PK", "policy_id  int[]  policy.id", "trace_id  varchar", "model_request  jsonb",
                                      "response  jsonb", "guardrail_info  jsonb", "created_at  timestamptz"])
    configs = Table("configs", 1, 340, ["id  int  PK", "type  varchar", "data  jsonb", "is_default  bool"])
    changes = Table("audit_logs", 2, 340, ["id  bigint  PK", "entity_name  varchar", "entity_id  varchar", "action  varchar",
                                           "previous_state  jsonb", "new_state  jsonb", "performed_by  uuid  auth: users.id",
                                           "created_at  timestamptz"])
    links = [pointer(sub.side("category_id", "right"), category.side("id", "right"), 316),
             pointer(policy.side("sub_category_id", "left"), sub.side("id", "right"), 332, TEAL_M),
             pointer(policy.side("policy_type_id", "right"), kind.side("id", "left"), 686, SLATE, True),
             pointer(log.side("policy_id", "left"), policy.side("id", "right"), 668, SLATE_D, True)]
    return draw([category, sub, policy, kind, log, configs, changes], links, "PII policy and platform tables of ai4iplatform_core")


def notifications():
    config = Table("configs_notification_alert", 2, 80, ["id  bigint  PK", "name  enum", "type  enum", "module  enum", "channels  enum[]",
                                                         "scope  enum", "recipient_roles  jsonb"])
    levels = Table("notification_alert_threshold", 1, 4, ["id  bigint  PK", "notification_id  bigint  FK", "band_value  numeric",
                                                          "unit  enum", "severity  enum", "active  bool"])
    subs = Table("tenant_notification_subscription", 1, 200, ["id  bigint  PK", "notification_id  bigint  FK",
                                                              "tenant_id  varchar  auth: tenants.id", "subscribed  bool",
                                                              "recipients  varchar[]  auth: users.id"])
    ledger = Table("ledger_notification_alert", 3, 4, ["id  bigint  PK", "notification_id  bigint  FK", "tenant_id  varchar  auth: tenants.id",
                                                       "subject  jsonb", "current_band  numeric", "triggered  bool", "triggered_at  timestamptz"])
    failures = Table("notification_alert_failure_log", 3, 200, ["id  bigint  PK", "notification_id  bigint  FK", "notification_name  varchar",
                                                                "tenant_id  varchar  auth: tenants.id", "producer  varchar", "stage  enum",
                                                                "error_code  varchar"])
    links = [pointer(t.side("notification_id", side), config.side("id", end), via)
             for t, side, end, via in [(levels, "right", "left", 324), (subs, "right", "left", 324),
                                       (ledger, "left", "right", 678), (failures, "left", "right", 678)]]
    return draw([config, levels, subs, ledger, failures], links, "Notification tables of ai4iplatform_core")


def alerts():
    rules = Table("alert_definitions", 1, 4, ["id  int  PK", "name  varchar", "promql_expr  text", "category  varchar", "severity  varchar",
                                              "enabled  bool"])
    notes = Table("alert_annotations", 2, 4, ["id  int  PK", "alert_definition_id  int  FK", "annotation_key  varchar", "annotation_value  text"])
    receivers = Table("notification_receivers", 1, 180, ["id  int  PK", "receiver_name  varchar", "category  varchar", "severity  varchar",
                                                         "email_to  text[]", "enabled  bool"])
    routing = Table("routing_rules", 2, 180, ["id  int  PK", "rule_name  varchar", "receiver_id  int  FK", "match_severity  varchar",
                                              "match_category  varchar", "priority  int", "enabled  bool"])
    history = Table("alert_history", 3, 4, ["id  bigint  PK", "alert_name  varchar", "severity  varchar", "status  varchar",
                                            "triggered_at  timestamptz", "resolved_at  timestamptz", "labels  jsonb"])
    links = [pointer(notes.side("alert_definition_id", "left"), rules.side("id", "right"), 324),
             pointer(routing.side("receiver_id", "left"), receivers.side("id", "right"), 324)]
    return draw([rules, notes, receivers, routing, history], links, "Alert rule tables of ai4iplatform_core")


DIAGRAMS = {
    "schema-overview": overview,
    "schema-auth": auth,
    "schema-core-catalogue-usage": catalogue_usage,
    "schema-core-policies-platform": policies_platform,
    "schema-core-notifications": notifications,
    "schema-core-alerts": alerts,
}
