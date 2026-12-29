import { z } from "zod";
import { meteringPeriodSchema } from "./metering";

/**
 * Usage Dashboard — Budget tab. The parts of the pay-per-use usage
 * responses the tab reads; other fields are stripped. Mapped to
 * types/usageBudget.ts by services/usageBudgetMapping.ts.
 */

/**
 * GET /usage-summary. Counts cover every institution (DEACTIVATED left out),
 * not just those with usage in the period. noBudgetInstitutions is new and
 * optional until every deployment sends it.
 */
export const usageSummaryBudgetResponseSchema = z.object({
  budget: z.object({
    /** Institutions with a budget on file. */
    institutions: z.number(),
    allocated: z.number(),
    spent: z.number(),
    /** Institutions whose lifetime spend has reached their budget (a zero budget doesn't count). */
    exceededTenants: z.number().int(),
    /** Institutions with no budget on file; not in `institutions`. */
    noBudgetInstitutions: z.number().int().nullish(),
  }),
});

/**
 * Spend over time across the response's lines. The fields are the same for
 * every endpoint except the line counts, which the API names after the scope:
 * institutionTotal / institutionSpending on /usage-tenants,
 * applicationTotal / applicationSpending on /usage-applications and
 * apiKeyTotal / apiKeySpending on /usage-application. averagePerDay and
 * highestDay are in calendar days whatever the chart's granularity.
 * Optional until every deployment sends it.
 */
const spendBucketFields = {
  start: z.string(),
  end: z.string(),
  spend: z.number(),
};

const spendActivityFields = {
  granularity: z.enum(["hour", "day", "week"]),
  total: z.number(),
  previousTotal: z.number(),
  averagePerDay: z.number(),
};

const institutionSpendBucketSchema = z.object({
  ...spendBucketFields,
  /** Institutions that spent in this bucket. */
  institutionSpending: z.number().int(),
});

export const institutionSpendActivitySchema = z.object({
  ...spendActivityFields,
  highestDay: institutionSpendBucketSchema.nullish(),
  /** Every active institution, not just those with spend. */
  institutionTotal: z.number().int(),
  buckets: z.array(institutionSpendBucketSchema),
});

const applicationSpendBucketSchema = z.object({
  ...spendBucketFields,
  /** Applications that spent in this bucket. */
  applicationSpending: z.number().int(),
});

export const applicationSpendActivitySchema = z.object({
  ...spendActivityFields,
  highestDay: applicationSpendBucketSchema.nullish(),
  /** Every application of the institution, not just those with spend. */
  applicationTotal: z.number().int(),
  buckets: z.array(applicationSpendBucketSchema),
});

const apiKeySpendBucketSchema = z.object({
  ...spendBucketFields,
  /** API Keys that spent in this bucket. */
  apiKeySpending: z.number().int(),
});

export const apiKeySpendActivitySchema = z.object({
  ...spendActivityFields,
  highestDay: apiKeySpendBucketSchema.nullish(),
  /** Every API Key of the application, not just those with spend. */
  apiKeyTotal: z.number().int(),
  buckets: z.array(apiKeySpendBucketSchema),
});

/** GET /usage-tenants (one page). spendActivity is the same on every page. */
export const tenantUsagePageSchema = z.object({
  period: meteringPeriodSchema,
  total: z.number().int(),
  spendActivity: institutionSpendActivitySchema.nullish(),
  data: z.array(
    z.object({
      tenantId: z.string(),
      tenantName: z.string(),
      tier: z.string(),
      tierId: z.string(),
      periodSpend: z.number(),
      budget: z.object({ limit: z.number(), spent: z.number() }),
      tierBreakdown: z.array(
        z.object({
          tierId: z.string(),
          tierName: z.string(),
          taskTypes: z.array(z.object({ periodUsage: z.object({ cost: z.number() }) })),
        }),
      ),
    }),
  ),
});

/**
 * GET /usage-tenant: only the institution's own budget (lifetime), set on the
 * institution itself, not the sum of its applications' budgets.
 */
export const tenantBudgetResponseSchema = z.object({
  budget: z.object({ limit: z.number(), spent: z.number() }),
});

const moneyPercentSchema = z.object({ amount: z.number() });

const lifetimeBudgetFields = {
  allocatedBudget: moneyPercentSchema,
  spendBudget: moneyPercentSchema,
};

/** GET /usage-applications-summary. */
export const applicationUsageSummarySchema = z.object({
  totalApplications: z.number().int(),
  ...lifetimeBudgetFields,
});

/** GET /usage-applications (one page). spendActivity is the same on every page. */
export const applicationUsagePageSchema = z.object({
  period: meteringPeriodSchema,
  total: z.number().int(),
  spendActivity: applicationSpendActivitySchema.nullish(),
  data: z.array(
    z.object({
      applicationId: z.number().int(),
      name: z.string(),
      ...lifetimeBudgetFields,
      periodSpend: moneyPercentSchema,
    }),
  ),
});

/** GET /usage-application. */
export const applicationUsageDetailSchema = z.object({
  period: meteringPeriodSchema,
  applicationId: z.number().int(),
  applicationName: z.string(),
  ...lifetimeBudgetFields,
  apiKeys: z.array(
    z.object({
      keyId: z.number().int(),
      keyName: z.string(),
      maskedKey: z.string(),
      isActive: z.boolean(),
      /** Neither revoked nor expired. */
      isCurrent: z.boolean().optional(),
      ...lifetimeBudgetFields,
      periodSpend: moneyPercentSchema,
    }),
  ),
  spendActivity: apiKeySpendActivitySchema.nullish(),
});

export type InstitutionSpendActivityDto = z.infer<typeof institutionSpendActivitySchema>;
export type ApplicationSpendActivityDto = z.infer<typeof applicationSpendActivitySchema>;
export type ApiKeySpendActivityDto = z.infer<typeof apiKeySpendActivitySchema>;
export type UsageSummaryBudgetResponse = z.infer<typeof usageSummaryBudgetResponseSchema>;
export type TenantUsagePage = z.infer<typeof tenantUsagePageSchema>;
export type TenantUsagePageItem = TenantUsagePage["data"][number];
export type TenantBudgetResponse = z.infer<typeof tenantBudgetResponseSchema>;
export type ApplicationUsageSummaryDto = z.infer<typeof applicationUsageSummarySchema>;
export type ApplicationUsagePage = z.infer<typeof applicationUsagePageSchema>;
export type ApplicationUsagePageItem = ApplicationUsagePage["data"][number];
export type ApplicationUsageDetailDto = z.infer<typeof applicationUsageDetailSchema>;
