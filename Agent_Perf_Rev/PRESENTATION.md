# Building an Evidence-Driven Performance Analysis Agent

**Goal:** Learn systems performance engineering and LLM-agent construction by building an agent that *measures before it concludes* — run the app, generate load, observe profiles, correlate with code, suggest fixes.

**Stack:** Go (target app) · vegeta (open-loop load) · pprof (profiles) · Python + qwen3:8b via Ollama (agent, ~120 lines, no framework, free/local)

---

## Act 1 — The method, learned by hand

Target: a deliberately naive HTTP KV store — one global mutex, synchronous audit-log
disk write *inside* the critical section, per-request logging.

| Experiment | Result | Lesson |
|---|---|---|
| Baseline, 200 rps | p50 271µs, p99 1.09ms, 100% success | A bottleneck is only a bottleneck relative to arrival rate — code smell ≠ measured problem |
| Sweep 500 → 8k rps | p50 *fell* (287µs → 46µs) | Idle systems are cold systems; low-load latency partly measures idleness |
| Sweep 16k → 64k rps | p99: 280µs → 6ms @16k → 8.6ms @32k; p50 jumps 20× @64k | The knee: tails degrade first, medians follow. **Zero errors throughout** — saturation shows in latency long before failures |
| CPU profile @32k | 43% `syscall.syscall`; app logic invisible | CPU profiles show where you're *busy* |
| Mutex profile @32k | ~20 cumulative minutes of goroutine wait on one lock in `getItem` | Mutex profiles show where you *wait* — contention hides from CPU profiles |

**Fix 1** (evidence: mutex profile → `getItem`; CPU profile → syscall under lock):
move the audit write outside the critical section → p99 @32k: **8.6ms → 5.2ms**.
New mutex profile immediately named the *next* culprit: `log.Printf`'s internal global mutex.

**Fix 2:** remove per-request logging → p99 @32k: **→ 0.31ms**. Mutex delay: 36.7s → 0.4s (runtime noise only).

**Net: 27× p99 improvement at 32k rps, every step driven by a profile naming a line.**

Method distilled: sweep to the knee → profile under load (waiting vs busy) → correlate
to source lines → smallest fix → re-measure with one variable changed → predict before
looking.

---

## Act 2 — The method, taught to an agent

Architecture: a `while` loop. The model plans (emits structured tool calls); Python
executes; results rejoin the conversation; repeat until a final report.

Tools (each one is a Phase-A command, wrapped):

1. **run_load(rate, duration)** — vegeta, returns JSON percentiles. Inputs clamped: never trust the planner.
2. **profile_under_load(kind, rate)** — starts load, waits for steady state, samples a pprof *delta*. Timing lives inside the tool: models have no clock; planner plans, hands execute.
3. **read_source(file)** — whitelisted paths, line-numbered output (models can only cite line 44 if they saw "44|").
4. Methodology system prompt: sweep first, profile at the knee, cite tool evidence for every claim, ns→ms, report template.

Key design facts learned:
- Tools = capabilities; the prompt = intent. A tool the task doesn't need stays unused.
- Tool *descriptions* are prompt engineering — the only manual the model reads (every turn).
- Return machine-readable, truncated output: context economy is part of tool design.
- The model is stateless; the messages list *is* the agent's memory.

---

## Act 3 — The demo, and the hard-won lesson

Given "investigate performance" with no hints about locks, the agent autonomously:
ran load at two rates → escalated → captured a mutex profile → read the source →
**diagnosed the disk write under the global lock and proposed the same fix the human made.**

But with a weak (8B) model, it also:
- fabricated line numbers for source it never read,
- reported a p50 *larger* than its p99 (impossible),
- invented "~90% improvement" figures with no measurement.

Countermeasure — **harness verification gates**: code that tracks which tools actually
ran and rejects any report that cites source without `read_source`, misses required
sections, or fails sanity checks (with a retry budget). Rejection count doubles as a
model-capability metric.

> **Prompts are requests; code is law.** A trustworthy agent is a stochastic model
> wrapped in deterministic verification.

---

## Does it generalize?

- The **tools** are Go-specific; the **methodology** is language-agnostic.
- Stronger model ⇒ more generic tools: production agents use one sandboxed
  `run_command` + runbooks/skills in prose, and the model composes the vegeta/pprof
  incantations itself. Bespoke tools compensate for weak planners.
- Next steps: apply-fix-and-re-measure loop (with diff review — the agent's "minimal
  fix" silently changed audit semantics), PUT-path workloads, second codebase,
  stronger model to feel the ceiling lift.
