"""Compiled graph, rebuilt when the tool set changes.

The LLM's tool list is fixed when the graph is built (bind_tools + ToolNode),
so an upload or delete bumps registry.version and the next request rebuilds.
Requests already running keep the graph they started with.
"""
from fastapi import FastAPI

from app.graph.builder import build_graph
from app.tools import registry


def get_graph(app: FastAPI):
    if getattr(app.state, "graph_version", None) != registry.version:
        app.state.graph = build_graph()
        app.state.graph_version = registry.version
    return app.state.graph
