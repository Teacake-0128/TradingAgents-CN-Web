# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Cooperative pause at durable graph boundaries, including private tool loops."""
from contextlib import contextmanager
from contextvars import ContextVar
from inspect import signature

from langchain_core.runnables import RunnableConfig
from tradingagents.agents.utils.agent_states import AgentState

_stop_event = ContextVar('tradingagents_stop_event', default=None)


class RunPaused(RuntimeError):
    pass


def check_pause():
    event = _stop_event.get()
    if event is not None and event.is_set():
        raise RunPaused('已暂停，已完成的步骤已保存，可以继续。')


@contextmanager
def control_scope(event=None):
    token = _stop_event.set(event)
    try:
        yield
    finally:
        _stop_event.reset(token)


def guard_node(node):
    accepts_config = not hasattr(node, "invoke") and "config" in signature(node).parameters
    def run(state: AgentState, config: RunnableConfig):
        check_pause()
        if hasattr(node, 'invoke'):
            return node.invoke(state, config=config)
        return node(state, config=config) if accepts_config else node(state)
    return run
