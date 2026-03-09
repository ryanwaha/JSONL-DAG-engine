from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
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
    prompt_dump_path: Path | None = field(default_factory=lambda: Path("prompt.md"))
    strategies: dict[str, ContextStrategy] = field(
        default_factory=lambda: {"main_path": MainPathStrategy()}
    )

    def register_strategy(self, name: str, strategy: ContextStrategy) -> None:
        self.strategies[name] = strategy

    def _render_conversation(self, nodes: list[Node]) -> str:
        if not nodes:
            return "<conversation>\n(empty)\n</conversation>"

        lines: list[str] = ["<conversation>"]
        for node in nodes:
            parent_attr = "root" if not node.parents else ",".join(p[:8] for p in node.parents)
            lines.append(f'<turn id="{node.id[:8]}" parents="{parent_attr}">')
            lines.append(f"Q: {node.q}")
            if node.a:
                lines.append(f"A: {node.a}")
            if self.include_summary and node.sum:
                lines.append(f"Summary: {node.sum}")
            lines.append("</turn>")
        lines.append("</conversation>")
        return "\n".join(lines)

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
            return "<narrative>\n(empty)\n</narrative>"

        lines: list[str] = ["<narrative>"]
        for node in nodes:
            lines.append(f"[{node.id[:8]}] {node.sum}")
        lines.append("</narrative>")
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

        sections = [self.system_instructions]
        sections.append(self._render_conversation(nodes))

        if self.include_time_flow and graph is not None:
            sections.append(self._render_time_flow(graph))

        sections.append(f"<user_query>\n{clean_query}\n</user_query>")

        prompt = "\n\n".join(sections)

        if self.prompt_dump_path is not None:
            self.prompt_dump_path.write_text(prompt, encoding="utf-8")

        return prompt
