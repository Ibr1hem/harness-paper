import { render, screen } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import App from "../App";

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const body = input.endsWith("/experiments") ? [] : input.endsWith("/models") || input.endsWith("/tasks") ? [] : {};
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  vi.stubGlobal("EventSource", class { close() {} addEventListener() {} });
});

test("shows the truthful empty state when there are no experiments", async () => {
  render(<App />);
  expect(await screen.findByText("No experiment configured yet.")).toBeInTheDocument();
  expect(screen.queryByText(/58.5%/)).not.toBeInTheDocument();
});

