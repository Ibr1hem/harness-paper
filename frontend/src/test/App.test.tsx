import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import App, { Heatmap, parseUsdPerMillion, ResearchProgress } from "../App";
import type { ResearchLifecycle } from "../api";

const eventSources: MockEventSource[] = [];

class MockEventSource {
  close = vi.fn();
  addEventListener = vi.fn();
  constructor(public url: string) { eventSources.push(this); }
}

beforeEach(() => {
  location.hash = "";
  eventSources.length = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const body = input.endsWith("/experiments") ? [] : input.endsWith("/models") || input.endsWith("/tasks") ? [] : {};
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  vi.stubGlobal("EventSource", MockEventSource);
});

afterEach(() => cleanup());

test("does not open a live event stream for a completed experiment", async () => {
  const experiment = {
    experiment_id: "EXP-COMPLETED", name: "Completed Pilot", mode: "engineering_smoke",
    status: "COMPLETED", manifest_hash: "abc", manifest: { benchmark_version: "test" },
    cost_tracking: { complete: false, status: "not_tracked", currency: "USD", missing_model_ids: ["model"], message: "Pricing was missing when locked." },
    planned_runs: 1, run_counts: { COMPLETED: 1 }, actual_cost_usd: 0, created_at: new Date().toISOString(),
  };
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const body = input.endsWith("/experiments") ? [experiment]
      : input.endsWith("/experiments/EXP-COMPLETED") ? experiment
      : input.includes("/runs?") ? []
      : input.endsWith("/analysis") ? { empty: true }
      : {};
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(<App />);
  expect(await screen.findByRole("heading", { name: "Completed Pilot" })).toBeInTheDocument();
  expect(screen.getByText("Not tracked")).toBeInTheDocument();
  expect(eventSources).toHaveLength(0);
});

test("paper export offers selectable ZIP contents and a combined PNG", async () => {
  const experiment = {
    experiment_id: "EXP-PAPER", name: "Paper Dataset", mode: "full_experiment",
    status: "COMPLETED", manifest_hash: "abc",
    manifest: { benchmark_version: "v2", stage: "FULL_EXPERIMENT" },
    planned_runs: 1, run_counts: { COMPLETED: 1 }, actual_cost_usd: 0,
    created_at: new Date().toISOString(),
  };
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const body = input.endsWith("/experiments") ? [experiment]
      : input.endsWith("/experiments/EXP-PAPER") ? experiment
      : input.includes("/experiments/EXP-PAPER/runs?") ? []
      : input.endsWith("/analysis") ? { empty: false, matrix: [] }
      : {};
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  const view = render(<App />);
  await screen.findByRole("heading", { name: "Paper Dataset" });
  fireEvent.click(within(view.container).getByRole("button", { name: "Export" }));
  expect(screen.getByRole("heading", { name: "Custom paper ZIP" })).toBeInTheDocument();
  expect(screen.getByLabelText(/Final analyzed dataset/)).toBeChecked();
  expect(screen.getByLabelText(/Raw attempts and events/)).toBeChecked();
  expect(screen.getByRole("button", { name: "Export Selected as ZIP" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Export Everything as PNG" })).toBeEnabled();
  expect(screen.getByLabelText("Figure file type")).toHaveValue("png");
});

test("does not open a replaying event stream for global running-state refreshes", async () => {
  const experiment = {
    experiment_id: "EXP-RUNNING", name: "Running Retry", mode: "engineering_smoke",
    status: "RUNNING", manifest_hash: "abc", manifest: { benchmark_version: "test" },
    planned_runs: 1, run_counts: { FAILED: 1 }, actual_cost_usd: 0, created_at: new Date().toISOString(),
  };
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const body = input.endsWith("/experiments") ? [experiment]
      : input.endsWith("/experiments/EXP-RUNNING") ? experiment
      : input.endsWith("/runs") ? []
      : input.endsWith("/analysis") ? { empty: true }
      : input.endsWith("/models") || input.endsWith("/tasks") ? []
      : {};
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  const view = render(<App />);
  expect(await screen.findByRole("heading", { name: "Running Retry" })).toBeInTheDocument();
  expect(eventSources).toHaveLength(0);
  fireEvent.click(within(view.container).getByRole("button", { name: "Quality Control" }));
  expect(eventSources).toHaveLength(0);
});

test("shows the truthful empty state when there are no experiments", async () => {
  const view = render(<App />);
  expect(await screen.findByText("No experiment configured yet.")).toBeInTheDocument();
  expect(screen.queryByText(/58.5%/)).not.toBeInTheDocument();
  fireEvent.click(within(view.container).getByRole("button", { name: "Harnesses" }));
  expect(screen.getByRole("heading", { name: "Four bounded harness conditions" })).toBeInTheDocument();
  expect(screen.getByText(/there is no H4/i)).toBeInTheDocument();
  expect(screen.getByText(/needs_external_information/)).toBeInTheDocument();
});

test.each([
  ["2", 2], ["2.00", 2], ["$2", 2], ["2$", 2], ["0.125", 0.125],
])("parses clear USD-per-million price format %s", (value, expected) => {
  expect(parseUsdPerMillion(value)).toBe(expected);
});

test.each(["", "$", "two", "2 USD", "-1", "1,000"])("rejects ambiguous price format %s", value => {
  expect(parseUsdPerMillion(value)).toBeNull();
});

test("explains heatmap scores, colors, harnesses, and sample counts", () => {
  render(<Heatmap data={[{ model_id: "sample/model", harness_id: "H2", score: 0.6, n: 5, coverage: 0.8, analyzable_n: 4, condition_n: 5 }]} />);
  expect(screen.getByText("How to read this map")).toBeInTheDocument();
  expect(screen.getByText("0.600")).toBeInTheDocument();
  expect(screen.getByText((_, element) => element?.tagName === "P" && element.textContent?.includes("condition score") === true)).toBeInTheDocument();
  expect(screen.getByText("0.500–0.749")).toBeInTheDocument();
  expect(screen.getByText("Mixed", { selector: ".legend-item small" })).toBeInTheDocument();
  expect(screen.getByLabelText("sample/model, H2 Plan + Tools: 60.0% condition score; 80% coverage")).toBeInTheDocument();
  expect(screen.getByText("80% coverage · 4/5")).toBeInTheDocument();
  expect(screen.getAllByText("No data")).toHaveLength(3);
});

test("renders the complete guided research progression and exact run counts", () => {
  const research: ResearchLifecycle = { title:"HARNESSHIFT RESEARCH",current_stage:"PILOT_1",benchmark:{ready_task_count:20},stages:[
    {id:"PILOT_0",slug:"pilot-0",name:"Pilot 0 — Engineering Smoke Run",description:"Infrastructure",purpose:"Engineering",benchmark:"fixture",task_count:5,model_count:10,harness_count:4,repetitions:1,planned_run_count:200,completed_run_count:200,status:"COMPLETED",requirements:[],evidence_label:"Engineering validation only",can_load:false},
    {id:"PILOT_1",slug:"pilot-1",name:"Pilot 1 — Research Signal Pilot",description:"Signal",purpose:"Signal",benchmark:"pilot",task_count:15,model_count:10,harness_count:4,repetitions:1,planned_run_count:600,completed_run_count:0,status:"READY",requirements:[],evidence_label:"Research pilot",can_load:true},
    {id:"PILOT_2",slug:"pilot-2",name:"Pilot 2 — Stability & Replication",description:"Replication",purpose:"Replication",benchmark:"pilot",task_count:10,model_count:10,harness_count:4,repetitions:2,planned_run_count:800,completed_run_count:0,status:"BLOCKED",requirements:[],evidence_label:"Replication pilot",can_load:false},
    {id:"FULL_EXPERIMENT",slug:"full-experiment",name:"Full Experiment — Paper Dataset",description:"Paper",purpose:"Paper",benchmark:"v2",task_count:72,model_count:10,harness_count:4,repetitions:3,planned_run_count:8640,completed_run_count:0,status:"BLOCKED",requirements:[],evidence_label:"PRIMARY PAPER DATASET",benchmark_ready_count:20,can_load:false},
  ]};
  render(<ResearchProgress research={research}/>);
  expect(screen.getByRole("heading",{name:"Research Progress"})).toBeInTheDocument();
  expect(screen.getByText("200 / 200 runs")).toBeInTheDocument();
  expect(screen.getByText("600 planned runs")).toBeInTheDocument();
  expect(screen.getByText("800 planned runs")).toBeInTheDocument();
  expect(screen.getByText((_,element)=>element?.tagName==="P"&&element.textContent?.includes("Benchmark: 20 / 72")===true)).toBeInTheDocument();
  expect(screen.getByText((_,element)=>element?.tagName==="P"&&element.textContent?.includes("8640 planned runs")===true)).toBeInTheDocument();
});

test("control center exposes Pilot 1 load and blocked-stage requirements", async () => {
  const view=render(<App/>);
  await screen.findByText("No experiment configured yet.");
  fireEvent.click(within(view.container).getByRole("button",{name:"Control Center"}));
  expect(screen.getByRole("button",{name:"Load Pilot 1"})).toBeInTheDocument();
  expect(screen.getAllByRole("button",{name:"View requirements"}).length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText((_,element)=>element?.tagName==="SPAN"&&element.textContent==="8640 runs")).toBeInTheDocument();
});
