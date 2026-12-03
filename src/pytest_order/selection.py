from collections import defaultdict
from collections.abc import Generator
from warnings import warn

import pytest
from _pytest.config import Config
from _pytest.mark import KeywordMatcher, MarkMatcher
from _pytest.mark import expression as expression_module
from _pytest.mark.expression import Expression
from _pytest.nodes import Item, Node

PARSE_ERRORS = (SyntaxError, getattr(expression_module, "ParseError", SyntaxError))


class DependencySelectionPlugin:
    """Expand keyword selection without bypassing pytest's deselection hooks."""

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(
        self, config: Config, items: list[Item]
    ) -> Generator[None]:
        keyword = config.option.keyword
        dependencies: set[Item] = set()
        token = f"pytest_order_dependency_{id(self)}"
        if keyword.lstrip():
            normalized_keyword, legacy_negative = normalize_keyword(keyword)
            expression = parse_expression(normalized_keyword, "-k")
            selected = {
                item
                for item in items
                if expression.evaluate(KeywordMatcher.from_item(item))
            }
            if config.option.markexpr:
                mark_expression = parse_expression(config.option.markexpr, "-m")
                selected = {
                    item
                    for item in selected
                    if mark_expression.evaluate(marker_matcher(item))
                }
            dependencies = dependency_closure(config, items, selected) - selected
            if dependencies:
                if legacy_negative:
                    # The rewritten expression no longer reaches pytest 6's legacy-syntax check.
                    warn(
                        "The `-k '-expr'` syntax to -k is deprecated.\n"
                        "Use `-k 'not expr'` instead.",
                        pytest.PytestDeprecationWarning,
                        stacklevel=2,
                    )
                # Avoid colliding with a real keyword, even one supplied by another plugin.
                while any(KeywordMatcher.from_item(item)(token) for item in items):
                    token += "_"
                for item in dependencies:
                    item.extra_keyword_matches.add(token)
                config.option.keyword = f"({normalized_keyword}) or {token}"
        try:
            yield
        finally:
            config.option.keyword = keyword
            for item in dependencies:
                item.extra_keyword_matches.discard(token)


def normalize_keyword(keyword: str) -> tuple[str, bool]:
    """Preserve pytest 6's negative syntax; suffix selection cannot be safely expanded."""
    keyword = keyword.lstrip()
    legacy = pytest.__version__.split(".", 1)[0] == "6"
    if legacy and keyword.endswith(":"):
        raise pytest.UsageError(
            "--order-include-dependencies does not support pytest 6's deprecated "
            "'-k expr:' suffix selection; use a standard -k expression"
        )
    negative = legacy and keyword.startswith("-")
    return (f"not {keyword[1:]}" if negative else keyword), negative


def parse_expression(expression: str, option: str) -> Expression:
    """Use the expression parser shared by the supported pytest versions."""
    try:
        return Expression.compile(expression)
    except PARSE_ERRORS as error:
        raise pytest.UsageError(
            f"Wrong expression passed to '{option}': {expression}: {error}"
        ) from None


def marker_matcher(item: Item):
    """Support marker arguments where pytest supports them."""
    from_markers = getattr(MarkMatcher, "from_markers", None)
    if from_markers is not None:
        return from_markers(item.iter_markers())
    from_item = getattr(MarkMatcher, "from_item", None)
    assert from_item is not None
    return from_item(item)


def dependency_closure(
    config: Config, items: list[Item], selected: set[Item]
) -> set[Item]:
    """Find statically declared prerequisites using pytest-dependency's names and scopes."""
    scopes: dict[str, type[Node]] = {
        "session": pytest.Session,
        "package": pytest.Package,
        "module": pytest.Module,
        "class": pytest.Class,
    }
    aliases: dict[tuple[Node | None, str], list[Item]] = defaultdict(list)
    try:
        automark = config.getini("automark_dependency")
    except ValueError:
        automark = False
    for item in items:
        mark = item.get_closest_marker("dependency")
        if mark is None and not automark:
            continue
        explicit_name = mark.kwargs.get("name") if mark else None
        for scope, cls in scopes.items():
            node = item.getparent(cls)
            if node is None:
                continue
            name = explicit_name or item.nodeid
            if not explicit_name:
                if scope == "module":
                    name = item.nodeid.split("::", 1)[1]
                elif scope == "class":
                    name = item.nodeid.split("::", 2)[2]
            aliases[node, name].append(item)

    included = set(selected)
    pending = list(selected)
    while pending:
        item = pending.pop()
        mark = item.get_closest_marker("dependency")
        if mark is None:
            continue
        scope_class = scopes[mark.kwargs.get("scope", "module")]
        node = item.getparent(scope_class)
        for name in mark.kwargs.get("depends", []):
            for dependency in aliases.get((node, name), []):
                if dependency not in included:
                    included.add(dependency)
                    pending.append(dependency)
    return included
