"""An approval interrupt with all private inputs passed as runtime context."""

from dataclasses import dataclass
from typing import Callable, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from langsmith import tracing_context


class State(TypedDict, total=False):
    action_id: str | None
    approved: bool


@dataclass
class Execution:
    plan: Callable[[], str | None]
    execute: Callable[[bool], None]


def _plan(_state: State, runtime: Runtime[Execution]) -> State:
    return {"action_id": runtime.context.plan()}


def _approval(state: State) -> State:
    return {"approved": interrupt({"action_id": state["action_id"]}) is True}


def _execute(state: State, runtime: Runtime[Execution]) -> State:
    runtime.context.execute(state["approved"])
    return {"action_id": None}


class AssistantGraph:
    def __init__(self):
        self.saver = InMemorySaver()
        graph = StateGraph(State, context_schema=Execution)
        graph.add_node("plan", _plan)
        graph.add_node("await_approval", _approval)
        graph.add_node("apply_decision", _execute)
        graph.add_edge(START, "plan")
        graph.add_conditional_edges("plan", lambda state: "await_approval" if state["action_id"] else END)
        graph.add_edge("await_approval", "apply_decision")
        graph.add_edge("apply_decision", END)
        self.graph = graph.compile(checkpointer=self.saver)

    def invoke(self, thread: str, state, execution: Execution):
        with tracing_context(enabled=False):
            return self.graph.invoke(state, {"configurable": {"thread_id": thread}}, context=execution)

    def clear(self, thread: str | None):
        if thread:
            self.saver.delete_thread(thread)
