/**
 * Usage Dashboard — Budget tab data model.
 *
 * Filled from the existing pay-per-use usage APIs by services/usageBudgetService.ts:
 *
 *   level        summary (lifetime, no period)                  lines (selected period)
 *   platform     GET usage-summary                              GET usage-tenants
 *   institution  GET usage-applications-summary?tenant_id       GET usage-applications?tenant_id
 *   application  GET usage-application?tenant_id&application_id  (same endpoint, with the period)
 *
 * Two kinds of data, kept apart:
 *  - BudgetSummary: the overview card's figures. Never scoped by the period.
 *  - BudgetLines: the table's rows, each with its lifetime budget, plus spend
 *    in the selected period. Changing the period refetches only this.
 *
 * One shape serves all three levels. The level decides what a "line" is:
 *   platform    → lines are institutions  (Adopter Admin, All Institutions)
 *   institution → lines are applications  (one institution selected / Institution Admin)
 *   application → lines are API Keys      (application drill-down)
 *
 * Amounts are INR rupees, as plain numbers. Budget status is derived in the
 * UI from allocated/spent with one rule (utils/usageBudgetModel.ts). The one
 * exception: the platform risk counts use usage-summary's statusCounts when the
 * API sends them, because usage-tenants lists only institutions with usage in
 * the period.
 */
import type { MeteringPeriodEcho } from "./metering";

export type BudgetLevel = "platform" | "institution" | "application";

/** What the Budget tab is looking at. */
export type BudgetScope =
  | { level: "platform" }
  | { level: "institution"; tenantId: string }
  | { level: "application"; tenantId: string; applicationId: string };

export type BudgetStatus = "exhausted" | "nearing" | "within" | "none";

export type BudgetStatusCounts = Record<BudgetStatus, number>;

/** Lifetime budget figures of one entity. Remaining is derived: allocated − spent. */
export interface BudgetFigures {
  /** null (or 0) = no budget. */
  allocated: number | null;
  /** All-time spend; can exceed `allocated` (overspent). */
  spent: number;
}

export interface BudgetTierRef {
  id: string;
  name: string;
}

interface BudgetLineBase {
  /** Stable id, unique within the level. Numeric ids are sent as strings. */
  id: string;
  name: string;
  budget: BudgetFigures;
}

export interface InstitutionBudgetLine extends BudgetLineBase {
  kind: "institution";
  /** Tier of the institution's most recent usage in the period; null when unassigned. */
  tier: BudgetTierRef | null;
}

export interface ApplicationBudgetLine extends BudgetLineBase {
  kind: "application";
}

export interface ApiKeyBudgetLine extends BudgetLineBase {
  kind: "apiKey";
  /** Display form only. The secret is never sent. */
  maskedKey: string;
  isActive: boolean;
}

export type BudgetLine = InstitutionBudgetLine | ApplicationBudgetLine | ApiKeyBudgetLine;

/** The entity the overview card describes. */
export interface BudgetSubject {
  /** null at platform level. */
  id: string | null;
  name: string;
  /**
   * Platform: totals across institutions with a budget. Institution: totals
   * across its applications. Application: its own budget, which is not the sum
   * of its API Keys' (part of it may be unassigned).
   */
  budget: BudgetFigures;
}

/** Overview figures for the scope. Lifetime; not affected by the period. */
export interface BudgetSummary {
  level: BudgetLevel;
  subject: BudgetSubject;
  /** Lines in scope as the API counts them; null when it doesn't say (count the lines instead). */
  lineTotal: number | null;
  /** Lines per status as the API counts them; null when it doesn't send them (count the lines instead). */
  statusCounts: BudgetStatusCounts | null;
}

/** Spend of one tier within the period — institutions only. */
export interface LineTierSpend {
  tierId: string;
  tierName: string;
  spend: number;
}

export interface LinePeriodSpend {
  spend: number;
  /** Institution level only: tiers used in the period, oldest first. Omitted elsewhere. */
  tiers?: LineTierSpend[];
}

/** The table's rows and their spend in the selected period. */
export interface BudgetLines<L extends BudgetLine = BudgetLine> {
  level: BudgetLevel;
  /** The period the API applied. */
  period: MeteringPeriodEcho;
  lines: L[];
  /** Spend in the period per line id. */
  byLine: Record<string, LinePeriodSpend>;
  /** Σ spend in the period across the lines. */
  periodTotal: number;
}
