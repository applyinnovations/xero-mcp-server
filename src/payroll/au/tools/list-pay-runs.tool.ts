import { z } from "zod";
import { CreateXeroTool } from "../../../helpers/create-xero-tool.js";
import { auPayrollClient } from "../client.js";

function payrollDate(value: unknown): string | null {
  if (value instanceof Date)
    return Number.isFinite(value.getTime())
      ? value.toISOString().slice(0, 10)
      : null;
  if (typeof value !== "string" || value.length === 0) return null;
  // Xero documents both ISO dates and its legacy /Date(millis+offset)/ form.
  const legacy = /^\/Date\((-?\d+)(?:[+-]\d{4})?\)\/$/.exec(value);
  const iso = /^(\d{4}-\d{2}-\d{2})(?:T.*)?$/.exec(value);
  const date = iso?.[1] ?? (legacy ? new Date(Number(legacy[1])) : null);
  if (date === null) return null;
  const parsed = new Date(date);
  if (!Number.isFinite(parsed.getTime())) return null;
  const day = parsed.toISOString().slice(0, 10);
  return iso && day !== date ? null : day;
}

function amount(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export default CreateXeroTool({
  name: "list-payroll-pay-runs",
  access: "read",
  description:
    "List one page of Australian payroll runs for bank reconciliation. Returns pay dates, pay-run status and AUD aggregates only. Posted is not proof of a bank payment, STP lodgment/acceptance, super dispatch or fund receipt.",
  schema: {
    page: z.number().int().min(1).max(Number.MAX_SAFE_INTEGER).default(1),
  },
  handler: async ({ page }) => {
    const runs = await auPayrollClient().payRuns(page);
    return {
      content: [
        {
          type: "text" as const,
          text: JSON.stringify({
            currency: "AUD",
            payRuns: runs.map((run) => ({
              payRunId: run.payRunID ?? null,
              periodStart: payrollDate(run.payRunPeriodStartDate),
              periodEnd: payrollDate(run.payRunPeriodEndDate),
              paymentDate: payrollDate(run.paymentDate),
              payRunStatus: run.payRunStatus ?? null,
              grossWages: amount(run.wages),
              paygWithheld: amount(run.tax),
              netPay: amount(run.netPay),
              accruedSuper: amount(run._super),
            })),
            nextPage: runs.length === 100 ? page + 1 : null,
          }),
        },
      ],
    };
  },
});
