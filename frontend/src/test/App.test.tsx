import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import App, { Heatmap, parseUsdPerMillion } from "../App";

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
      : input.endsWith("/runs") ? []
      : input.endsWith("/analysis") ? { empty: true }
      : {};
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(<App />);
  expect(await screen.findByRole("heading", { name: "Completed Pilot" })).toBeInTheDocument();
  expect(screen.getByText("Not tracked")).toBeInTheDocument();
  expect(eventSources).toHaveLength(0);
});

test("keeps the live experiment stream open while navigating between sidebar pages", async () => {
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
  expect(eventSources).toHaveLength(1);
  fireEvent.click(within(view.container).getByRole("button", { name: "Quality Control" }));
  expect(eventSources).toHaveLength(1);
  expect(eventSources[0].close).not.toHaveBeenCalled();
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
  render(<Heatmap data={[{ model_id: "sample/model", harness_id: "H2", score: 0.6, n: 5 }]} />);
  expect(screen.getByText("How to read this map")).toBeInTheDocument();
  expect(screen.getAllByText("0.600")).toHaveLength(2);
  expect(screen.getByText((_, element) => element?.tagName === "P" && element.textContent?.includes("means 60% passed") === true)).toBeInTheDocument();
  expect(screen.getByText("0.500–0.749")).toBeInTheDocument();
  expect(screen.getByText("Mixed", { selector: ".legend-item small" })).toBeInTheDocument();
  expect(screen.getByLabelText("sample/model, H2 Plan + Tools: 60.0% passed across 5 completed observations")).toBeInTheDocument();
  expect(screen.getByText("60.0% · n=5")).toBeInTheDocument();
  expect(screen.getAllByText("No data")).toHaveLength(3);
});
