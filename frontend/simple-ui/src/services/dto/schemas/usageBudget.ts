import { z } from "zod";
import { meteringPeriodSchema } from "./metering";

/**
 * Usage Dashboard — Budget tab. The parts of the pay-per-use usage
 * responses the tab reads; other fields are stripped. Mapped to
 * types/usageBudget.ts by services/usageBudgetMapping.ts.
 */

/** GET /usage-summary. statusCounts and totalInstitutions are new and optional until the API sends them. */
export const usageSummaryBudgetResponseSchema = z.object({
  budget: z.object({
    /** Institutions with a budget on file. */
    institutions: z.number(),
    allocated: z.number(),
    spent: z.number(),
    totalInstitutions: z.number().int().nullish(),
    statusCounts: z
      .object({
        exhausted: z.number().int(),
        nearingExhaustion: z.number().int(),
        withinLimit: z.number().int(),
        noBudget: z.number().int().nullish(),
      })
      .nullish(),
  }),
});

const spendBucketSchema = z.object({
  start: z.string(),
  end: z.string(),
  spend: z.number(),
  entitiesSpending: z.number().int(),
});

/**
 * Spend over time across the response's lines (institutions, applications or
 * API Keys). Optional until every deployment sends it.
 */
export const spendActivitySchema = z.object({
  granularity: z.enum(["hour", "day", "week"]),
  total: z.number(),
  previousTotal: z.number(),
  averagePerBucket: z.number(),
  highestBucket: spendBucketSchema.nullish(),
  entitiesTotal: z.number().int(),
  buckets: z.array(spendBucketSchema),
});

/** GET /usage-tenants (one page). spendActivity is the same on every page. */
export const tenantUsagePageSchema = z.object({
  period: meteringPeriodSchema,
  total: z.number().int(),
  spendActivity: spendActivitySchema.nullish(),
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
  spendActivity: spendActivitySchema.nullish(),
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
      ...lifetimeBudgetFields,
      periodSpend: moneyPercentSchema,
    }),
  ),
  spendActivity: spendActivitySchema.nullish(),
});

export type SpendActivityDto = z.infer<typeof spendActivitySchema>;
export type UsageSummaryBudgetResponse = z.infer<typeof usageSummaryBudgetResponseSchema>;
export type TenantUsagePage = z.infer<typeof tenantUsagePageSchema>;
export type TenantUsagePageItem = TenantUsagePage["data"][number];
export type ApplicationUsageSummaryDto = z.infer<typeof applicationUsageSummarySchema>;
export type ApplicationUsagePage = z.infer<typeof applicationUsagePageSchema>;
export type ApplicationUsagePageItem = ApplicationUsagePage["data"][number];
export type ApplicationUsageDetailDto = z.infer<typeof applicationUsageDetailSchema>;
