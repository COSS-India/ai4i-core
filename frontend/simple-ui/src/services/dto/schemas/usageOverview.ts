import { z } from "zod";

/**
 * GET /usage-tenant — only what the Overview tab's Monthly Quota Utilisation
 * reads: each Tier the institution held this billing month, with the quota
 * of every task type used under it. Other fields are stripped.
 */
export const tenantQuotaUsageSchema = z.object({
  /**
   * Tier of the institution's most recent usage in the period, or its current
   * Tier when it has none. Only a fallback for the current Tier.
   */
  tier: z.string().nullish(),
  tierId: z.string().nullish(),
  tierBreakdown: z
    .array(
      z.object({
        tierId: z.string(),
        tierName: z.string().nullish(),
        taskTypes: z.array(
          z.object({
            taskType: z.string(),
            unit: z.string(),
            /** This billing month; null when there's no quota for this task type. */
            quota: z
              .object({
                billingMonth: z.string(),
                limit: z.number(),
                used: z.number(),
                /** limit − used; negative when over quota. */
                remaining: z.number().nullish(),
                /** used ÷ limit × 100, to 0.01; above 100 when over quota. */
                percentageUsed: z.number().nullish(),
                /** 100 − percentageUsed; negative when over quota. Optional until every deployment sends it. */
                percentageRemaining: z.number().nullish(),
              })
              .nullish(),
          }),
        ),
      }),
    )
    .default([]),
});

export type TenantQuotaUsage = z.infer<typeof tenantQuotaUsageSchema>;
