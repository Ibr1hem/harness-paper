# Bounded harnesses

- H0 Direct performs one generation and rejects any tool call.
- H1 Tool-Enabled offers only the task's allow-listed read-only tools and terminates at `max_iterations` or `max_tool_calls`.
- H2 Plan + Tools records a concise JSON operational plan with four required fields, then uses the H1 bounded loop for execution and synthesis.
- H3 Verify + Tools produces a bounded draft, records exactly one structured verification, and performs at most one revision. The current revision stage deliberately rejects a second unbounded tool loop.

Every harness is enclosed by a wall timeout and total/output token limits. Limit violations are experimental observations, not silently retried infrastructure faults. Stored plans and verification objects are operational artifacts, never hidden chain-of-thought.

Harness composition is isolated in `backend/harnesses.py`; future ablations must receive distinct IDs and versions instead of mutating H0–H3.

