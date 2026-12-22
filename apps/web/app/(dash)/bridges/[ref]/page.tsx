"use client";

import Link from "next/link";
import { use, useState } from "react";
import { api, atLeast, getUser } from "@/lib/api";
import { usePolling } from "@/lib/hooks";
import { time } from "@/lib/format";
import { Card, Empty, ErrorBox, KV, Loading, Table } from "@/components/ui";
import { BridgeStatus, SeverityBadge } from "@/components/badges";

interface Detail {
  ref: string;
  status: string;
  owner: string;
  line: string;
  tool: string;
  incident_ref: string;
  incident_title: string;
  severity: string;
  incident_status: string;
  opened_at: string;
  closed_at: string | null;
  downtime_minutes: number;
  timeline: { at: string; kind: string; actor: string; message: string }[];
  escalations: { level: number; target_role: string; target: string; due_at: string; fired_at: string; channel: string }[];
  known_errors: { ref: string; workaround: string }[];
}

export default function BridgeDetail({ params }: { params: Promise<{ ref: string }> }) {
  const { ref } = use(params);
  const { data, error, loading, reload } = usePolling<Detail>(`/api/bridges/${ref}`, 10000);
  const [message, setMessage] = useState("");
  const [status, setStatus] = useState("");
  const [owner, setOwner] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const role = getUser()?.role;

  async function act(fn: () => Promise<unknown>, label: string) {
    setMsg(null);
    try {
      await fn();
      setMessage("");
      setStatus("");
      setOwner("");
      await reload();
      setMsg(`${label}: ok`);
    } catch (e) {
      setMsg(`${label}: ${e instanceof Error ? e.message : "failed"}`);
    }
  }

  if (loading && !data) return <Loading />;
  if (error) return <ErrorBox message={error.message} />;
  if (!data) return <Empty>Not found</Empty>;
  const open = data.status !== "CLOSED";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <span className="font-mono text-accent">{data.ref}</span>
        <SeverityBadge severity={data.severity} />
        <BridgeStatus status={data.status} />
        <h2 className="text-lg font-semibold">
          {data.line} / {data.tool}: down {data.downtime_minutes.toFixed(0)} min
        </h2>
      </div>
      <div className="grid gap-4 lg:grid-cols-[1fr_380px]">
        <Card title="Timeline">
          <ol className="space-y-2 text-xs">
            {data.timeline.map((t, i) => (
              <li key={i} className="grid grid-cols-[130px_1fr] gap-2">
                <span className="text-muted">{time(t.at)}</span>
                <span>
                  <span className="font-mono text-accent">{t.kind}</span> {t.message}{" "}
                  <span className="text-muted">· {t.actor}</span>
                </span>
              </li>
            ))}
          </ol>
        </Card>
        <div className="space-y-4">
          <Card title="Bridge">
            <div className="grid grid-cols-[110px_1fr] gap-y-1 text-sm">
              <KV k="Owner">{data.owner}</KV>
              <KV k="Incident">
                <Link className="text-accent" href={`/incidents/${data.incident_ref}`}>
                  {data.incident_ref}
                </Link>{" "}
                ({data.incident_status})
              </KV>
              <KV k="Opened">{time(data.opened_at)}</KV>
              <KV k="Closed">{data.closed_at ? time(data.closed_at) : "—"}</KV>
            </div>
          </Card>
          {data.known_errors.length > 0 && (
            <Card title="Matching known errors">
              {data.known_errors.map((k) => (
                <div key={k.ref} className="text-xs">
                  <span className="font-mono">{k.ref}</span> {k.workaround}
                </div>
              ))}
            </Card>
          )}
          <Card title="Escalations (record-only)">
            <Table head={["L", "Role", "Target", "Fired"]}>
              {data.escalations.map((e) => (
                <tr key={e.level}>
                  <td className="td">{e.level}</td>
                  <td className="td text-xs">{e.target_role}</td>
                  <td className="td text-xs">{e.target}</td>
                  <td className="td text-xs">{time(e.fired_at)}</td>
                </tr>
              ))}
            </Table>
          </Card>
          {open && atLeast(role, "ENGINEER") && (
            <Card title="Post status update">
              <div className="space-y-2 text-xs">
                <textarea
                  className="input h-16 w-full"
                  placeholder="what changed, next step, ETA"
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                />
                <div className="flex gap-2">
                  <select className="input" value={status} onChange={(e) => setStatus(e.target.value)}>
                    <option value="">keep status</option>
                    <option value="OPEN">OPEN</option>
                    <option value="MONITORING">MONITORING</option>
                  </select>
                  <input className="input flex-1" placeholder="hand over to (email)" value={owner} onChange={(e) => setOwner(e.target.value)} />
                </div>
                <div className="flex gap-2">
                  <button
                    className="btn"
                    disabled={!message.trim()}
                    onClick={() =>
                      act(() => api.post(`/api/bridges/${ref}/updates`, { message, status: status || null, owner: owner || null }), "update")
                    }
                  >
                    Post update
                  </button>
                  {atLeast(role, "INCIDENT_COMMANDER") && (
                    <button
                      className="btn"
                      onClick={() => act(() => api.post(`/api/bridges/${ref}/close`, { message: message || "Production restored; bridge closed" }), "close")}
                    >
                      Close bridge
                    </button>
                  )}
                </div>
                {msg && <div className="text-muted">{msg}</div>}
              </div>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
