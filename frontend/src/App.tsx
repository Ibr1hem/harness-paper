import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Experiment, type Model, type ResearchLifecycle, type Run, type Stage, type Task } from "./api";

type Page = "overview" | "control" | "runs" | "history" | "results" | "signal" | "stability" | "ranking" | "failures" | "figures" | "tables" | "export" | "models" | "tasks" | "harnesses" | "providers" | "qc" | "decisions" | "logs" | "health";
const nav: [string, [Page, string][]][] = [
  ["", [["overview", "Research Progress"]]],
  ["Experiment", [["control", "Control Center"], ["runs", "Live Runs"], ["history", "History"]]],
  ["Results", [["results", "Overview"], ["signal", "Research Signal"], ["stability", "Stability"], ["ranking", "Ranking"], ["failures", "Failures"]]],
  ["Paper", [["figures", "Figures"], ["tables", "Tables"], ["export", "Export"]]],
  ["Setup", [["models", "Models"], ["tasks", "Tasks"], ["harnesses", "Harnesses"], ["providers", "Providers"]]],
  ["Research", [["qc", "Quality Control"], ["decisions", "Decision Log"]]],
  ["System", [["logs", "Logs"], ["health", "Health"]]]
];

function Badge({ children }: { children: string }) { return <span className={`badge badge-${children.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")}`}>{children.replaceAll("_", " ")}</span>; }
function Empty({ children = "No experimental data yet." }: { children?: string }) { return <div className="empty"><span>∅</span><h3>{children}</h3><p>Configure and run an explicitly confirmed experiment to populate this view.</p></div>; }
function Toast({ message, clear }: { message: string; clear: () => void }) { useEffect(() => { const id = setTimeout(clear, 5000); return () => clearTimeout(id); }, [clear]); return <button className="toast" onClick={clear}>{message}</button>; }
function Modal({ title, children, confirm, onConfirm, close }: { title: string; children: React.ReactNode; confirm: string; onConfirm: () => void; close: () => void }) { return <div className="modal-backdrop" role="presentation"><div className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><h2 id="modal-title">{title}</h2>{children}<div className="actions"><button className="secondary" onClick={close}>Cancel</button><button className="danger" onClick={onConfirm}>{confirm}</button></div></div></div>; }

const count = (experiment: Experiment | null, names: string[]) => names.reduce((sum, name) => sum + (experiment?.run_counts?.[name] ?? 0), 0);
const fallbackStages: Stage[] = [
  { id:"PILOT_0",slug:"pilot-0",name:"Pilot 0 — Engineering Smoke Run",description:"Validates the experiment infrastructure.",purpose:"Engineering validation",benchmark:"v2-fixture-1",task_count:5,model_count:10,harness_count:4,repetitions:1,planned_run_count:200,completed_run_count:200,status:"COMPLETED",requirements:[],evidence_label:"Engineering validation only — not included in final research statistics",can_load:false },
  { id:"PILOT_1",slug:"pilot-1",name:"Pilot 1 — Research Signal Pilot",description:"Tests whether measurable Model × Harness effects exist using a balanced 15-task research subset.",purpose:"Research signal",benchmark:"v2-pilot1-2",task_count:15,model_count:10,harness_count:4,repetitions:1,planned_run_count:600,completed_run_count:0,status:"READY",requirements:[],evidence_label:"Research pilot — exploratory, not final paper dataset",can_load:true },
  { id:"PILOT_2",slug:"pilot-2",name:"Pilot 2 — Stability & Replication",description:"Tests whether Pilot 1 effects repeat across runs.",purpose:"Replication",benchmark:"v2-pilot2-2",task_count:10,model_count:10,harness_count:4,repetitions:2,planned_run_count:800,completed_run_count:0,status:"BLOCKED",requirements:[],evidence_label:"Replication pilot — exploratory, not final paper dataset",can_load:false },
  { id:"FULL_EXPERIMENT",slug:"full-experiment",name:"Full Experiment — Paper Dataset",description:"Produces the frozen primary paper dataset.",purpose:"Primary paper experiment",benchmark:"v2",task_count:72,model_count:10,harness_count:4,repetitions:3,planned_run_count:8640,completed_run_count:0,status:"BLOCKED",requirements:[],evidence_label:"PRIMARY PAPER DATASET",benchmark_ready_count:20,can_load:false },
];

export function parseUsdPerMillion(value: string): number | null {
  const normalized = value.trim().replace(/^\$/, "").replace(/\$$/, "").trim();
  if (!/^\d+(\.\d+)?$/.test(normalized)) return null;
  const amount = Number(normalized);
  return Number.isFinite(amount) && amount >= 0 ? amount : null;
}

export default function App() {
  const [page, setPage] = useState<Page>((location.hash.slice(1) as Page) || "overview");
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [activeId, setActiveId] = useState<string>("");
  const [active, setActive] = useState<Experiment | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [analysis, setAnalysis] = useState<any>(null);
  const [research, setResearch] = useState<ResearchLifecycle>({ title:"HARNESSHIFT RESEARCH", stages:fallbackStages, benchmark:{ ready_task_count:20, target_task_count:72, status:"DRAFT" } });
  const [toast, setToast] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const refreshInFlight = useRef(false);
  const fullRefreshQueued = useRef(false);
  const lastAnalysisRefresh = useRef(0);

  const refresh = useCallback(async (mode: "full" | "event" = "full") => {
    if (refreshInFlight.current) {
      if (mode === "full") fullRefreshQueued.current = true;
      return;
    }
    refreshInFlight.current = true;
    try {
      let id = activeId;
      if (mode === "full" || !id) {
        const [list, lifecycle] = await Promise.all([api.get<Experiment[]>("/experiments"), api.get<ResearchLifecycle>("/research/stages")]);
        if (Array.isArray(lifecycle?.stages)) setResearch(lifecycle);
        setExperiments(list);
        const primary = list.find(item=>item.manifest?.stage==="FULL_EXPERIMENT"&&["COMPLETED","COMPLETED_WITH_WARNINGS"].includes(item.status));
        id = id || primary?.experiment_id || list[0]?.experiment_id || "";
      }
      if (!id) { setLoading(false); return; }
      setActiveId(id);
      const now = Date.now();
      const refreshRuns = mode === "full";
      const refreshAnalysis = mode === "full" || now - lastAnalysisRefresh.current >= 30_000;
      const [item, runRows, metrics] = await Promise.all([
        api.get<Experiment>(`/experiments/${id}`),
        refreshRuns ? api.get<Run[]>(`/experiments/${id}/runs?compact=true`) : Promise.resolve(null),
        refreshAnalysis ? api.get<any>(`/experiments/${id}/analysis`) : Promise.resolve(null),
      ]);
      setActive(item);
      if (mode === "event" && item.status !== "RUNNING") fullRefreshQueued.current = true;
      if (runRows) setRuns(runRows);
      if (metrics) { setAnalysis(metrics); lastAnalysisRefresh.current = Date.now(); }
      setError("");
    } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
    finally {
      refreshInFlight.current = false;
      setLoading(false);
      if (fullRefreshQueued.current) {
        fullRefreshQueued.current = false;
        window.setTimeout(() => void refresh("full"), 0);
      }
    }
  }, [activeId]);

  useEffect(() => { void refresh("full"); }, [refresh]);
  useEffect(() => {
    if (!activeId || active?.status !== "RUNNING") return;
    let stopped = false;
    let refreshTimer: number | undefined;
    const poll = async () => {
      await refresh("event");
      if (!stopped) refreshTimer = window.setTimeout(poll, 2_000);
    };
    refreshTimer = window.setTimeout(poll, 2_000);
    return () => {
      stopped = true;
      if (refreshTimer !== undefined) window.clearTimeout(refreshTimer);
    };
  }, [activeId, active?.status, refresh]);
  const go = (next: Page) => { location.hash = next; setPage(next); };
  if (loading) return <div className="splash">Loading research console…</div>;

  return <div className="shell">
    <aside>
      <div className="brand"><div className="mark">HS</div><div><strong>HarnessShift</strong><small>Research Console · v3</small></div></div>
      <nav>{nav.map(([group, links]) => <div className="nav-group" key={group}>{group && <label>{group}</label>}{links.map(([id, label]) => <button className={page === id ? "active" : ""} onClick={() => go(id)} key={id}>{label}</button>)}</div>)}</nav>
      <div className="scope"><label>Active experiment</label><select value={activeId} onChange={event => setActiveId(event.target.value)}><option value="">None</option>{experiments.map(item => <option key={item.experiment_id} value={item.experiment_id}>{item.name}</option>)}</select></div>
    </aside>
    <main>
      <header><div><span className="eyebrow">Bounded inference research</span><h1>{nav.flatMap(item => item[1]).find(item => item[0] === page)?.[1]}</h1></div><div className="header-status">{active ? <><Badge>{active.status}</Badge><code>{active.manifest_hash?.slice(0, 12) ?? "unlocked"}</code></> : <Badge>NO EXPERIMENT</Badge>}</div></header>
      {error && <div className="alert"><strong>Request failed</strong><span>{error}</span><button onClick={() => setError("")}>×</button></div>}
      <PageContent page={page} active={active} runs={runs} analysis={analysis} research={research} refresh={refresh} notify={setToast} fail={setError} experiments={experiments} setActiveId={setActiveId} />
    </main>
    {toast && <Toast message={toast} clear={() => setToast("")} />}
  </div>;
}

function PageContent(props: { page: Page; active: Experiment | null; runs: Run[]; analysis: any; research: ResearchLifecycle; refresh: () => Promise<void>; notify: (s: string) => void; fail: (s: string) => void; experiments: Experiment[]; setActiveId: (s: string) => void }) {
  if (props.page === "control") return <ControlCenter {...props} />;
  if (props.page === "runs") return <RunTable runs={props.runs} costTracked={props.active?.cost_tracking?.complete} />;
  if (props.page === "history") return <History experiments={props.experiments} select={props.setActiveId} />;
  if (["overview", "results"].includes(props.page)) return <Overview active={props.active} runs={props.runs} analysis={props.analysis} research={props.research} />;
  if (props.page === "signal") return <ResearchSignal analysis={props.analysis} active={props.active} />;
  if (props.page === "stability") return <Stability analysis={props.analysis} active={props.active} />;
  if (props.page === "ranking") return <Ranking analysis={props.analysis} />;
  if (props.page === "failures") return <RunTable runs={props.runs.filter(run => !["COMPLETED", "QUEUED", "RUNNING"].includes(run.status))} costTracked={props.active?.cost_tracking?.complete} />;
  if (props.page === "figures") return <PaperFigures active={props.active} analysis={props.analysis} />;
  if (props.page === "tables") return <PaperTables active={props.active} analysis={props.analysis} />;
  if (props.page === "export") return <Export active={props.active} notify={props.notify} fail={props.fail} />;
  if (props.page === "models") return <Models />;
  if (props.page === "tasks") return <Tasks research={props.research} />;
  if (props.page === "harnesses") return <Harnesses active={props.active} runs={props.runs} />;
  if (props.page === "providers" || props.page === "health") return <Health />;
  if (props.page === "qc") return <QC analysis={props.analysis} />;
  if (props.page === "decisions") return <DecisionLog active={props.active} notify={props.notify} />;
  if (props.page === "logs") return <EventLog active={props.active} />;
  return <Empty />;
}

export function ResearchProgress({ research }: { research: ResearchLifecycle }) {
  return <section className="research-progress" aria-label="Research stage progression">
    <div className="progress-heading"><div><span className="eyebrow">HARNESSHIFT RESEARCH</span><h2>Research Progress</h2><p>Engineering validation → research signal → replication → primary paper experiment</p></div><span className="benchmark-count">Benchmark v2 <strong>{research.benchmark?.ready_task_count ?? 0} / 72</strong></span></div>
    <div className="stage-flow">{research.stages.map((stage,index)=><Fragment key={stage.id}><article className={`stage-card stage-${stage.status.toLowerCase().replaceAll("_","-")}`}><div className="panel-title"><span className="stage-index">{index}</span><Badge>{stage.status}</Badge></div><h3>{stage.name.split(" — ")[0]}</h3><strong>{stage.name.split(" — ")[1]}</strong><p>{stage.id === "FULL_EXPERIMENT" ? <>{`Benchmark: ${stage.benchmark_ready_count ?? research.benchmark?.ready_task_count ?? 0} / 72`}<br/>{stage.planned_run_count} planned runs</> : stage.status === "COMPLETED" ? `${stage.completed_run_count} / ${stage.planned_run_count} runs` : `${stage.planned_run_count} planned runs`}</p><small>{stage.evidence_label}</small></article>{index<research.stages.length-1&&<span className="stage-arrow" aria-hidden="true">→</span>}</Fragment>)}</div>
  </section>;
}

function Pilot1Review({ research }: { research: ResearchLifecycle }) {
  const stage = research.stages.find(item => item.id === "PILOT_1");
  const [review, setReview] = useState<any>(null);
  useEffect(() => { if (stage?.status === "COMPLETED") void api.get<any>("/research/pilot-1/review").then(setReview); }, [stage?.status]);
  if (!review) return null;
  const metrics = [
    ["Planned / terminal", `600 / ${review.completed_conditions}`],
    ["Answered successfully", review.successful_conditions],
    ["Infrastructure failures", review.infrastructure_failures],
    ["Grader failures", review.grader_failures],
    ["QC warnings", review.qc_warnings],
    ["Open high / critical QC", review.critical_qc_open],
    ["Integrity-safe reversals", review.ranking_reversals.length],
    ["Tool executions · all outcomes", review.tool_calls],
    ["Total billed cost", `$${review.cost_usd.toFixed(4)}`],
    ["Aggregate execution latency", `${Math.round(review.latency_ms / 1000)} s`],
  ];
  return <section className="panel"><div className="panel-title"><div><h2>Pilot 1 Review</h2><p>No-signal outcomes remain valid; this gate checks research integrity, not hypothesis direction.</p></div><Badge>{review.eligible_for_pilot_2 ? "ELIGIBLE FOR PILOT 2" : "QC BLOCKED"}</Badge></div><div className="metric-grid">{metrics.map(([label, value]) => <div className="metric" key={String(label)}><small>{label}</small><strong>{value}</strong></div>)}</div></section>;
}

function Overview({ active, runs, analysis, research }: { active: Experiment | null; runs: Run[]; analysis: any; research: ResearchLifecycle }) {
  if (!active) return <div className="stack"><ResearchProgress research={research}/><Pilot1Review research={research}/><Empty children="No experiment configured yet." /></div>;
  const total = active.planned_runs ?? runs.length, done = count(active, ["COMPLETED"]), failed = count(active, ["FAILED", "TIMEOUT", "MODEL_UNAVAILABLE"]), running = count(active, ["RUNNING", "PLANNING", "TOOL_EXECUTION", "DRAFTING", "VERIFYING", "FINALIZING", "GRADING"]);
  const percent = total ? Math.round((done + failed) / total * 1000) / 10 : 0;
  const retryCounts = active.retry_summary?.counts ?? {}, retryCancelled = retryCounts.CANCELLED ?? 0;
  const retryTotal = Math.max(0, (active.retry_summary?.total ?? 0) - retryCancelled);
  const retryDone = ["COMPLETED", "FAILED", "TIMEOUT", "BUDGET_BLOCKED", "MODEL_UNAVAILABLE", "INVALID_CONFIG"].reduce((sum, status) => sum + (retryCounts[status] ?? 0), 0);
  const retryPercent = retryTotal ? Math.round(retryDone / retryTotal * 1000) / 10 : 0;
  const costTracked = active.cost_tracking?.complete !== false;
  const qcOpen = analysis?.qc?.filter((item:any) => !["resolved","recovered"].includes(item.resolution_status)).length ?? 0;
  const qcHandled = (analysis?.qc?.length ?? 0) - qcOpen;
  return <div className="stack"><ResearchProgress research={research}/><Pilot1Review research={research}/><section className="hero"><div><span className="eyebrow">{active.experiment_id}</span><h2>{active.name}</h2><p>{active.mode.replaceAll("_", " ")} · {active.manifest.benchmark_version}</p></div><div className={`cost ${costTracked ? "" : "cost-untracked"}`}><small>{costTracked ? "ACTUAL COST" : "COST"}</small><strong>{costTracked ? `$${active.actual_cost_usd.toFixed(4)}` : "Not tracked"}</strong>{!costTracked && <span>{active.cost_tracking?.message}</span>}</div></section>
    <section className="metric-grid">{[["Planned", total], ["Completed", done], ["Running", running], ["Failed", failed], ["Remaining", Math.max(0, total - done - failed)]].map(([label, value]) => <div className="metric" key={label}><small>{label}</small><strong>{value}</strong></div>)}</section>
    <section className="panel"><div className="panel-title"><h3>Overall progress</h3><span>{percent}%</span></div><div className="progress"><i style={{ width: `${percent}%` }} /></div></section>
    {active.retry_summary && active.retry_summary.total > 0 && <section className="panel"><div className="panel-title"><h3>Retry activity</h3><span>{retryPercent}% of active retry rows terminal</span></div><div className="progress"><i style={{ width: `${retryPercent}%` }} /></div><div className="metric-grid"><div className="metric"><small>Queued</small><strong>{active.retry_summary.queued}</strong></div><div className="metric"><small>Running</small><strong>{active.retry_summary.in_progress-active.retry_summary.queued}</strong></div><div className="metric"><small>Succeeded</small><strong>{retryCounts.COMPLETED??0}</strong></div><div className="metric"><small>Failed</small><strong>{(retryCounts.FAILED??0)+(retryCounts.TIMEOUT??0)+(retryCounts.MODEL_UNAVAILABLE??0)}</strong></div><div className="metric"><small>Duplicate rows retired</small><strong>{retryCancelled}</strong></div></div></section>}
    {analysis?.empty ? <Empty /> : <><section className="panel"><div className="panel-title"><h3>Latest measured results</h3><span>Stored observations only</span></div><Heatmap data={analysis?.matrix ?? []} /></section><section className="split"><div className="panel"><h3>Provider activity</h3>{["openai", "openrouter"].map(provider => <div className="row" key={provider}><strong>{provider}</strong><span>{runs.filter(run => run.provider === provider && run.status === "COMPLETED").length} completed</span></div>)}</div><div className="panel"><h3>Quality control</h3><p>{qcOpen ? `${qcOpen} open finding(s) require review. ${qcHandled} historical or recovered finding(s) are retained for transparency.` : analysis?.qc?.length ? `No open findings. ${qcHandled} historical or recovered finding(s) are retained for transparency.` : "No QC findings in stored observations."}</p></div></section></>}
  </div>;
}

function ControlCenter({ active, refresh, notify, fail, setActiveId, research }: any) {
  const [modal, setModal] = useState<string>(""), [expanded, setExpanded] = useState<string>("");
  const [preflight, setPreflight] = useState<any>(null);
  const [caps,setCaps]=useState({openai:0,openrouter:0,global:0});
  useEffect(()=>{if(active?.manifest?.budget)setCaps({openai:active.manifest.budget.provider_caps_usd?.openai??0,openrouter:active.manifest.budget.provider_caps_usd?.openrouter??0,global:active.manifest.budget.global_cap_usd??0})},[active?.experiment_id]);
  const act = async (fn: () => Promise<any>, message: string) => { try { await fn(); setModal(""); notify(message); await refresh(); } catch (cause) { fail(cause instanceof Error ? cause.message : String(cause)); } finally { setModal(""); } };
  const loadStage = (stage:Stage, supersedesExperimentId?:string) => act(async()=>{const preset=await api.get<any>(`/presets/${stage.slug}`);const {planned_runs,target_planned_runs,evidence_label,stage_status,requirements,can_load,...payload}=preset;void planned_runs;void target_planned_runs;void evidence_label;void stage_status;void requirements;void can_load;if(supersedesExperimentId)payload.supersedes_experiment_id=supersedesExperimentId;const item=await api.post<Experiment>("/experiments",payload);setActiveId(item.experiment_id)},`${stage.name} draft loaded — no provider calls made`);
  const skipPilot2=async()=>{if(!window.confirm("Skip Pilot 2? This methodology decision is permanent and will be recorded in the Decision Log."))return;const reason=window.prompt("Record why replication is being deferred to the Full Experiment:");if(!reason)return;await act(()=>api.post("/research/pilot-2/skip",{confirmation:"SKIP PILOT 2",reason}),"Pilot 2 skip decision recorded")};
  const cards=<section className="panel"><div className="panel-title"><div><h2>Experiment presets</h2><p>Loading creates a draft only. Lock, preflight, and deliberate start confirmation remain separate.</p></div></div><div className="preset-grid">{research.stages.map((stage:Stage)=><article className="preset-card" key={stage.id}><div className="panel-title"><span className="eyebrow">{stage.id.replace("_"," ")}</span><Badge>{stage.status}</Badge></div><h3>{stage.name}</h3><p>{stage.description}</p><div className="preset-matrix"><span><strong>{stage.model_count}</strong> models</span><span><strong>{stage.harness_count}</strong> harnesses</span><span><strong>{stage.task_count}</strong> tasks</span><span><strong>{stage.repetitions}</strong> repetition{stage.repetitions===1?"":"s"}</span><span><strong>{stage.planned_run_count}</strong> runs</span></div><p className="cost-preview">Estimated cost: {stage.cost_plan?.available&&stage.cost_plan.estimated_total_cost?`$${stage.cost_plan.estimated_total_cost.minimum.toFixed(2)}–$${stage.cost_plan.estimated_total_cost.maximum.toFixed(2)}`:"Not available — pricing incomplete"}</p>{stage.id==="FULL_EXPERIMENT"&&<p><strong>Benchmark v2: {stage.benchmark_ready_count ?? research.benchmark.ready_task_count} / 72 tasks ready</strong></p>}<button className={stage.can_load?"":"secondary"} onClick={()=>stage.experiment_id?setActiveId(stage.experiment_id):stage.can_load?void loadStage(stage):setExpanded(expanded===stage.id?"":stage.id)}>{stage.experiment_id?"View experiment":stage.can_load?`Load ${stage.name.split(" — ")[0]}`:"View requirements"}</button>{stage.id==="PILOT_2"&&stage.status==="READY"&&!stage.experiment_id&&<button className="secondary" onClick={()=>void skipPilot2()}>Skip Pilot 2</button>}{expanded===stage.id&&<div className="requirements"><h4>{stage.name.split(" — ")[0]} is not yet available.</h4>{stage.requirements.map(item=><div className={item.met?"requirement met":"requirement"} key={item.label}><span>{item.met?"✓":"×"}</span>{item.label}</div>)}</div>}</article>)}</div></section>;
  if (!active) return <div className="stack">{cards}</div>;
  const matrix = active.planned_runs ?? 0;
  const queuedRetries = active.retry_summary?.queued ?? 0;
  const retryableFailures = active.retry_summary?.retryable_failures ?? 0;
  const runtimeCompatible = active.runtime_compatibility?.compatible !== false;
  const retryAvailable = runtimeCompatible && ["COMPLETED", "STOPPED"].includes(active.status) && (queuedRetries > 0 || retryableFailures > 0);
  const retryLabel = !runtimeCompatible ? "Fresh experiment required" : active.status === "RUNNING" ? "Retry in progress" : queuedRetries > 0 ? `Run queued retries (${queuedRetries})` : retryableFailures > 0 ? `Retry Failed (${retryableFailures})` : "No failures to retry";
  const pilot1Stage = research.stages.find((stage: Stage) => stage.id === "PILOT_1");
  const full=active.manifest.stage==="FULL_EXPERIMENT";
  const estimate=active.manifest.cost_plan;
  return <div className="stack">{cards}<section className="panel"><div className="panel-title"><div><h2>{active.name}</h2><p>{active.status === "DRAFT" ? "Configuration is editable until lock." : "Manifest is immutable."}</p></div><Badge>{active.status}</Badge></div><div className="matrix"><strong>{active.manifest.selected_model_ids.length}</strong><span>models</span><b>×</b><strong>{active.manifest.selected_harnesses.length}</strong><span>harnesses</span><b>×</b><strong>{active.manifest.selected_task_ids.length}</strong><span>tasks</span><b>×</b><strong>{active.manifest.repetitions}</strong><span>repetitions</span><b>=</b><strong>{matrix}</strong><span>runs</span></div></section>
    <section className="panel"><div className="panel-title"><div><h3>Cost planner & hard caps</h3><p>{estimate?.method??"Pricing estimate will be available when all selected model prices are known."}</p></div><Badge>{active.manifest.budget_caps_confirmed?"CAPS CONFIRMED":"CONFIRM CAPS"}</Badge></div>{estimate?.available&&<div className="metric-grid"><div className="metric"><small>Model calls</small><strong>{estimate.estimated_model_calls.minimum}–{estimate.estimated_model_calls.maximum}</strong></div><div className="metric"><small>Token range</small><strong>{estimate.estimated_token_range.minimum.toLocaleString()}–{estimate.estimated_token_range.maximum.toLocaleString()}</strong></div><div className="metric"><small>OpenAI estimate</small><strong>${estimate.estimated_provider_cost.openai?.minimum.toFixed(2)}–${estimate.estimated_provider_cost.openai?.maximum.toFixed(2)}</strong></div><div className="metric"><small>OpenRouter estimate</small><strong>${estimate.estimated_provider_cost.openrouter?.minimum.toFixed(2)}–${estimate.estimated_provider_cost.openrouter?.maximum.toFixed(2)}</strong></div><div className="metric"><small>Total estimate</small><strong>${estimate.estimated_total_cost.minimum.toFixed(2)}–${estimate.estimated_total_cost.maximum.toFixed(2)}</strong></div></div>}<div className="budget-fields"><label>OpenAI cap (USD)<input type="number" min="0.01" step="0.01" disabled={active.status!=="DRAFT"} value={caps.openai} onChange={event=>setCaps({...caps,openai:Number(event.target.value)})}/></label><label>OpenRouter cap (USD)<input type="number" min="0.01" step="0.01" disabled={active.status!=="DRAFT"} value={caps.openrouter} onChange={event=>setCaps({...caps,openrouter:Number(event.target.value)})}/></label><label>Global cap (USD)<input type="number" min="0.01" step="0.01" disabled={active.status!=="DRAFT"} value={caps.global} onChange={event=>setCaps({...caps,global:Number(event.target.value)})}/></label><button disabled={active.status!=="DRAFT"||caps.openai<=0||caps.openrouter<=0||caps.global<=0} onClick={()=>act(()=>api.patch(`/experiments/${active.experiment_id}/budget`,{global_cap_usd:caps.global,provider_caps_usd:{openai:caps.openai,openrouter:caps.openrouter}}),"Hard caps explicitly confirmed")}>Save & Confirm Hard Caps</button></div></section>
    <section className="panel"><h3>Safe execution sequence</h3><p>Live preflight normally uses four capability calls per selected model to verify text, JSON, tool calling, and tool-result continuation. One bounded recovery is allowed when an initial text or JSON response is empty, truncated, or malformed.</p><div className="steps"><button disabled={active.status !== "DRAFT"} onClick={() => act(() => api.post(`/experiments/${active.experiment_id}/lock`), "Manifest locked")}>1 · Lock Experiment</button><button disabled={active.status !== "LOCKED"} onClick={() => act(async () => { const value = await api.post(`/experiments/${active.experiment_id}/preflight`); setPreflight(value); return value; }, "Preflight complete")}>2 · Run Live Preflight</button><button disabled={!preflight?.ready || active.status !== "LOCKED"} onClick={() => setModal("start")}>3 · ▶ {full?"Start Full Paper Experiment":`Start ${active.name.split(" — ")[0]}`}</button></div>{preflight && <div className="checks"><h4>{preflight.ready ? "SOFTWARE READY — USER PREFLIGHT COMPLETE" : "BLOCKED — resolve every required check"}</h4>{preflight.checks.map((check: any) => <div className={check.ok ? "check ok" : "check bad"} key={check.id}><span>{check.ok ? (check.required === false ? "○" : "✓") : "×"}</span><strong>{check.section} · {check.id}</strong><small>{check.message}</small></div>)}</div>}</section>
    <section className="actions panel"><button disabled={active.status !== "RUNNING"} onClick={() => act(() => api.post(`/experiments/${active.experiment_id}/pause`), "Dispatch paused; active requests may finish")}>Pause</button><button disabled={active.status !== "PAUSED"} onClick={() => act(() => api.post(`/experiments/${active.experiment_id}/resume`), "Experiment resumed")}>Resume</button><button className="danger" disabled={!['RUNNING','PAUSED'].includes(active.status)} onClick={() => setModal("stop")}>Stop</button><button className="secondary" disabled={!retryAvailable} onClick={() => setModal("retry")}>{retryLabel}</button>{!runtimeCompatible&&active.manifest.stage==="PILOT_1"&&pilot1Stage&&<button onClick={()=>void loadStage(pilot1Stage,active.experiment_id)}>Load fresh Pilot 1</button>}{!runtimeCompatible&&<p>{active.runtime_compatibility?.message}</p>}</section>
    {modal === "start" && <Modal title={full?"START FULL PAPER EXPERIMENT?":"Start experiment?"} confirm={full?"Start Full Experiment":"Start Experiment"} close={() => setModal("")} onConfirm={() => act(() => api.post(`/experiments/${active.experiment_id}/start`, { confirmation: full?"START FULL PAPER EXPERIMENT":"START EXPERIMENT", preflight_id: preflight.preflight_id }), "Experiment started")}><p>{full?"This run is intended to produce the primary research dataset. ":""}This dispatches {matrix} real conditions when live provider mode is enabled.</p><pre>{JSON.stringify({models:active.manifest.selected_model_ids.length,harnesses:active.manifest.selected_harnesses.length,tasks:active.manifest.selected_task_ids.length,repetitions:active.manifest.repetitions,planned_runs:matrix,benchmark:active.manifest.benchmark_version,manifest:active.manifest_hash,git_commit:active.manifest.reproducibility?.git_commit_hash,provider_caps:active.manifest.budget.provider_caps_usd,global_hard_cap:active.manifest.budget.global_cap_usd},null,2)}</pre></Modal>}
    {modal === "stop" && <Modal title="Stop experiment?" confirm="Stop Experiment" close={() => setModal("")} onConfirm={() => act(() => api.post(`/experiments/${active.experiment_id}/stop`, { confirmation: "STOP EXPERIMENT" }), "Experiment stopped; completed evidence is safe")}><p>No new work will be dispatched. Completed observations remain immutable.</p></Modal>}
    {modal === "retry" && <Modal title="Retry failed runs?" confirm="Start Retry Batch" close={() => setModal("")} onConfirm={() => act(() => api.post(`/experiments/${active.experiment_id}/retry-failed`, { confirmation: "RETRY FAILED RUNS" }), "Retry batch started")}><p>{queuedRetries > 0 ? `${queuedRetries} queued retry rows were found. Duplicate rows will be safely cancelled before one retry per failed source is dispatched.` : `${retryableFailures} failed runs will be retried now. Original failures remain immutable.`}</p><p>The button stays disabled while the retry batch is running. Stop the experiment if you need to quit the batch.</p></Modal>}
  </div>;
}

function RunTable({ runs, costTracked }: { runs: Run[]; costTracked?: boolean }) { const [query, setQuery] = useState(""), [selected, setSelected] = useState<any>(null); const filtered = runs.filter(run => JSON.stringify(run).toLowerCase().includes(query.toLowerCase())); return <section className="panel table-panel"><div className="panel-title"><h3>Condition runs</h3><input placeholder="Filter model, harness, task, status…" value={query} onChange={e => setQuery(e.target.value)} /></div>{!filtered.length ? <Empty children="No runs match this view." /> : <div className="table-wrap"><table><thead><tr><th>Status</th><th>Model</th><th>Harness</th><th>Task</th><th>Score</th><th>Tokens</th><th>Cost</th><th>Latency</th></tr></thead><tbody>{filtered.map(run => <tr key={run.run_id} onClick={() => void api.get(`/runs/${run.run_id}`).then(setSelected)}><td><Badge>{run.status}</Badge></td><td>{run.model_id}</td><td>{run.harness_id}</td><td>{run.task_id}</td><td>{run.score ?? "—"}</td><td>{run.total_tokens}</td><td>{costTracked === false ? "Not tracked" : `$${run.cost_usd.toFixed(4)}`}</td><td>{Math.round(run.execution_latency_ms)} ms</td></tr>)}</tbody></table></div>}{selected && <div className="inspector"><button onClick={() => setSelected(null)}>Close</button><h3>Run evidence</h3><code>{selected.run_id}</code><div className="timeline">{selected.events.map((event: any) => <div key={event.event_id}><time>{new Date(event.timestamp).toLocaleTimeString()}</time><strong>{event.event_type.replaceAll("_", " ")}</strong><span>{event.status}</span></div>)}</div><details open><summary>Full observable evidence</summary><pre>{JSON.stringify({ normalized_input: selected.normalized_input, execution_configuration: selected.raw_request, operational_plan: selected.operational_plan, draft: selected.draft, verification: selected.verification, final_answer: selected.final_answer, grader_input: selected.grader_input, grader_output: selected.grader_output, tool_observations: selected.tool_observations, usage: { input_tokens: selected.input_tokens, output_tokens: selected.output_tokens, total_tokens: selected.total_tokens, tool_calls: selected.tool_calls, tool_failures: selected.tool_failures, cost_usd: costTracked === false ? "not tracked" : selected.cost_usd }, provider_metadata: selected.provider_metadata, raw_response: selected.raw_response, timing_ms: { queue_wait: selected.queue_wait_ms, provider_wait: selected.provider_wait_ms, execution: selected.execution_latency_ms, tools: selected.tool_latency_ms, grading: selected.grading_latency_ms, total_wall: selected.total_wall_time_ms }, errors: { type: selected.failure_type, code: selected.error_code, message: selected.error_message } }, null, 2)}</pre></details></div>}</section>; }

const harnessKey: Record<string, string> = { H0: "Direct", H1: "Tools", H2: "Plan + Tools", H3: "Verify + Tools" };
const scoreBands = [
  ["critical", "0.000–0.249", "Very low"],
  ["low", "0.250–0.499", "Low"],
  ["mixed", "0.500–0.749", "Mixed"],
  ["strong", "0.750–0.999", "Strong"],
  ["full", "1.000", "All passed"],
  ["missing", "—", "No completed data"],
] as const;
function scoreBand(value: number | null | undefined): string { if (value == null) return "missing"; if (value < .25) return "critical"; if (value < .5) return "low"; if (value < .75) return "mixed"; if (value < 1) return "strong"; return "full"; }
export function Heatmap({ data }: { data: any[] }) {
  const models = [...new Set<string>(data.map(row => row.model_id))];
  return <div className="heatmap-block">
    <div className="heatmap-explanation"><strong>How to read this map</strong><p>Each number is the condition score: completed grader scores plus zero-valued bounded experimental failures. Configuration, infrastructure, and grader failures reduce coverage instead of being scored as model failures. Ranking is suppressed unless every cell has full coverage.</p></div>
    <div className="score-legend" aria-label="Heatmap score color indicators">{scoreBands.map(([band, range, meaning]) => <div className="legend-item" key={band}><i className={`legend-swatch heat-${band}`} aria-hidden="true"/><span><strong>{range}</strong><small>{meaning}</small></span></div>)}</div>
    <div className="harness-key" aria-label="Harness column indicators">{Object.entries(harnessKey).map(([id,name]) => <span key={id}><strong>{id}</strong> {name}</span>)}</div>
    <div className="heatmap"><div className="heatmap-corner">Model</div>{Object.entries(harnessKey).map(([id,name]) => <strong key={id} title={`${id}: ${name}`}>{id}<small>{name}</small></strong>)}{models.map(model => <Fragment key={model}><label>{model}</label>{Object.keys(harnessKey).map(harness => { const row = data.find(item => item.model_id === model && item.harness_id === harness); const value = row?.score as number | null | undefined; const band = scoreBand(value); const detail = value == null ? "No analyzable observations" : `${(value*100).toFixed(1)}% condition score; ${(row.coverage*100).toFixed(0)}% coverage`; return <div key={`${model}-${harness}`} className={`heat heat-${band}`} title={`${model} × ${harness}: ${detail}`} aria-label={`${model}, ${harness} ${harnessKey[harness]}: ${detail}`}><strong>{value == null ? "—" : value.toFixed(3)}</strong><small>{value == null ? "No data" : `${(row.coverage*100).toFixed(0)}% coverage · ${row.analyzable_n}/${row.condition_n}`}</small></div>; })}</Fragment>)}</div>
  </div>;
}
function Ranking({ analysis }: { analysis: any }) { if (!analysis || analysis.empty) return <Empty />; return <div className="split">{Object.entries(analysis.rankings).map(([harness, ranks]: any) => <section className="panel" key={harness}><h3>{harness} ranking</h3>{Object.entries(ranks).sort((a: any,b: any) => a[1]-b[1]).map(([model, rank]: any) => <div className="rank row" key={model}><strong>{rank}</strong><span>{model}</span></div>)}</section>)}<section className="panel wide"><h3>Ranking stability</h3>{analysis.stability.map((item: any) => <div className="row" key={item.left+item.right}><strong>{item.left} ↔ {item.right}</strong><span>Kendall τ {item.kendall_tau?.toFixed(3) ?? "n/a"} · Spearman ρ {item.spearman_rho?.toFixed(3) ?? "n/a"}</span></div>)}<p>{analysis.reversals.length} pairwise reversal(s) detected.</p></section></div>; }
function ResearchSignal({analysis,active}:{analysis:any;active:Experiment|null}) { if(!active||!analysis||analysis.empty)return <Empty children="No Pilot 1 research signal is available yet."/>;const signal=analysis.research_signal??{};return <div className="stack"><section className="panel"><div className="panel-title"><div><h2>Research Signal</h2><p>Harness effects relative to H0 Direct. Pilot results are descriptive and exploratory.</p></div><Badge>EXPLORATORY</Badge></div><div className="table-wrap"><table><thead><tr><th>Model</th><th>Harness</th><th>Δ Score vs H0</th><th>Δ Cost</th><th>Δ Latency</th><th>Δ Tool Calls</th><th>Δ Tokens</th><th>Δ Failures</th></tr></thead><tbody>{(signal.delta_over_h0??[]).map((row:any)=><tr key={row.model_id+row.harness_id}><td>{row.model_id}</td><td>{row.harness_id}</td><td>{row.delta_score.toFixed(3)}</td><td>${row.delta_cost_usd.toFixed(4)}</td><td>{Math.round(row.delta_latency_ms)} ms</td><td>{row.delta_tool_calls.toFixed(2)}</td><td>{Math.round(row.delta_tokens)}</td><td>{row.delta_failures}</td></tr>)}</tbody></table></div></section><section className="split"><div className="panel"><h3>Harness sensitivity</h3>{(signal.models_by_harness_sensitivity??[]).map((row:any)=><div className="row" key={row.model_id}><span>{row.model_id}</span><strong>{row.maximum_absolute_delta.toFixed(3)}</strong></div>)}</div><div className="panel"><h3>Ranking reversals</h3><strong>{signal.ranking_reversal_count??0}</strong><p>{signal.statistical_note}</p></div></section></div>}
function Stability({analysis,active}:{analysis:any;active:Experiment|null}) { if(!active||!analysis||analysis.empty)return <Empty children="No repeated observations are available yet."/>;const replication=analysis.replication??{};return <div className="stack"><section className="panel"><div className="panel-title"><div><h2>Stability</h2><p>Model × Harness × Task observations retain every repetition.</p></div><Badge>REPLICATION</Badge></div><p>{replication.statistical_note}</p><div className="table-wrap"><table><thead><tr><th>Model</th><th>Harness</th><th>Task</th><th>Repetitions</th><th>Consistency</th><th>Mean ± SD</th><th>Min–Max</th><th>Avg cost</th><th>Avg tools</th></tr></thead><tbody>{(replication.observations??[]).map((row:any)=><tr key={row.model_id+row.harness_id+row.task_id}><td>{row.model_id}</td><td>{row.harness_id}</td><td>{row.task_id}</td><td>{row.repetitions.join(", ")}</td><td>{(row.success_consistency*100).toFixed(0)}%</td><td>{row.mean_score.toFixed(3)} ± {row.standard_deviation?.toFixed(3)??"n/a"}</td><td>{row.minimum.toFixed(3)}–{row.maximum.toFixed(3)}</td><td>${row.average_cost_usd.toFixed(4)}</td><td>{row.average_tool_calls.toFixed(2)}</td></tr>)}</tbody></table></div></section><section className="panel"><h3>Ranking consistency across repetitions</h3>{(replication.rank_consistency??[]).map((row:any)=><div className="row" key={row.left+row.right}><strong>{row.left} ↔ {row.right}</strong><span>Kendall τ {row.kendall_tau?.toFixed(3)??"n/a"} · Spearman ρ {row.spearman_rho?.toFixed(3)??"n/a"}</span></div>)}</section>{analysis.pilot1_vs_pilot2&&<section className="panel"><h3>Pilot 1 vs Pilot 2 ranking</h3><p>{analysis.pilot1_vs_pilot2.note}</p>{analysis.pilot1_vs_pilot2.comparisons.map((row:any)=><div className="row" key={row.harness_id}><strong>{row.harness_id}</strong><span>Kendall τ {row.kendall_tau?.toFixed(3)??"n/a"} · Spearman ρ {row.spearman_rho?.toFixed(3)??"n/a"}</span></div>)}</section>}</div>}
const resultLabel=(active:Experiment)=>active.manifest.stage==="FULL_EXPERIMENT"?"PRIMARY PAPER DATASET":"PILOT / EXPLORATORY — NOT PRIMARY PAPER RESULT";
function Figures({ active, analysis }: { active: Experiment | null; analysis: any }) { if (!active || analysis?.empty) return <Empty />; return <section className="panel"><div className="panel-title"><div><h3>Model × Harness Performance Heatmap</h3><Badge>{resultLabel(active)}</Badge></div><div className="actions">{["svg","pdf","png"].map(format => <a className="button secondary" href={`/api/experiments/${active.experiment_id}/export/figure.${format}${format === 'png' ? '?dpi=300' : ''}`} key={format}>Export {format.toUpperCase()}</a>)}</div></div><Heatmap data={analysis.matrix} /><p className="caption">Experiment {active.experiment_id} · Stage {active.manifest.stage??"PILOT_0"} · Benchmark {active.manifest.benchmark_version} · Manifest {active.manifest_hash}</p></section>; }
function Tables({ active, analysis }: { active: Experiment | null; analysis: any }) { if (!active || analysis?.empty) return <Empty />; return <section className="panel"><div className="panel-title"><div><h3>Model × Harness table</h3><Badge>{resultLabel(active)}</Badge></div><div className="actions">{[["csv","CSV"],["json","JSON"],["latex","LaTeX"],["markdown","Markdown"]].map(([format,label]) => <a className="button secondary" href={`/api/experiments/${active.experiment_id}/export/table.${format}`} key={format}>{label}</a>)}</div></div><Heatmap data={analysis.matrix} /></section>; }
function PaperFigures({active,analysis}:{active:Experiment|null;analysis:any}) {
  if(!active||analysis?.empty)return <Empty/>;
  const figures=[["model-harness-heatmap","Model x Harness Performance Heatmap"],["harness-delta","Harness Delta Over H0"],["ranking-by-harness","Ranking by Harness"],["cost-vs-performance","Cost vs Performance"],["tool-usage","Tool Usage"],["execution-latency","Execution Latency"],["failure-tool-behavior","Failure / Tool Behavior"],["repetition-stability","Repetition Stability"]];
  const accounting=analysis.paper_analysis?.accounting;
  return <div className="stack"><section className="panel"><div className="panel-title"><div><h3>Paper Figures</h3><p>{analysis.analysis_version} | N={accounting?.analyzed_conditions??"-"} | missing {accounting?.missing_conditions??0}</p></div><Badge>{analysis.paper_analysis?.paper_readiness??resultLabel(active)}</Badge></div><Heatmap data={analysis.matrix}/></section>{figures.map(([id,title])=><section className="panel" key={id}><div className="panel-title"><div><h3>{title}</h3><small>Binary task success | available-case analysis</small></div><div className="actions">{["svg","pdf","png","csv","json"].map(format=><a className="button secondary" href={`/api/experiments/${active.experiment_id}/export/figures/${id}.${format}${format==="png"?"?dpi=300":""}`} key={format}>{format.toUpperCase()}</a>)}<a className="button secondary" href={`/api/experiments/${active.experiment_id}/export/figures/${id}/metadata.json`}>Metadata</a></div></div></section>)}</div>;
}
function PaperTables({active,analysis}:{active:Experiment|null;analysis:any}) {
  if(!active||analysis?.empty)return <Empty/>;
  const tables=[["experiment-completion","Experiment Completion"],["model-harness-performance","Model x Harness Performance"],["harness-delta","Harness Effect Relative to H0"],["model-ranking","Model Ranking by Harness"],["cost-efficiency","Cost & Efficiency"],["tool-failure-behavior","Tool / Failure Behavior"],["inferential-model","Inferential Model"],["pairwise-comparisons","Pairwise Comparisons"],["missingness-sensitivity","Missingness Sensitivity"],["repetition-stability","Repetition Stability"]];
  return <div className="stack"><section className="panel"><h3>Paper Tables</h3><p>Primary denominator: N={analysis.paper_analysis?.accounting?.analyzed_conditions??"-"}. Missing observations remain null.</p><Heatmap data={analysis.matrix}/></section>{tables.map(([id,title])=><section className="panel" key={id}><div className="panel-title"><div><h3>{title}</h3><small>{analysis.analysis_version}</small></div><div className="actions">{[["csv","CSV"],["json","JSON"],["latex","LaTeX"],["markdown","Markdown"]].map(([format,label])=><a className="button secondary" href={`/api/experiments/${active.experiment_id}/export/tables/${id}.${format}`} key={format}>{label}</a>)}</div></div></section>)}</div>;
}
const paperExportSections = [
  ["final_dataset", "Final analyzed dataset", "Selected final outcomes, analyzable rows, and declared missing conditions."],
  ["raw_attempts", "Raw attempts and events", "All immutable retry attempts and the observable event log."],
  ["tables", "Paper tables", "Every paper table as CSV, JSON, Markdown, and LaTeX."],
  ["figures", "Paper figures", "All eight figures in the format selected below, with metadata."],
  ["statistics", "Statistical analysis", "Inferential model, pairwise comparisons, and sensitivity results."],
  ["qc", "Quality control", "QC findings and readiness evidence."],
  ["provenance", "Manifest and provenance", "Original locked manifest, amendments, and source metadata."],
] as const;

function Export({ active, notify, fail }: { active: Experiment | null; notify: (s:string)=>void; fail:(s:string)=>void }) {
  const [sections, setSections] = useState<string[]>(paperExportSections.map(([id]) => id));
  const [figureFormat, setFigureFormat] = useState("png");
  const [busy, setBusy] = useState("");
  if (!active) return <Empty />;

  const download = async (path: string, filename: string, method = "GET", body?: object) => {
    setBusy(filename);
    try {
      const response = await fetch(path, {
        method,
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!response.ok) throw new Error(await response.text());
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
      notify(`${filename} exported`);
    } catch (error) {
      fail(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy("");
    }
  };
  const toggle = (id: string) => setSections(current => current.includes(id) ? current.filter(value => value !== id) : [...current, id]);
  const experimentId = active.experiment_id;

  return <div className="stack">
    <section className="panel"><Badge>{resultLabel(active)}</Badge><p>Only Full Experiment observations are primary paper evidence. Pilot exports remain explicitly exploratory.</p></section>
    <section className="panel">
      <div className="panel-title"><div><h3>Custom paper ZIP</h3><p>Choose exactly what the ZIP contains.</p></div><button className="secondary" onClick={() => setSections(sections.length === paperExportSections.length ? [] : paperExportSections.map(([id]) => id))}>{sections.length === paperExportSections.length ? "Clear all" : "Select all"}</button></div>
      <div className="export-options">{paperExportSections.map(([id, label, description]) => <label className="export-option" key={id}><input type="checkbox" checked={sections.includes(id)} onChange={() => toggle(id)} /><span><strong>{label}</strong><small>{description}</small></span></label>)}</div>
      <div className="export-controls"><label>Figure file type<select value={figureFormat} onChange={event => setFigureFormat(event.target.value)} disabled={!sections.includes("figures")}><option value="png">PNG</option><option value="svg">SVG</option><option value="pdf">PDF</option></select></label><button disabled={!sections.length || !!busy} onClick={() => void download(`/api/experiments/${experimentId}/export/paper-bundle`, `${experimentId}-paper-export.zip`, "POST", { sections, figure_format: figureFormat })}>{busy.endsWith("paper-export.zip") ? "Building ZIP..." : "Export Selected as ZIP"}</button></div>
    </section>
    <div className="split">
      <section className="panel"><h3>All figures as one PNG</h3><p>A single 2 x 4 contact sheet containing all eight publication figures and the analysis denominator.</p><button disabled={!!busy} onClick={() => void download(`/api/experiments/${experimentId}/export/paper-overview.png?dpi=150`, `${experimentId}-all-paper-figures.png`)}>{busy.endsWith("all-paper-figures.png") ? "Rendering PNG..." : "Export Everything as PNG"}</button></section>
      <section className="panel"><h3>Full reproducibility package</h3><p>The original complete archive remains available, including manifest, source label, events, runs, analysis, tasks, pricing, and decisions.</p><button disabled={!!busy} onClick={() => void download(`/api/experiments/${experimentId}/export/package`, `${experimentId}-reproducibility.zip`, "POST")}>Export Experiment Package</button></section>
      <section className="panel wide"><h3>Raw observations</h3><p>Every repetition is retained; no pre-averaging or cross-stage mixing.</p><div className="actions">{["csv","json","jsonl"].map(format => <a className="button secondary" href={`/api/experiments/${experimentId}/export/runs.${format}`} key={format}>Runs {format.toUpperCase()}</a>)}</div></section>
    </div>
  </div>;
}
function History({ experiments, select }: { experiments: Experiment[]; select:(s:string)=>void }) { return <section className="panel">{!experiments.length ? <Empty /> : experiments.map(item => <button className="history row" key={item.experiment_id} onClick={() => select(item.experiment_id)}><div><strong>{item.name}</strong><small>{new Date(item.created_at).toLocaleString()} · {item.experiment_id}</small></div><Badge>{item.status}</Badge></button>)}</section>; }
function Models() {
  const [models,setModels]=useState<Model[]>([]);
  const load=()=>api.get<Model[]>("/models").then(setModels);
  useEffect(()=>{void load()},[]);
  const edit=async(model:Model)=>{const replacement=window.prompt("Exact provider model ID. HarnessShift will not alias or substitute it.",model.model_id);if(!replacement||replacement===model.model_id)return;await api.patch(`/models/${model.model_id}`,{replacement_model_id:replacement});await load()};
  const price=async(model:Model)=>{
    const input=window.prompt("INPUT price in USD per 1,000,000 tokens. Accepted examples: 2, 2.00, $2, or 2$.",model.input_price_per_1m===null?"":String(model.input_price_per_1m));
    if(input===null)return;
    const output=window.prompt("OUTPUT price in USD per 1,000,000 tokens. Accepted examples: 2, 2.00, $2, or 2$.",model.output_price_per_1m===null?"":String(model.output_price_per_1m));
    if(output===null)return;
    const inputAmount=parseUsdPerMillion(input),outputAmount=parseUsdPerMillion(output);
    if(inputAmount===null||outputAmount===null){window.alert("Invalid price. Enter a non-negative USD amount such as 2, 2.00, $2, or 2$. Do not enter a per-token price.");return;}
    const now=new Date();
    await api.patch(`/models/${model.model_id}`,{input_price_per_1m:inputAmount,output_price_per_1m:outputAmount,price_currency:"USD",price_source:"manual",price_effective_date:now.toISOString().slice(0,10),price_verified_at:now.toISOString(),notes:"Manual price override entered in the Models screen."});await load()
  };
  const formatted=(value:number|null)=>value===null?"Not set":`$${new Intl.NumberFormat("en-US",{minimumFractionDigits:2,maximumFractionDigits:6}).format(value)} USD`;
  const sourceLabel=(model:Model)=>model.price_source==="manual"?"Manual override":model.price_source?.includes("openrouter.ai")?"OpenRouter catalog":model.price_source?.includes("openai.com")?"Official OpenAI pricing":"Unknown source";
  return <section className="panel table-panel"><div className="panel-title"><div><h3>Frozen model registry</h3><p>Standard, non-cached text prices in USD per 1,000,000 tokens. Entering <strong>2</strong> means <strong>$2.00 per million tokens</strong>, not $2 per token. Formats 2, 2.00, $2, and 2$ are accepted.</p></div><span>Changes apply to experiments locked after the update</span></div><div className="table-wrap"><table><thead><tr><th>Family</th><th>Generation</th><th>Model ID</th><th>Provider</th><th>Input / 1M tokens</th><th>Output / 1M tokens</th><th>Price source</th><th>Actions</th></tr></thead><tbody>{models.map(model=><tr key={model.model_id}><td>{model.family}</td><td>{model.generation}</td><td><code>{model.model_id}</code>{model.notes&&<small>{model.notes}</small>}</td><td>{model.provider}</td><td>{formatted(model.input_price_per_1m)}</td><td>{formatted(model.output_price_per_1m)}</td><td><small>{model.price_source?.startsWith("https://")?<a href={model.price_source} target="_blank" rel="noreferrer">{sourceLabel(model)}</a>:sourceLabel(model)}{model.price_effective_date&&<><br />Checked {model.price_effective_date}</>}</small></td><td><button className="secondary" onClick={()=>void edit(model)}>Edit ID</button> <button className="secondary" onClick={()=>void price(model)}>Override prices</button></td></tr>)}</tbody></table></div></section>;
}
function Tasks({research}:{research:ResearchLifecycle}) { const [tasks,setTasks]=useState<Task[]>([]); useEffect(()=>{void api.get<Task[]>("/tasks").then(setTasks)},[]);const benchmark=research.benchmark??{};const groups=[{label:"Engineering fixtures",items:tasks.filter(task=>task.validity==="fixture")},{label:"Pilot 1 research tasks",items:tasks.filter(task=>task.pilot==="pilot_1")}];return <div className="stack"><section className="panel"><div className="panel-title"><div><h2>Benchmark v2</h2><p>Research tasks must validate before stage membership. Frozen versions are immutable; changes require v2.1 or another new version.</p></div><Badge>{benchmark.status??"DRAFT"}</Badge></div><div className="metric-grid"><div className="metric"><small>Engineering fixtures</small><strong>{benchmark.engineering_fixtures??5}</strong></div><div className="metric"><small>Pilot 1</small><strong>{benchmark.pilot_1_tasks??20}</strong></div><div className="metric"><small>Pilot 2 subset</small><strong>{benchmark.pilot_2_subset??10}</strong></div><div className="metric"><small>Full benchmark</small><strong>{benchmark.ready_task_count??20} / 72</strong></div></div><div className="split"><div><h4>Difficulty</h4>{Object.entries(benchmark.difficulty??{}).map(([key,value])=><div className="row" key={key}><span>{key}</span><strong>{String(value)}</strong></div>)}</div><div><h4>Tool requirement</h4>{Object.entries(benchmark.tool_requirement??{}).map(([key,value])=><div className="row" key={key}><span>{key}</span><strong>{String(value)}</strong></div>)}</div></div><button disabled={benchmark.ready_task_count!==72||benchmark.status==="FROZEN"} onClick={()=>void api.post("/benchmarks/v2/freeze",{confirmation:"FREEZE BENCHMARK v2"})}>Freeze Benchmark</button>{benchmark.ready_task_count!==72&&<p>Freeze blocked: {benchmark.ready_task_count??20} / 72 valid research tasks are ready.</p>}</section>{groups.map(group=><section className="panel" key={group.label}><div className="panel-title"><h3>{group.label}</h3><span>{group.items.length}</span></div>{group.items.map(task=><div className="task row" key={task.task_id}><div><strong>{task.task_id}</strong><small>{task.task_type} · {task.difficulty} · {task.tool_requirement??"none"} · tools: {task.allowed_tools.join(", ") || "none"}</small></div><Badge>{task.validation_status??task.validity.toUpperCase()}</Badge></div>)}</section>)}</div>; }
const harnessDefinitions = [
  {
    id: "H0", name: "Direct", purpose: "Baseline model capability without orchestration.",
    flow: "Task → one model call → final answer",
    modelCalls: "Exactly 1", tools: "None. Any attempted tool call fails the run.",
    prompts: "Answer the task directly. Do not use tools or describe a plan.\nTASK: {task.prompt}",
    jsonContract: "No harness-control JSON. The provider returns final-answer text. A task may independently ask for JSON as its answer.",
    stored: ["normalized input", "raw request", "final answer", "token usage", "provider metadata", "grader evidence", "timings"],
  },
  {
    id: "H1", name: "Tool-Enabled", purpose: "Measure the benefit of straightforward read-only tool access.",
    flow: "Task → model → optional allowed tool calls/results → model → final answer",
    modelCalls: "1 to max_iterations", tools: "Only tools allow-listed by the task; max_tool_calls and max_iterations are enforced.",
    prompts: "Use available read-only tools only when useful, then provide a final answer.\nTASK: {task.prompt}",
    jsonContract: JSON.stringify({ id: "allowed_tool_id", call_id: "provider_call_id", arguments: { parameter: "value" } }, null, 2),
    stored: ["normalized tool call", "tool arguments", "tool result or structured error", "final answer", "token/tool usage", "provider metadata", "grader evidence", "timings"],
  },
  {
    id: "H2", name: "Plan + Tools", purpose: "Measure whether explicit operational planning improves tool selection and answers.",
    flow: "Task → structured operational plan → H1 bounded tool loop → synthesis → final answer",
    modelCalls: "1 planning call + 1 to max_iterations execution calls", tools: "No tool in planning; task-allowed read-only tools during execution.",
    prompts: "PLAN: Return one JSON object matching the contract below.\nEXECUTE: Execute this recorded operational plan with bounded read-only tools, then answer.\nPLAN: {plan JSON}\nTASK: {task.prompt}",
    jsonContract: JSON.stringify({ needs_external_information: false, information_needed: ["public fact needed"], planned_tools: ["allowed_tool_id"], answer_strategy: "concise public strategy" }, null, 2),
    stored: ["operational_plan object", "every tool observation", "final answer", "token/tool usage", "provider metadata for every call", "grader evidence", "timings"],
  },
  {
    id: "H3", name: "Verify + Tools", purpose: "Measure whether one bounded verification/revision pass improves results.",
    flow: "Task → H1 bounded research → draft → one verification call → optional one revision → final answer",
    modelCalls: "1 to max_iterations research calls + 1 verification + optional 1 revision", tools: "Task-allowed tools during initial research. Corrective tool calls are rejected in this version.",
    prompts: "VERIFY: Check factual support, requirements, calculations, conflicts, completeness, and format; return the JSON contract below.\nREVISE (only when needed): Revise the draft once using the recorded verification. Return only the final answer.",
    jsonContract: JSON.stringify({ valid: true, issues: ["publicly stated issue"], needs_correction: false }, null, 2),
    stored: ["draft", "verification object", "optional revised final answer", "every tool observation", "token/tool usage", "provider metadata for every call", "grader evidence", "timings"],
  },
];

function Harnesses({ active, runs }: { active: Experiment | null; runs: Run[] }) {
  const [tasks, setTasks] = useState<Task[]>([]);
  useEffect(() => { void api.get<Task[]>("/tasks").then(setTasks); }, []);
  const selectedTasks = tasks.filter(task => active?.manifest.selected_task_ids?.includes(task.task_id));
  const allowedTools = [...new Set(selectedTasks.flatMap(task => task.allowed_tools))];
  const limits = active?.manifest.limits ?? null;
  const reproducibility = active?.manifest.reproducibility ?? {};
  return <div className="stack">
    <section className="panel"><div className="panel-title"><div><h2>Four bounded harness conditions</h2><p>The IDs are H0, H1, H2, and H3—there is no H4. H0 is the first of the four conditions.</p></div><Badge>VERSIONED</Badge></div>
      {active ? <div className="split harness-context"><div><h4>Active experiment configuration</h4><pre>{JSON.stringify({ experiment_id: active.experiment_id, harness_versions: reproducibility.harness_versions, prompt_template_versions: reproducibility.prompt_template_versions, limits }, null, 2)}</pre></div><div><h4>Selected task tool permissions</h4><pre>{JSON.stringify({ allowed_tool_ids: allowedTools, tasks: selectedTasks.map(task => ({ task_id: task.task_id, allowed_tools: task.allowed_tools })) }, null, 2)}</pre></div></div> : <p>Select an experiment to see its frozen limits, versions, task permissions, and actual usage.</p>}
    </section>
    {harnessDefinitions.map(definition => {
      const completed = runs.filter(run => run.harness_id === definition.id && run.status === "COMPLETED");
      const tokens = completed.reduce((sum, run) => sum + run.total_tokens, 0);
      const toolCalls = completed.reduce((sum, run) => sum + run.tool_calls, 0);
      const modelCalls = completed.reduce((sum, run) => sum + (Array.isArray((run as any).provider_metadata) ? (run as any).provider_metadata.length : 0), 0);
      return <section className="panel harness-detail" key={definition.id}>
        <div className="panel-title"><div><span className="eyebrow">{definition.id}</span><h2>{definition.name}</h2><p>{definition.purpose}</p></div><Badge>BOUNDED</Badge></div>
        <div className="metric-grid harness-metrics"><div className="metric"><small>Completed evidence</small><strong>{completed.length}</strong></div><div className="metric"><small>Recorded model calls</small><strong>{modelCalls}</strong></div><div className="metric"><small>Tool calls</small><strong>{toolCalls}</strong></div><div className="metric"><small>Tokens</small><strong>{tokens}</strong></div></div>
        <div className="split"><div><h4>Execution sequence</h4><p>{definition.flow}</p><h4>Model-call bound</h4><p>{definition.modelCalls}</p><h4>Tool policy</h4><p>{definition.tools}</p></div><div><h4>Stored observable evidence</h4><ul>{definition.stored.map(item => <li key={item}>{item}</li>)}</ul></div></div>
        <h4>Prompt templates</h4><pre>{definition.prompts}</pre>
        <h4>{definition.id === "H0" ? "Output contract" : definition.id === "H1" ? "Normalized tool-call JSON" : "Required structured JSON"}</h4><pre>{definition.jsonContract}</pre>
      </section>;
    })}
  </div>;
}
function Health() { const [health,setHealth]=useState<any>(null),[models,setModels]=useState<any>(null),[busy,setBusy]=useState(false),[searchBusy,setSearchBusy]=useState(false); const load=()=>api.get<any>("/system/health").then(setHealth); useEffect(()=>{void load()},[]); if(!health)return <div className="skeleton"/>; const check=async()=>{setBusy(true);try{await api.post("/providers/check");setModels(await api.post("/models/preflight"));await load()}finally{setBusy(false)}}; const checkSearch=async()=>{setSearchBusy(true);try{await api.post("/tools/search/check");await load()}finally{setSearchBusy(false)}}; const diagnostic=async()=>{const model=models?.models?.[0]?.model_id;if(!model)return;if(!window.confirm(`Run ONE non-research diagnostic on ${model}?\nPrompt: Return exactly: OK\nThis may incur a tiny provider charge.`))return;await api.post("/diagnostics",{confirmation:"RUN ONE DIAGNOSTIC REQUEST",model_id:model,diagnostic_type:"text"});alert("Diagnostic completed and was stored outside research analytics.")}; const search=health.tools.web_search; return <div className="split"><section className="panel"><div className="panel-title"><h3>Providers</h3><button onClick={()=>void check()} disabled={busy}>{busy?"Checking catalog…":"Check providers & exact models"}</button></div>{Object.entries(health.providers).map(([name,value]:any)=><div className="row" key={name}><strong>{name}</strong><span>{!value.configured?"Missing API key":value.reachable===null?"Configured · Not checked":value.reachable?`Reachable · ${value.status}`:`Unavailable · ${value.status}`}</span></div>)}{models?.models?.map((model:any)=><div className="row" key={model.model_id}><code>{model.model_id}</code><Badge>{model.available?"AVAILABLE":model.status}</Badge></div>)}<button className="secondary" disabled={!models?.ready} onClick={()=>void diagnostic()}>Run Diagnostic</button></section><section className="panel"><div className="panel-title"><h3>Search Provider</h3><button onClick={()=>void checkSearch()} disabled={searchBusy}>{searchBusy?"Checking SearXNG…":"Check SearXNG"}</button></div><div className="row"><strong>SearXNG</strong><Badge>{search.status?.toUpperCase()}</Badge></div><div className="row"><strong>Base URL</strong><code>{search.base_url}</code></div><div className="row"><strong>Status</strong><span>{search.status}{search.error_type?` · ${search.error_type}`:""}</span></div>{search.message&&<p>{search.message}</p>}</section><section className="panel"><h3>Read-only tools</h3>{Object.entries(health.tools).filter(([name])=>name!=="web_search").map(([name,value]:any)=><div className="row" key={name}><strong>{name}</strong><span>{value.ok?"Configured · usable · secured":"Unavailable"}</span></div>)}</section></div>; }
function QC({ analysis }: { analysis:any }) {
  if(!analysis || analysis.empty)return <Empty/>;
  const open=analysis.qc.filter((item:any)=>!["resolved","recovered"].includes(item.resolution_status));
  const handled=analysis.qc.filter((item:any)=>["resolved","recovered"].includes(item.resolution_status));
  const findings=(title:string,items:any[])=>items.length>0&&<div className="qc-group"><h4>{title}</h4>{items.map((item:any)=><div className="row qc-finding" key={item.run_id+item.code}><Badge>{item.resolution_status==="resolved"?"RESOLVED":item.resolution_status==="recovered"?"RECOVERED":item.severity.toUpperCase()}</Badge><div><strong>{item.code.replaceAll("_"," ")}</strong><small>{item.explanation}</small>{item.detail?.warnings&&<small>Normalization: {item.detail.warnings.join(", ")}</small>}</div><div className="qc-runs"><code>Original: {item.run_id}</code>{item.resolved_by_run_id&&<code>Resolved by: {item.resolved_by_run_id}</code>}</div></div>)}</div>;
  return <section className="panel"><div className="panel-title"><div><h3>Quality-control findings</h3><p>QC findings never alter immutable evidence or scores. Resolved and recovered findings remain visible for research transparency.</p></div><span>{open.length} open · {handled.length} handled</span></div>{!analysis.qc.length?<p>No QC findings in stored observations.</p>:<>{findings("Open findings",open)}{findings("Resolved or automatically recovered",handled)}</>}</section>;
}
function DecisionLog({ active, notify }: {active:Experiment|null;notify:(s:string)=>void}) { const [entries,setEntries]=useState<any[]>([]),[text,setText]=useState(""); const load=()=>api.get<any[]>(`/decision-log${active?`?experiment_id=${active.experiment_id}`:""}`).then(setEntries); useEffect(()=>{void load()},[active?.experiment_id]); return <div className="split"><section className="panel"><h3>Add immutable note</h3><textarea value={text} onChange={e=>setText(e.target.value)} placeholder="Record a methodological decision or instrumentation issue…"/><button disabled={!text.trim()} onClick={()=>void api.post("/decision-log",{experiment_id:active?.experiment_id,author:"researcher",category:"research_note",text}).then(()=>{setText("");notify("Decision recorded");return load()})}>Record decision</button></section><section className="panel"><h3>History</h3>{entries.map(entry=><div className="note" key={entry.entry_id}><strong>{entry.category}</strong><p>{entry.text}</p><small>{entry.author} · {new Date(entry.created_at).toLocaleString()}</small></div>)}</section></div>; }
function EventLog({active}:{active:Experiment|null}) { const [events,setEvents]=useState<any[]>([]); useEffect(()=>{if(!active)return; const source=new EventSource(`/api/experiments/${active.experiment_id}/events?tail=true`); source.onmessage=e=>setEvents(old=>[JSON.parse(e.data),...old].slice(0,200)); return()=>source.close()},[active?.experiment_id]); if(!active)return <Empty/>; return <section className="panel log"><h3>Live semantic events</h3>{events.map(event=><div key={event.event_id}><time>{event.timestamp}</time><strong>{event.event_type}</strong><code>{event.run_id}</code></div>)}</section>; }
