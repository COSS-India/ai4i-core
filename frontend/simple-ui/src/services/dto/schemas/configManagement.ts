import { z } from "zod";

/** Platform-core config row. `data` is free-form JSON (object, array, …) whose shape depends on `type`. */
export const configItemSchema = z
  .object({
    id: z.number(),
    type: z.string(),
    data: z.unknown(),
  })
  .passthrough();

/** GET /api/v1/config */
export const configListResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({
    items: z.array(configItemSchema),
    total: z.number().optional(),
  }),
});

/** `data` of the `domain` config: domains in display order. */
export const domainsConfigDataSchema = z.array(
  z
    .object({
      key: z.string(),
      label: z.string().optional(),
      required: z.boolean().optional(),
    })
    .passthrough(),
);

export type ConfigItem = z.infer<typeof configItemSchema>;

/** `data` of the `suspend-reasons` / `deactivate-reasons` configs: reasons in display order. */
export const statusReasonsConfigDataSchema = z.array(
  z
    .object({
      key: z.string(),
      label: z.string().optional(),
    })
    .passthrough(),
);

/** `data` of the `budget-status` config: the Nearing Exhaustion threshold, % of budget used. */
export const budgetStatusConfigDataSchema = z.object({
  nearing_exhaustion_pct: z.number().int().min(1).max(99),
});

/** `data` of the `model-column` config: Model List columns in display order. */
export const columnsConfigDataSchema = z.array(
  z
    .object({
      key: z.string(),
      label: z.string().optional(),
      required: z.boolean().optional(),
      /** Shown on first visit and after "Reset to default"; omitted → built-in default. */
      defaultVisible: z.boolean().optional(),
    })
    .passthrough(),
);

/**
 * `data` of the `service-column` config: one item whose `columns` lists the
 * Service List columns in display order. The Services list reads only `id`,
 * `label` and `mandatory`; sorting, filters, filter options and default
 * visibility are fixed in the frontend, so those fields are ignored.
 */
export const serviceColumnsConfigDataSchema = z.array(
  z
    .object({
      columns: z.array(
        z
          .object({
            id: z.string(),
            label: z.string().optional(),
            mandatory: z.boolean().optional(),
          })
          .passthrough(),
      ),
    })
    .passthrough(),
);
