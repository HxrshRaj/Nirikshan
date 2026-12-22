"use client";

import Link from "next/link";
import { useState } from "react";
import { api, atLeast, getUser } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { time } from "@/lib/format";
import { Card, Empty, ErrorBox, Loading, Table } from "@/components/ui";
import { RcaBadge } from "@/components/badges";

interface Problem {
  ref: string;
  title: string;
  status: string;
  failure_signature: string;
  line: string;
  tool: string;
  incident_count: number;
  rca_status: string;
  created_at: string;
}
interface KnownError {
  ref: string;
  title: string;
  failure_signature: string;
  workaround: string;
  root_cause: string;
}

export default function ProblemsPage() {
  const { data, error, loading, reload } = useApi<Problem[]>("/api/problems");
  const kes = useApi<KnownError[]>("/api/known-errors");
  const [msg, setMsg] = useState<string | null>(null);
  const canDetect = atLeast(getUser()?.role, "ENGINEER");

  async function detect() {
    setMsg(null);
    try {
      const r = await api.post<{ problems: Problem[] }>("/api/problems/detect?window_days=30&min_incidents=3");
      setMsg(`${r.problems.length} problem(s) created or extended from repeats`);
      await reload();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "failed");
    }
  }

  if (loading && !data) return <Loading />;
  if (error) return <ErrorBox message={error.message} />;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
        <span>
          A problem groups repeated incidents (same failure signature on the same tool). The RCA agent drafts 5 Whys and a 6M
          fishbone from the incidents; an Incident Commander approves it.
        </span>
        {canDetect && (
          <button className="btn" onClick={detect}>
            Detect repeats (30 d, 3 or more)
          </button>
        )}
        {msg && <span>{msg}</span>}
      </div>
      {!data || data.length === 0 ? (
        <Empty>No problems yet.</Empty>
      ) : (
        <Table head={["Problem", "Title", "Line / tool", "Incidents", "Status", "RCA", "Opened"]}>
          {data.map((p) => (
            <tr key={p.ref}>
              <td className="td font-mono text-xs">
                <Link className="text-accent" href={`/problems/${p.ref}`}>
                  {p.ref}
                </Link>
              </td>
              <td className="td">{p.title}</td>
              <td className="td text-xs">
                {p.line} / {p.tool}
              </td>
              <td className="td">{p.incident_count}</td>
              <td className="td text-xs">{p.status}</td>
              <td className="td">
                <RcaBadge status={p.rca_status} />
              </td>
              <td className="td text-xs text-muted">{time(p.created_at)}</td>
            </tr>
          ))}
        </Table>
      )}
      <Card title="Known-error database">
        {!kes.data || kes.data.length === 0 ? (
          <Empty>No known errors yet. Approve an RCA, then record a workaround.</Empty>
        ) : (
          <Table head={["Ref", "Signature", "Root cause", "Workaround"]}>
            {kes.data.map((k) => (
              <tr key={k.ref}>
                <td className="td font-mono text-xs">{k.ref}</td>
                <td className="td text-xs">{k.failure_signature}</td>
                <td className="td text-xs">{k.root_cause}</td>
                <td className="td text-xs">{k.workaround}</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  );
}
