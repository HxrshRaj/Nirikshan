"use client";

import Link from "next/link";
import { usePolling } from "@/lib/hooks";
import { time } from "@/lib/format";
import { Empty, ErrorBox, Loading, Table } from "@/components/ui";
import { BridgeStatus, SeverityBadge } from "@/components/badges";

interface Bridge {
  ref: string;
  status: string;
  owner: string;
  line: string;
  tool: string;
  incident_ref: string;
  incident_title: string;
  severity: string;
  opened_at: string;
  downtime_minutes: number;
  last_update: string | null;
}

export default function BridgesPage() {
  const { data, error, loading } = usePolling<Bridge[]>("/api/bridges", 10000);
  if (loading && !data) return <Loading />;
  if (error) return <ErrorBox message={error.message} />;
  if (!data || data.length === 0)
    return <Empty>No factory escalation bridges. A SEV-1 production-down incident opens one automatically.</Empty>;
  return (
    <Table head={["Bridge", "Status", "Incident", "Line / tool", "Owner", "Down for", "Latest update"]}>
      {data.map((b) => (
        <tr key={b.ref}>
          <td className="td font-mono text-xs">
            <Link className="text-accent" href={`/bridges/${b.ref}`}>
              {b.ref}
            </Link>
          </td>
          <td className="td">
            <BridgeStatus status={b.status} />
          </td>
          <td className="td text-xs">
            <SeverityBadge severity={b.severity} /> {b.incident_ref} · {b.incident_title}
          </td>
          <td className="td text-xs">
            {b.line} / {b.tool}
          </td>
          <td className="td text-xs">{b.owner}</td>
          <td className="td text-xs">{b.downtime_minutes.toFixed(0)} min</td>
          <td className="td text-xs text-muted">
            {b.last_update} <span className="block">opened {time(b.opened_at)}</span>
          </td>
        </tr>
      ))}
    </Table>
  );
}
