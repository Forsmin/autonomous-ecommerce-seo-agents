"""LangGraph workflow compilation and the cyclic self-correction loop.

Graph topology (Phase 4 — autonomous):

    START -> keyword_strategist -> trend_watcher -> researcher -> writer
          -> internal_linker -> tech_seo -> critic
                                               |
          passed -> deployer -> END            |
          not passed & revisions left -> writer (self-correction loop)
          revisions exhausted -> human_review -> END
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from agents.critic import run_critic
from agents.deployer import run_deployer
from agents.human_review import run_human_review
from agents.internal_linker import run_internal_linker
from agents.keyword_strategist import run_keyword_strategist
from agents.researcher import run_researcher
from agents.tech_seo import run_tech_seo
from agents.trend_watcher import run_trend_watcher
from agents.writer import run_writer
from config.logging import log_agent
from config.settings import Settings
from state.graph_state import (
    CompetitorPage,
    GraphState,
    PageContext,
    make_initial_state,
)

Route = Literal["deployer", "writer", "human_review"]


def route_after_critic(state: GraphState, settings: Settings) -> Route:
    """Conditional edge after `critic`.

    - Passed (`passed == True` and score >= threshold) -> `deployer`
    - Failed and `revision_count < MAX_REVISIONS` -> `writer` (revision loop)
    - Failed and `revision_count >= MAX_REVISIONS` -> `human_review`
    """
    report = state.get("audit_report")
    if report is not None and report.passed and report.score >= settings.pass_score:
        return "deployer"
    if int(state.get("revision_count", 0)) < settings.max_revisions:
        return "writer"
    return "human_review"


def build_workflow(settings: Settings) -> CompiledStateGraph:
    """Compile the StateGraph with the settings-bound agent nodes."""
    graph = StateGraph(GraphState)

    graph.add_node("keyword_strategist", lambda state: run_keyword_strategist(state, settings))
    graph.add_node("trend_watcher", lambda state: run_trend_watcher(state, settings))
    graph.add_node("researcher", lambda state: run_researcher(state, settings))
    graph.add_node("writer", lambda state: run_writer(state, settings))
    graph.add_node("internal_linker", lambda state: run_internal_linker(state, settings))
    graph.add_node("tech_seo", lambda state: run_tech_seo(state, settings))
    graph.add_node("critic", lambda state: run_critic(state, settings))
    graph.add_node("deployer", lambda state: run_deployer(state, settings))
    graph.add_node("human_review", lambda state: run_human_review(state, settings))

    graph.add_edge(START, "keyword_strategist")
    graph.add_edge("keyword_strategist", "trend_watcher")
    graph.add_edge("trend_watcher", "researcher")
    graph.add_edge("researcher", "writer")
    graph.add_edge("writer", "internal_linker")
    graph.add_edge("internal_linker", "tech_seo")
    graph.add_edge("tech_seo", "critic")
    graph.add_conditional_edges(
        "critic",
        lambda state: route_after_critic(state, settings),
        {
            "deployer": "deployer",
            "writer": "writer",
            "human_review": "human_review",
        },
    )
    graph.add_edge("deployer", END)
    graph.add_edge("human_review", END)

    return graph.compile()


def run_pipeline(
    target_url: str,
    keyword: Optional[str],
    settings: Settings,
    *,
    page_data: Optional[PageContext] = None,
    competitor_data: Optional[list[CompetitorPage]] = None,
) -> GraphState:
    """Run one full autonomous pipeline loop.

    `keyword` is optional: when empty, the keyword strategist discovers the best
    primary keyword and titles from page data + SERP + GSC + trends.
    """
    graph = build_workflow(settings)
    initial_state = make_initial_state(
        target_url=target_url,
        keyword=keyword or "",
        page_data=page_data,
        competitor_data=competitor_data,
    )
    # Worst case: 3 lead-in nodes + 1 research + (max_revisions + 1) * 4 loop nodes + 1 terminal.
    recursion_limit = 25 + (settings.max_revisions + 1) * 6
    log_agent(
        "system",
        "گراف LangGraph اجرا شد | گره‌ها: keyword_strategist → trend_watcher → researcher → writer → "
        "internal_linker → tech_seo → critic → (deployer | writer | human_review) | "
        f"سقف بازنگری: {settings.max_revisions}",
    )
    final_state: dict[str, Any] = graph.invoke(
        initial_state,
        config={"recursion_limit": recursion_limit},
    )
    return final_state  # type: ignore[return-value]
