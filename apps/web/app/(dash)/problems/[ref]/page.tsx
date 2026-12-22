"use client";

import Link from "next/link";
import { use, useState } from "react";
import { api, atLeast, getUser } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { time } from "@/lib/format";
import { Card, Empty, ErrorBox, KV, Loading, Table } from "@/components/ui";
import { RcaBadge, SeverityBadge, StatusBadge } from "@/components/badges";

interface Cause {
  cause: string;
  incidents: string[];
  count: number;
}
interface Why {
  why: number;
  question: string;
  answer: string;
  evidence: string[];
}
interface Rca {
  problem_statement?: string;
  five_whys?: Why[];
  fishbone?: Record<string, Cause[]>;
  unclassified?: Cause[];
  root_cause?: string;
  corrective_actions?: string[];
  draft_notes?: string;
}
interface Detail {
  ref: string;
  title: string;
  status: string;
  failure_signature: string;
  line: string;
  tool: string;
  rca_status: string;
  rca: Rca;
  rca_drafted_by: string | null;
  rca_edited_by: string | null;
  rca_reviewed_by: string | null;
  rca_reviewed_at: string | null;
  rca_review_note: string;
  incidents: {
    ref: string;
    title: string;
    severity: string;
    status: string;
    detected_at: string;
    root_cause: string;
    downtime_minutes: number | null;
  }[];
  known_error: { ref: string; workaround: string } | null;
}

const CATS = ["machine", "method", "material", "man", "measurement", "environment"];

export default function ProblemDetail({ params }: { params: Promise<{ ref: string }> }) {
  const { ref } = use(params);
  const { data, error, loading, reload } = useApi<Detail>(`/api/problems/${ref}`);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [rootCause, setRootCause] = useState<string | null>(null);
  const [actions, setActions] = useState<string | null>(null);
  const [workaround, setWorkaround] = useState("");
  const role = getUser()?.role;
  const isEng = atLeast(role, "ENGINEER");
  const isIc = atLeast(role, "INCIDENT_COMMANDER");

  async function act(fn: () => Promise<unknown>, label: string) {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setRootCause(null);
      setActions(null);
      await reload();
      setMsg(`${label}: ok`);
    } catch (e) {
      setMsg(`${label}: ${e instanceof Error ? e.message : "failed"}`);
    } finally {
      setBusy(false);
    }
  }

  if (loading && !data) return <Loading />;
  if (error) return <ErrorBox message={error.message} />;
  if (!data) return <Empty>Not found</Empty>;
  const r = data.rca || {};
  const locked = data.rca_status === "APPROVED";
  const rcValue = rootCause ?? r.root_cause ?? "";
  const actValue = actions ?? (r.corrective_actions || []).join("\n");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <span className="font-mono text-accent">{data.ref}</span>
        <h2 className="text-lg font-semibold">{data.title}</h2>
        <span className="pill border-border text-muted">{data.status}</span>
        <RcaBadge status={data.rca_status} />
      </div>
      <Card title="Problem">
        <div className="grid grid-cols-[160px_1fr] gap-y-1 text-sm">
          <KV k="Signature">{data.failure_signature}</KV>
          <KV k="Line / tool">
            {data.line} / {data.tool}
          </KV>
          <KV k="Statement">{r.problem_statement || "—"}</KV>
          <KV k="RCA drafted by">{data.rca_drafted_by || "—"}</KV>
          <KV k="Last edited by">{data.rca_edited_by || "—"}</KV>
          <KV k="Reviewed">
            {data.rca_reviewed_by
              ? `${data.rca_reviewed_by} · ${time(data.rca_reviewed_at)} · ${data.rca_review_note}`
              : "not reviewed"}
          </KV>
          {data.known_error && (
            <KV k="Known error">
              {data.known_error.ref}: {data.known_error.workaround}
            </KV>
          )}
        </div>
      </Card>

      {isEng && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {!locked && (
            <button className="btn" disabled={busy} onClick={() => act(() => api.post(`/api/problems/${ref}/rca/prefill`), "agent draft")}>
              {data.rca_status === "NONE" ? "Draft RCA with agent" : "Re-draft RCA"}
            </button>
          )}
          {isIc && data.rca_status === "DRAFT" && (
            <>
              <input className="input" placeholder="review note" value={note} onChange={(e) => setNote(e.target.value)} />
              <button className="btn" disabled={busy} onClick={() => act(() => api.post(`/api/problems/${ref}/rca/approve`, { note }), "approve")}>
                Approve RCA
              </button>
              <button
                className="btn"
                disabled={busy || !note.trim()}
                onClick={() => act(() => api.post(`/api/problems/${ref}/rca/reject`, { note }), "reject")}
              >
                Reject
              </button>
            </>
          )}
          {msg && <span className="text-muted">{msg}</span>}
        </div>
      )}
      {data.rca_status === "DRAFT" && (
        <div className="rounded-md border border-warn/50 bg-warn/10 px-3 py-2 text-xs text-warn">
          Draft from the RCA agent. {r.draft_notes} A human must review it, and the last editor cannot approve their own edit.
        </div>
      )}

      {r.five_whys && (
        <Card title="5 Whys">
          <ol className="space-y-2 text-sm">
            {r.five_whys.map((w) => (
              <li key={w.why}>
                <div className="text-muted">
                  {w.why}. {w.question}
                </div>
                <div>{w.answer || <span className="text-muted">(to be filled in by the team)</span>}</div>
                {w.evidence.length > 0 && <div className="text-xs text-muted">evidence: {w.evidence.join(", ")}</div>}
              </li>
            ))}
          </ol>
        </Card>
      )}

      {r.fishbone && (
        <Card title="Fishbone (6M)">
          <div className="grid gap-3 md:grid-cols-3">
            {CATS.map((c) => {
              const causes = r.fishbone?.[c] || [];
              return (
                <div key={c} className="rounded-md border border-border p-2">
                  <div className="mb-1 text-xs font-semibold uppercase text-muted">{c}</div>
                  {causes.length === 0 ? (
                    <div className="text-xs text-muted">none recorded</div>
                  ) : (
                    <ul className="space-y-1 text-xs">
                      {causes.map((x) => (
                        <li key={x.cause}>
                          {x.cause} <span className="text-muted">({x.incidents.join(", ")})</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              );
            })}
          </div>
        </Card>
      )}

      {isEng && !locked && data.rca_status !== "NONE" && (
        <Card title="Edit RCA">
          <div className="space-y-2 text-xs">
            <label className="block">
              Root cause
              <input className="input mt-1 w-full" value={rcValue} onChange={(e) => setRootCause(e.target.value)} />
            </label>
            <label className="block">
              Corrective actions (one per line)
              <textarea className="input mt-1 h-20 w-full" value={actValue} onChange={(e) => setActions(e.target.value)} />
            </label>
            <button
              className="btn"
              disabled={busy}
              onClick={() =>
                act(
                  () =>
                    api.put(`/api/problems/${ref}/rca`, {
                      rca: {
                        root_cause: rcValue,
                        corrective_actions: actValue
                          .split("\n")
                          .map((s) => s.trim())
                          .filter(Boolean),
                      },
                    }),
                  "save RCA"
                )
              }
            >
              Save edits
            </button>
          </div>
        </Card>
      )}

      {isIc && locked && !data.known_error && (
        <Card title="Record known error">
          <div className="flex gap-2 text-xs">
            <input
              className="input flex-1"
              placeholder="workaround for first-line support"
              value={workaround}
              onChange={(e) => setWorkaround(e.target.value)}
            />
            <button
              className="btn"
              disabled={busy || workaround.trim().length < 5}
              onClick={() => act(() => api.post(`/api/problems/${ref}/known-error`, { workaround }), "known error")}
            >
              Save
            </button>
          </div>
        </Card>
      )}

      <Card title={`Linked incidents (${data.incidents.length})`}>
        <Table head={["Incident", "Severity", "Status", "Detected", "Downtime", "Recorded root cause"]}>
          {data.incidents.map((i) => (
            <tr key={i.ref}>
              <td className="td font-mono text-xs">
                <Link className="text-accent" href={`/incidents/${i.ref}`}>
                  {i.ref}
                </Link>
              </td>
              <td className="td">
                <SeverityBadge severity={i.severity} />
              </td>
              <td className="td">
                <StatusBadge status={i.status} />
              </td>
              <td className="td text-xs">{time(i.detected_at)}</td>
              <td className="td text-xs">{i.downtime_minutes == null ? "—" : `${i.downtime_minutes.toFixed(0)} min`}</td>
              <td className="td text-xs">{i.root_cause || "—"}</td>
            </tr>
          ))}
        </Table>
      </Card>
    </div>
  );
}
