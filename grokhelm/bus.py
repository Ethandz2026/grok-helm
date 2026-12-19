"""Multi-agent orchestration bus: /ask, read-only /fan arena, and capped /chain pipelines."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import threading
from typing import Any, Callable, Dict, List, Optional
import uuid

from grokhelm.backends.base import BackendResult, BaseBackend


@dataclass
class ArenaRecord:
    arena_id: str
    prompt: str
    results: Dict[str, BackendResult]


class AgentBus:
    """Coordinates multi-backend queries while preventing write races and runaway costs."""

    def __init__(
        self,
        backends: Dict[str, BaseBackend],
        chain_max_rounds: int = 2,
        chain_max_budget_usd: float = 1.0,
    ) -> None:
        self.backends = backends
        self.chain_max_rounds = max(1, min(2, int(chain_max_rounds)))
        self.chain_max_budget_usd = float(chain_max_budget_usd)
        self._arenas: Dict[str, ArenaRecord] = {}
        self._lock = threading.Lock()

    def run_ask(
        self,
        agent_name: str,
        prompt: str,
        session_id: Optional[str],
        overrides: Optional[Dict[str, Any]] = None,
        on_process: Optional[Callable[[Any], None]] = None,
    ) -> BackendResult:
        """One-off side query against a target backend without mutating active_backend."""
        backend = self.backends[agent_name]
        return backend.run(
            prompt=prompt,
            session_id=session_id,
            overrides=overrides,
            on_process=on_process,
        )

    def run_fan(
        self,
        targets: List[str],
        prompt: str,
        session_ids: Optional[Dict[str, Optional[str]]] = None,
        overrides_by_agent: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> ArenaRecord:
        """Run targets in parallel with read_only=True forced to prevent file write conflicts."""
        if not targets:
            raise ValueError("No available target backends for /fan")

        results: Dict[str, BackendResult] = {}
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            future_map = {}
            for name in targets:
                be = self.backends[name]
                sid = (session_ids or {}).get(name)
                ov = (overrides_by_agent or {}).get(name)
                fut = pool.submit(
                    be.run,
                    prompt=prompt,
                    session_id=sid,
                    overrides=ov,
                    read_only=True,  # Hard safety invariant: /fan never writes files concurrently
                )
                future_map[fut] = name

            for fut in as_completed(future_map):
                name = future_map[fut]
                try:
                    results[name] = fut.result()
                except Exception as exc:
                    results[name] = BackendResult(
                        text=f"❌ {name} failed: {exc}",
                        is_error=True,
                        error_message=str(exc),
                        exit_code=1,
                        backend_name=name,
                    )

        ordered = {name: results[name] for name in targets if name in results}
        arena_id = uuid.uuid4().hex[:8]
        rec = ArenaRecord(arena_id=arena_id, prompt=prompt, results=ordered)
        with self._lock:
            self._arenas[arena_id] = rec
            if len(self._arenas) > 32:
                oldest = next(iter(self._arenas))
                self._arenas.pop(oldest, None)
        return rec

    def get_arena(self, arena_id: str) -> Optional[ArenaRecord]:
        with self._lock:
            return self._arenas.get(arena_id)

    def run_chain(
        self,
        route: List[str],
        task: str,
        session_ids: Optional[Dict[str, Optional[str]]] = None,
        overrides_by_agent: Optional[Dict[str, Dict[str, Any]]] = None,
        max_rounds: Optional[int] = None,
        max_budget_usd: Optional[float] = None,
    ) -> tuple[List[tuple[str, BackendResult]], float, bool]:
        """Run sequential agent pipeline capped at <=2 rounds and budget fuse."""
        cap_rounds = min(
            self.chain_max_rounds,
            max(1, int(max_rounds if max_rounds is not None else self.chain_max_rounds)),
        )
        budget_cap = float(
            max_budget_usd if max_budget_usd is not None else self.chain_max_budget_usd
        )
        steps = route[:cap_rounds]
        history: List[tuple[str, BackendResult]] = []
        total_cost = 0.0
        halted_by_budget = False

        prev_output = ""
        for idx, agent_name in enumerate(steps):
            be = self.backends[agent_name]
            sid = (session_ids or {}).get(agent_name)
            ov = (overrides_by_agent or {}).get(agent_name)

            if idx == 0:
                stage_prompt = task
                stage_read_only = False
            else:
                prev_agent = steps[idx - 1]
                stage_prompt = (
                    f"[Cross-Review Stage {idx + 1}/{len(steps)}]\n"
                    f"Original task: {task}\n\n"
                    f"Previous output from {prev_agent}:\n{prev_output}\n\n"
                    "Critique weaknesses, bugs, or edge cases, and produce a refined final answer."
                )
                stage_read_only = True

            res = be.run(
                prompt=stage_prompt,
                session_id=sid,
                overrides=ov,
                read_only=stage_read_only,
            )
            history.append((agent_name, res))
            if res.cost_usd:
                total_cost += float(res.cost_usd)
            if res.is_error:
                break
            prev_output = res.text
            if budget_cap > 0 and total_cost >= budget_cap and idx + 1 < len(steps):
                halted_by_budget = True
                break

        return history, total_cost, halted_by_budget
