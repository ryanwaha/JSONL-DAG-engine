from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from dag_engine import Graph, Node


class ContextStrategy(Protocol):
    def collect(self, graph: Graph, active_node: str | None) -> list[Node]:
        ...


class MainPathStrategy:
    def collect(self, graph: Graph, active_node: str | None) -> list[Node]:
        if active_node is None:
            return []
        return graph.path_to_root(active_node)


@dataclass
class PromptBuilder:
    system_instructions: str = (
        "Use the conversation history to answer the user's query. "
        "Be concise and keep tone consistent."
    )
    include_summary: bool = False
    include_time_flow: bool = True
    time_flow_max_items: int = 24
    strategies: dict[str, ContextStrategy] = field(
        default_factory=lambda: {"main_path": MainPathStrategy()}
    )

    def register_strategy(self, name: str, strategy: ContextStrategy) -> None:
        self.strategies[name] = strategy

    def _render_history(self, nodes: list[Node]) -> str:
        if not nodes:
            return "(empty)"

        lines: list[str] = []
        for node in nodes:
            parent_text = str([p[:8] for p in node.parents]) if node.parents else "root"
            lines.append(f"[ID:{node.id[:8]}] parents={parent_text}")
            lines.append(f"Q: {node.q}")
            if node.a:
                lines.append(f"A: {node.a}")
            if self.include_summary and node.sum:
                lines.append(f"Summary: {node.sum}")
            lines.append("")
        return "\n".join(lines).strip()

    def _collect_time_flow_nodes(self, graph: Graph) -> list[Node]:
        if self.time_flow_max_items <= 0:
            return []

        ordered = [graph.nodes[node_id] for node_id in sorted(graph.nodes)]
        filtered: list[Node] = []
        for node in ordered:
            if not node.sum:
                continue
            if node.q.startswith("[deleted"):
                continue
            filtered.append(node)

        if len(filtered) <= self.time_flow_max_items:
            return filtered
        return filtered[-self.time_flow_max_items :]

    def _render_time_flow(self, graph: Graph) -> str:
        nodes = self._collect_time_flow_nodes(graph)
        if not nodes:
            return "(empty)"

        lines: list[str] = []
        for node in nodes:
            lines.append(f"[T:{node.id[:8]}] {node.sum}")
        return "\n".join(lines)

    def build(
        self,
        query: str,
        graph: Graph,
        active_node: str | None,
        strategy: str = "main_path",
    ) -> str:
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("query cannot be empty")

        strategy_impl = self.strategies.get(strategy)
        if strategy_impl is None:
            available = ", ".join(sorted(self.strategies.keys()))
            raise ValueError(f"Unknown strategy: {strategy}. Available: {available}")

        context_nodes = strategy_impl.collect(graph, active_node)
        return self.build_from_nodes(query=query, nodes=context_nodes, graph=graph)

    def build_from_nodes(self, query: str, nodes: list[Node], graph: Graph | None = None) -> str:
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("query cannot be empty")

        history_block = self._render_history(nodes)
        time_flow_block = (
            self._render_time_flow(graph) if (self.include_time_flow and graph is not None) else None
        )

        sections = [
            "### System Instructions",
            self.system_instructions,
            "### Conversation History",
            history_block,
        ]
        if time_flow_block is not None:
            sections.extend(
                [
                    "### Meta Context (Time Flow)",
                    (
                        "The following summaries are ordered by append time "
                        "(oldest to newest) to provide global conversation drift."
                    ),
                    time_flow_block,
                ]
            )
        sections.extend(
            [
                "### User Query",
                clean_query,
            ]
        )

        return "\n\n".join(sections)
