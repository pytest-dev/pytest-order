import pytest

OPTIONS = ("--order-dependencies", "--order-include-dependencies")


def assert_outcomes(result, deselected=0, **outcomes):
    # pytest 6 does not accept deselected in RunResult.assert_outcomes().
    result.assert_outcomes(**outcomes)
    assert result.parseoutcomes().get("deselected", 0) == deselected


@pytest.fixture
def dependency_flow(test_path):
    test_path.makepyfile(
        test_flow="""
        import pytest

        @pytest.mark.dependency(depends=["test_setup"])
        def test_consumer():
            pass

        @pytest.mark.dependency()
        def test_setup():
            pass

        def test_unrelated():
            pass
        """
    )
    return test_path


def test_selection_is_opt_in(dependency_flow):
    result = dependency_flow.runpytest("--order-dependencies", "-k", "consumer")
    assert_outcomes(result, skipped=1, deselected=2)


@pytest.mark.parametrize(
    "keyword", ["consumer", "consumer and not setup", "\nconsumer"]
)
def test_include_dependencies(dependency_flow, keyword):
    result = dependency_flow.runpytest(*OPTIONS, "-k", keyword, "-v")
    assert_outcomes(result, passed=2, deselected=1)
    result.stdout.fnmatch_lines(["*::test_setup PASSED*", "*::test_consumer PASSED*"])


def test_requires_dependency_ordering(test_path):
    result = test_path.runpytest("--order-include-dependencies")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*--order-include-dependencies requires --order-dependencies*"]
    )


@pytest.mark.parametrize("keyword", [None, "does_not_exist"])
def test_no_keyword_or_no_matches(dependency_flow, keyword):
    args = ("-k", keyword) if keyword else ()
    result = dependency_flow.runpytest(*OPTIONS, *args)
    if keyword:
        assert result.ret == pytest.ExitCode.NO_TESTS_COLLECTED
        assert_outcomes(result, deselected=3)
    else:
        assert_outcomes(result, passed=3)


def test_transitive_shared_dependencies(test_path):
    test_path.makepyfile(
        """
        import pytest

        @pytest.mark.dependency(depends=["left", "right"])
        def test_consumer():
            pass

        @pytest.mark.dependency(name="left", depends=["root"])
        def test_left():
            pass

        @pytest.mark.dependency(name="right", depends=["root"])
        def test_right():
            pass

        @pytest.mark.dependency(name="root")
        def test_root():
            pass

        def test_unrelated():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer", "-v")
    assert_outcomes(result, passed=4, deselected=1)
    result.stdout.fnmatch_lines(
        ["*::test_root PASSED*", "*::test_left PASSED*", "*::test_consumer PASSED*"]
    )


def test_module_names_do_not_cross_modules(test_path):
    test_path.makepyfile(
        test_one="""
        import pytest

        @pytest.mark.dependency(depends=["setup"])
        def test_consumer():
            pass

        @pytest.mark.dependency(name="setup")
        def test_setup():
            pass
        """,
        test_two="""
        import pytest

        @pytest.mark.dependency(name="setup")
        def test_setup():
            assert False
        """,
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer", "-v")
    assert_outcomes(result, passed=2, deselected=1)
    result.stdout.fnmatch_lines(["test_one.py::test_setup PASSED*"])


@pytest.mark.parametrize("named", [False, True])
def test_class_scoped_dependencies(test_path, named):
    name = "ready" if named else "test_setup"
    mark = 'name="ready"' if named else ""
    test_path.makepyfile(
        f"""
        import pytest

        class TestOne:
            @pytest.mark.dependency(depends=["{name}"], scope="class")
            def test_consumer(self):
                pass

            @pytest.mark.dependency({mark})
            def test_setup(self):
                pass

        class TestTwo:
            @pytest.mark.dependency({mark})
            def test_setup(self):
                assert False
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer")
    assert_outcomes(result, passed=2, deselected=1)


@pytest.mark.parametrize("scope", ["session", "package"])
@pytest.mark.parametrize("named", [False, True])
def test_cross_module_dependencies(test_path, scope, named):
    package = test_path.mkdir("package")
    package.join("__init__.py").write("")
    name = "ready" if named else "package/test_setup.py::test_setup"
    mark = 'name="ready"' if named else ""
    package.join("test_flow.py").write(
        f"""
import pytest

@pytest.mark.dependency(depends=["{name}"], scope="{scope}")
def test_consumer():
    pass
"""
    )
    package.join("test_setup.py").write(
        f"""
import pytest

@pytest.mark.dependency({mark})
def test_setup():
    pass
"""
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer", "-v")
    assert_outcomes(result, passed=2)
    result.stdout.fnmatch_lines(
        ["*test_setup.py::test_setup PASSED*", "*test_flow.py::test_consumer PASSED*"]
    )


@pytest.mark.parametrize("named", [False, True])
def test_parameter_dependencies(test_path, named):
    name = "ready" if named else "test_setup[one::part]"
    mark = 'name="ready"' if named else ""
    test_path.makepyfile(
        f"""
        import pytest

        @pytest.mark.dependency(depends=["{name}"])
        def test_consumer():
            pass

        @pytest.mark.parametrize("value", [
            pytest.param(1, id="one::part", marks=pytest.mark.dependency({mark})),
            pytest.param(2, id="other", marks=pytest.mark.dependency(name="other")),
        ])
        def test_setup(value):
            assert value == 1
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer")
    assert_outcomes(result, passed=2, deselected=1)


def test_automatic_dependency_marks(test_path):
    test_path.makefile(".ini", pytest="[pytest]\nautomark_dependency = true")
    test_path.makepyfile(
        """
        import pytest

        @pytest.mark.dependency(depends=["test_setup"])
        def test_consumer():
            pass

        def test_setup():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer")
    assert_outcomes(result, passed=2)


def test_unknown_dependencies_still_skip(test_path):
    test_path.makepyfile(
        """
        import pytest

        @pytest.mark.dependency(depends=["missing"])
        def test_consumer():
            pass

        def test_unrelated():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer")
    assert_outcomes(result, skipped=1, deselected=1)


def test_cycles_do_not_loop(test_path):
    test_path.makepyfile(
        """
        import pytest

        @pytest.mark.dependency(depends=["test_second"])
        def test_consumer():
            pass

        @pytest.mark.dependency(depends=["test_consumer"])
        def test_second():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer")
    assert_outcomes(result, skipped=2)


@pytest.mark.parametrize(
    "extra_args",
    [("-m", "selected"), ("--deselect", "test_flow.py::test_setup")],
)
def test_other_deselection_is_respected(test_path, extra_args):
    test_path.makefile(".ini", pytest="[pytest]\nmarkers = selected: chosen test")
    test_path.makepyfile(
        test_flow="""
        import pytest

        @pytest.mark.selected
        @pytest.mark.dependency(depends=["test_setup"])
        def test_consumer():
            pass

        @pytest.mark.dependency()
        def test_setup():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer", *extra_args)
    assert_outcomes(result, skipped=1, deselected=1)


def test_explicit_collection_does_not_collect_extra_tests(dependency_flow):
    result = dependency_flow.runpytest(
        *OPTIONS, "test_flow.py::test_consumer", "-k", "consumer"
    )
    assert_outcomes(result, skipped=1)


def test_keyword_state_and_deselection_hooks(dependency_flow):
    dependency_flow.makeconftest(
        """
        def pytest_deselected(items):
            assert [item.name for item in items] == ["test_unrelated"]

        def pytest_collection_finish(session):
            assert session.config.option.keyword == "consumer"
            for item in session.items:
                assert not any(name.startswith("pytest_order_dependency_")
                               for name in item.extra_keyword_matches)
        """
    )
    result = dependency_flow.runpytest(*OPTIONS, "-k", "consumer")
    assert_outcomes(result, passed=2, deselected=1)


def test_optional_dependency_plugin(dependency_flow):
    dependency_flow.makefile(
        ".ini", pytest="[pytest]\nmarkers = dependency: dependency information"
    )
    result = dependency_flow.runpytest(
        *OPTIONS, "-p", "no:dependency", "-k", "consumer"
    )
    assert_outcomes(result, passed=2, deselected=1)


def test_real_keyword_cannot_collide_with_selection_token(dependency_flow):
    dependency_flow.makeconftest(
        """
        def pytest_itemcollected(item):
            if item.name == "test_unrelated":
                plugin = item.config.pluginmanager.getplugin("order_dependency_selection")
                item.extra_keyword_matches.add(f"pytest_order_dependency_{id(plugin)}")
        """
    )
    result = dependency_flow.runpytest(*OPTIONS, "-k", "consumer")
    assert_outcomes(result, passed=2, deselected=1)


def test_deselected_consumer_does_not_select_dependencies(test_path):
    test_path.makefile(".ini", pytest="[pytest]\nmarkers = chosen: selected test")
    test_path.makepyfile(
        test_flow="""
        import pytest

        @pytest.mark.dependency(depends=["test_setup"])
        def test_consumer():
            pass

        @pytest.mark.chosen
        @pytest.mark.dependency()
        def test_setup():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "consumer", "-m", "chosen")
    assert result.ret == pytest.ExitCode.NO_TESTS_COLLECTED
    assert_outcomes(result, deselected=2)


@pytest.mark.parametrize("option", ["-k", "-m"])
def test_invalid_selection_expression(dependency_flow, option):
    args = ("-k", "consumer") if option == "-m" else ()
    result = dependency_flow.runpytest(*OPTIONS, *args, option, "(")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*Wrong expression passed to '{option}'*"])


@pytest.mark.skipif(
    pytest.__version__.split(".", 1)[0] != "6",
    reason="Legacy syntax exists only in pytest 6",
)
def test_legacy_negative_keyword(test_path):
    test_path.makepyfile(
        test_flow="""
        import pytest

        @pytest.mark.dependency(depends=["test_excluded_setup"])
        def test_consumer():
            pass

        @pytest.mark.dependency()
        def test_excluded_setup():
            pass

        def test_excluded_unrelated():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k=-excluded")
    assert_outcomes(result, passed=2, deselected=1)
    result.stdout.fnmatch_lines(["*Use `-k 'not expr'` instead.*"])


@pytest.mark.skipif(
    pytest.__version__.split(".", 1)[0] != "6",
    reason="Legacy syntax exists only in pytest 6",
)
def test_legacy_suffix_requires_standard_expression(dependency_flow):
    result = dependency_flow.runpytest(*OPTIONS, "-k", "consumer:")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*deprecated*'-k expr:'*use a standard -k expression*"]
    )

    # Without the opt-in flag, pytest's original suffix-selection behavior is preserved.
    result = dependency_flow.runpytest("--order-dependencies", "-k", "consumer:")
    assert_outcomes(result, passed=3)


@pytest.mark.skipif(
    pytest.__version__.split(".", 1)[0] == "6",
    reason="A trailing colon is legacy syntax in pytest 6",
)
def test_modern_colon_keyword(test_path):
    test_path.makepyfile(
        test_flow="""
        import pytest

        @pytest.mark.parametrize("value", [pytest.param(1, id="tail:")])
        @pytest.mark.dependency(depends=["test_setup"])
        def test_consumer(value):
            pass

        @pytest.mark.dependency()
        def test_setup():
            pass
        """
    )
    result = test_path.runpytest(*OPTIONS, "-k", "tail:")
    assert_outcomes(result, passed=2)
