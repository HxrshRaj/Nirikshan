"use client";

import { useState } from "react";
import { api, atLeast, getUser } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { time } from "@/lib/format";
import { Card, Empty, ErrorBox, Loading, Stat, Table } from "@/components/ui";

interface Summary {
  n: number;
  mean_minutes: number | null;
  median_minutes: number | null;
  p90_minutes: number | null;
}
interface Kpis {
  window: { from: string; to: string; days: number };
  incidents: number;
  simulated_incidents: number;
  open_incidents: number;
  mtta: Summary;
  mttr: Summary;
  by_severity: Record<string, { mtta: Summary; mttr: Summary }>;
  downtime_minutes_total: number;
  downtime_minutes_by_line: Record<string, number>;
  downtime_minutes_by_tool: Record<string, number>;
  repeat_incidents: number;
  repeat_incident_rate: number | null;
  repeat_window_days: number;
  ack_target_breaches: number;
  ack_target_breach_rate: number | null;
  problems_open: number;
  known_errors_active: number;
}
interface Person {
  email: string;
  name: string;
}
interface Shift {
  index: number;
  start: string;
  end: string;
  primary: Person;
  secondary: Person;
  manager: string;
}
interface Policy {
  severity: string;
  steps: { after_minutes: number; target: string }[];
  open_bridge_when_production_down: boolean;
  ack_target_minutes: number;
}

const mins = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(1)} min`);
const rate = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);

function Bars({ data }: { data: Record<string, number> }) {
  const max = Math.max(1, ...Object.values(data));
  if (Object.keys(data).length === 0) return <Empty>No production-impacting downtime in this window.</Empty>;
  return (
    <div className="space-y-2">
      {Object.entries(data).map(([k, v]) => (
        <div key={k} className="grid grid-cols-[90px_1fr_80px] items-center gap-2 text-xs">
          <span className="font-mono">{k}</span>
          <div className="h-2 rounded-full bg-border">
            <div className="h-2 rounded-full bg-accent" style={{ width: `${(v / max) * 100}%` }} />
          </div>
          <span className="text-right text-muted">{v.toFixed(0)} min</span>
        </div>
      ))}
    </div>
  );
}

export default function ProductionPage() {
  const [days, setDays] = useState(90);
  const k = useApi<Kpis>(`/api/production/kpis?days=${days}`);
  const sched = useApi<{ rotation: string; shift_hours: number; shifts: Shift[] }>(`/api/oncall/schedule?hours=48`);
  const pols = useApi<Policy[]>(`/api/escalation/policies`);
  const [msg, setMsg] = useState<string | null>(null);
  const isAdmin = atLeast(getUser()?.role, "ADMIN");

  async function seed() {
    setMsg(null);
    try {
      await api.post(`/api/production/seed`);
      await Promise.all([k.reload(), sched.reload(), pols.reload()]);
      setMsg("simulated fab data seeded");
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "failed");
    }
  }

  if (k.loading && !k.data) return <Loading />;
  if (k.error) return <ErrorBox message={k.error.message} />;
  const d = k.data;
  if (!d) return <Empty>No data</Empty>;

  return (
    <div className="space-y-6">
      <div className="rounded-md border border-warn/50 bg-warn/10 px-3 py-2 text-xs text-warn">
        SIMULATED DATA: factory incidents here come from the seeded fab simulator ({d.simulated_incidents} of{" "}
        {d.incidents} incidents in the window are simulated). Lines, tools and people are fictional.
      </div>
      <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
        <span>Window</span>
        {[7, 30, 90].map((n) => (
          <button key={n} className={`btn ${n === days ? "border-accent text-accent" : ""}`} onClick={() => setDays(n)}>
            {n} days
          </button>
        ))}
        <span>
          {time(d.window.from)} → {time(d.window.to)}
        </span>
        {isAdmin && d.incidents === 0 && (
          <button className="btn" onClick={seed}>
            Seed simulated fab data
          </button>
        )}
        {msg && <span>{msg}</span>}
      </div>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Stat label="MTTA (mean)" value={mins(d.mtta.mean_minutes)} sub={`median ${mins(d.mtta.median_minutes)} · p90 ${mins(d.mtta.p90_minutes)}`} />
        <Stat label="MTTR (mean)" value={mins(d.mttr.mean_minutes)} sub={`median ${mins(d.mttr.median_minutes)} · p90 ${mins(d.mttr.p90_minutes)}`} />
        <Stat
          label="Downtime"
          value={`${(d.downtime_minutes_total / 60).toFixed(1)} h`}
          sub={`${d.downtime_minutes_total.toFixed(0)} min, production-impacting`}
          tone="bad"
        />
        <Stat
          label="Repeat-incident rate"
          value={rate(d.repeat_incident_rate)}
          sub={`${d.repeat_incidents} repeats (same signature + tool within ${d.repeat_window_days} d)`}
          tone="warn"
        />
        <Stat label="Ack-target breaches" value={rate(d.ack_target_breach_rate)} sub={`${d.ack_target_breaches} of ${d.incidents}`} />
        <Stat label="Problems / known errors" value={`${d.problems_open} / ${d.known_errors_active}`} sub={`${d.open_incidents} incidents open`} />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Downtime by line">
          <Bars data={d.downtime_minutes_by_line} />
        </Card>
        <Card title="Downtime by tool">
          <Bars data={d.downtime_minutes_by_tool} />
        </Card>
      </div>

      <Card title="By severity">
        <Table head={["Severity", "MTTA mean", "MTTA p90", "MTTR mean", "MTTR p90", "n"]}>
          {Object.entries(d.by_severity).map(([s, v]) => (
            <tr key={s}>
              <td className="td">{s}</td>
              <td className="td">{mins(v.mtta.mean_minutes)}</td>
              <td className="td">{mins(v.mtta.p90_minutes)}</td>
              <td className="td">{mins(v.mttr.mean_minutes)}</td>
              <td className="td">{mins(v.mttr.p90_minutes)}</td>
              <td className="td">{v.mtta.n}</td>
            </tr>
          ))}
        </Table>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={`24x7 on-call: next 48 h (${sched.data?.shift_hours ?? 12} h shifts)`}>
          {sched.error ? (
            <Empty>No rotation yet. Seed the simulated fab data to create one.</Empty>
          ) : (
            <Table head={["Shift start", "Primary", "Secondary"]}>
              {(sched.data?.shifts || []).map((s) => (
                <tr key={s.index}>
                  <td className="td">{time(s.start)}</td>
                  <td className="td">{s.primary.name}</td>
                  <td className="td text-muted">{s.secondary.name}</td>
                </tr>
              ))}
            </Table>
          )}
          {sched.data?.shifts?.[0] && <div className="mt-2 text-xs text-muted">Manager escalation: {sched.data.shifts[0].manager}</div>}
        </Card>
        <Card title="Escalation policy (record-only: no pager is wired)">
          <Table head={["Severity", "Steps", "Ack target", "Bridge if line down"]}>
            {(pols.data || []).map((pl) => (
              <tr key={pl.severity}>
                <td className="td">{pl.severity}</td>
                <td className="td text-xs">{pl.steps.length ? pl.steps.map((s) => `+${s.after_minutes}m ${s.target}`).join(" → ") : "none"}</td>
                <td className="td">{pl.ack_target_minutes} min</td>
                <td className="td">{pl.open_bridge_when_production_down ? "yes" : "no"}</td>
              </tr>
            ))}
          </Table>
        </Card>
      </div>
    </div>
  );
}
