"""Keep raw commit-mode interpretation and docs classification in the QA policy."""

import ast
from pathlib import Path

import run_record as rr


def test_qa_policy_owns_commit_mode_values_and_docs_classification() -> None:
    """Keep the mode mapping and documentation classifier call inside the QA policy and its one helper."""
    source = ast.parse(Path(rr.__file__).read_text(encoding="utf-8"))
    owners = {"_qa_policy", "_qa_selection"}
    owner_defs = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in owners]
    assert {node.name for node in owner_defs} == owners
    policy = next(node for node in owner_defs if node.name == "_qa_policy")
    policy_nodes = {inner for node in owner_defs for inner in ast.walk(node)}
    selection_calls = [
        node
        for node in ast.walk(source)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_qa_selection"
    ]
    assert len(selection_calls) == 1
    assert selection_calls[0] in set(ast.walk(policy))
    modes = {"each", "grouped", "all"}
    mode_literals = [node for node in ast.walk(source) if isinstance(node, ast.Constant) and node.value in modes]
    assert sorted(node.value for node in mode_literals) == sorted(modes)
    assert set(mode_literals) <= policy_nodes

    classifier_uses = [node for node in ast.walk(source) if isinstance(node, ast.Name) and node.id == "_is_suite_doc"]
    assert len(classifier_uses) == 1
    classifier_call = next(
        (node for node in policy_nodes if isinstance(node, ast.Call) and node.func is classifier_uses[0]), None
    )
    assert classifier_call is not None
