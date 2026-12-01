"use client";

import { useQuery } from "@tanstack/react-query";
import { api, ApiError } from "../workflows/api";
import { Alert } from "../workflows/shared";

const currency = new Intl.NumberFormat("en", { style: "currency", currency: "USD", maximumFractionDigits: 10 });
const amount = (value: string) => currency.format(Number(value));
const count = new Intl.NumberFormat("en");

export function Spend({ org, user }: { org: string; user: string }) {
  const query = useQuery({ queryKey: ["inference-spend", user, org], queryFn: () => api.inferenceSpend(org) });
  const report = query.data;
  return <section className="eval-dashboard" aria-labelledby="inference-spend-heading">
    <header className="page-heading"><div>
      <h1 id="inference-spend-heading">Inference spend</h1>
      <p>Daily workflow inference charges and reservations, in UTC.</p>
    </div></header>
    {query.isPending ? <p role="status" className="loading">Loading inference spend…</p>
      : query.error instanceof ApiError && query.error.status === 404
        ? <div className="empty"><h2>No inference budget configured</h2></div>
        : query.isError ? <Alert error={query.error} retry={() => void query.refetch()} />
        : report && <section className="eval-report" aria-label="Daily inference usage">
          <div className="eval-report-heading"><h2>Daily budget</h2>
            <span>{amount(report.accounted_usd)} / {amount(report.spend_limit_usd)}</span>
            <span>{count.format(report.accounted_tokens)} / {count.format(report.token_limit)} tokens</span>
            <span>{count.format(report.accounted_requests)} / {count.format(report.request_limit)} requests</span>
          </div>
          {report.models.length ? <div className="eval-scroll" tabIndex={0} role="region" aria-label="Spend by model">
            <table className="eval-table eval-spend-table">
              <thead><tr>{["Model", "Provider requests", "Reserved or charged", "Uncertain requests",
                "Input tokens", "Output tokens", "Provider-cached tokens", "Exact cache hits"]
                .map((column) => <th key={column} scope="col">{column}</th>)}</tr></thead>
              <tbody>{report.models.map((row) => <tr key={row.model}>
                <th scope="row"><code>{row.model}</code></th>
                <td>{count.format(row.provider_requests)}</td><td>{amount(row.reserved_or_charged_usd)}</td>
                <td>{count.format(row.uncertain_requests)}</td><td>{count.format(row.input_tokens)}</td>
                <td>{count.format(row.output_tokens)}</td><td>{count.format(row.provider_cached_tokens)}</td>
                <td>{count.format(row.exact_cache_hits)}</td>
              </tr>)}</tbody>
            </table>
          </div> : <p className="eval-spend-empty">No inference recorded in this UTC day.</p>}
        </section>}
  </section>;
}
