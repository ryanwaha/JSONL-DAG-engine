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

    def _find_side_branches(
        self, graph: Graph, main_path_ids: set[str]
    ) -> dict[str, list[Node]]:
        """Map branch-point-id -> list of side branch nodes (compression or L1 fallback).

        C2: returns list[Node] per branch point to handle multiple sibling branches.
        """
        result: dict[str, list[Node]] = {}

        for nid in main_path_ids:
            sibling_ids = [c for c in graph.children.get(nid, []) if c not in main_path_ids]
            for sib_id in sibling_ids:
                subtree = graph.subtree(sib_id)
                # Prefer compression node if one exists in the subtree
                comp = next((n for n in subtree if n.compressed), None)
                if comp:
                    result.setdefault(nid, []).append(comp)
                else:
                    # Progressive Enhancement: fallback to L1 sum nodes
                    branch_nodes = [
                        n for n in subtree
                        if n.sum and not n.q.startswith("[deleted")
                    ]
                    if branch_nodes:
                        result.setdefault(nid, []).extend(branch_nodes)

        return result

    def _render_conversation(self, nodes: list[Node], graph: Graph | None = None) -> str:
        if not nodes:
            return "<conversation>\n(empty)\n</conversation>"

        main_path_ids = {n.id for n in nodes}
        side_branches = self._find_side_branches(graph, main_path_ids) if graph else {}

        lines: list[str] = ["<conversation>"]
        for node in nodes:
            parent_attr = "root" if not node.parents else ",".join(p[:8] for p in node.parents)
            lines.append(f'<turn id="{node.id[:8]}" parents="{parent_attr}">')
            lines.append(f"Q: {node.q}")
            if node.a:
                lines.append(f"A: {node.a}")
            if self.include_summary and node.sum:
                lines.append(f"Summary: {node.sum}")
            # Render side branches that split off from this node
            for sb in side_branches.get(node.id, []):
                if sb.compressed:
                    kw = ",".join(sb.keyword) if sb.keyword else ""
                    lines.append(f'<side_branch sum="{sb.sum}" keyword="{kw}" />')
                else:
                    lines.append(f'<side_branch sum="{sb.sum}" />')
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
            if node.compressed:  # C3: compression nodes rendered via <side_branch>, not narrative
                continue
            filtered.append(node)

        if len(filtered) <= self.time_flow_max_items:
            return filtered
        return filtered[-self.time_flow_max_items :]

    def _render_time_flow(self, graph: Graph) -> str:
        static_lines: list[str] = []
        dynamic_lines: list[str] = []

        # Part A: Static — historical session narratives (C5: use .get to avoid KeyError)
        for session in graph.session_records:
            narrative = session.get("narrative")
            if narrative:
                date = session.get("ended_at", "")[:10]
                static_lines.append(f"[{date}] {narrative}")

        # Part B: Dynamic — current session L1 sums (last 5)
        current_nodes = [
            n for n in self._collect_time_flow_nodes(graph)
            if n.created_at and n.created_at >= graph.started_at
        ]
        if current_nodes:
            current_sums = [n.sum for n in current_nodes[-5:] if n.sum]
            if current_sums:
                dynamic_lines.append(f"[Current] {' | '.join(current_sums)}")

        # Fallback: no session narratives at all — use full L1 sum list (original behavior)
        if not static_lines and not dynamic_lines:
            all_nodes = self._collect_time_flow_nodes(graph)
            if not all_nodes:
                return "<narrative>\n(empty)\n</narrative>"
            lines = ["<narrative>"]
            for node in all_nodes:
                lines.append(f"[{node.id[:8]}] {node.sum}")
            lines.append("</narrative>")
            return "\n".join(lines)

        lines = ["<narrative>"] + static_lines + dynamic_lines + ["</narrative>"]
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
        sections.append(self._render_conversation(nodes, graph=graph))

        if self.include_time_flow and graph is not None:
            sections.append(self._render_time_flow(graph))

        sections.append(f"<user_query>\n{clean_query}\n</user_query>")

        prompt = "\n\n".join(sections)

        if self.prompt_dump_path is not None:
            self.prompt_dump_path.write_text(prompt, encoding="utf-8")

        return prompt
