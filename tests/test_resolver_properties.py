"""Check small dependency universes against an exhaustive independent oracle."""

from __future__ import annotations

import itertools
import os
from typing import TYPE_CHECKING, NamedTuple

from hypothesis import example, given, settings
from hypothesis import strategies as st
from typing_extensions import override

from resolvelib import AbstractProvider, BaseReporter, ResolutionImpossible, Resolver

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from resolvelib.resolvers import RequirementInformation

# A short CI run covers the fixed regressions; larger campaigns are opt-in.
PROPERTY_EXAMPLES = int(os.environ.get("RESOLVELIB_PROPERTY_EXAMPLES", "500"))


class Requirement(NamedTuple):
    name: str
    versions: frozenset[int]


class Candidate(NamedTuple):
    name: str
    version: int


class Scenario(NamedTuple):
    versions: dict[str, tuple[int, ...]]
    dependencies: dict[Candidate, tuple[Requirement, ...]]
    roots: tuple[Requirement, ...]
    priority: tuple[str, ...]


MISSING_DEPENDENCY = Scenario(
    versions={"crow": (1, 2), "parrot": (1, 2, 3), "ant": (1, 2)},
    dependencies={
        Candidate("crow", 1): (Requirement("ant", frozenset({1})),),
        Candidate("crow", 2): (Requirement("parrot", frozenset({1, 2, 3})),),
        Candidate("parrot", 1): (Requirement("crow", frozenset({1, 2})),),
        Candidate("parrot", 2): (Requirement("crow", frozenset({1})),),
        Candidate("parrot", 3): (Requirement("ant", frozenset({1, 2})),),
        Candidate("ant", 1): (Requirement("crow", frozenset({2})),),
        Candidate("ant", 2): (
            Requirement("parrot", frozenset({1})),
            Requirement("crow", frozenset({1})),
        ),
    },
    roots=(Requirement("crow", frozenset({1, 2})),),
    priority=("crow", "parrot", "ant"),
)


@st.composite
def scenarios(draw: st.DrawFn) -> Scenario:
    package_count = draw(st.integers(min_value=1, max_value=4))
    names = tuple(f"p{index}" for index in range(package_count))
    versions = {
        name: tuple(range(1, draw(st.integers(min_value=1, max_value=3)) + 1))
        for name in names
    }
    dependencies: dict[Candidate, tuple[Requirement, ...]] = {}
    for index, (name, available) in enumerate(versions.items()):
        for version in available:
            # Forward-only edges keep the generated cases acyclic.
            later_names = names[index + 1 :]
            targets = (
                draw(st.lists(st.sampled_from(later_names), max_size=3))
                if later_names
                else []
            )
            requirements = []
            for target in targets:
                allowed = draw(st.sets(st.sampled_from(versions[target])))
                requirements.append(Requirement(target, frozenset(allowed)))

            dependencies[Candidate(name, version)] = tuple(requirements)

    root_names = draw(st.lists(st.sampled_from(names), min_size=1, max_size=3))
    roots = []
    for name in root_names:
        allowed = draw(st.sets(st.sampled_from(versions[name])))
        roots.append(Requirement(name, frozenset(allowed)))

    priority = tuple(draw(st.permutations(names)))
    return Scenario(versions, dependencies, tuple(roots), priority)


class UniverseProvider(AbstractProvider[Requirement, Candidate, str]):
    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario

    @override
    def identify(self, requirement_or_candidate: Requirement | Candidate) -> str:
        return requirement_or_candidate.name

    @override
    def get_preference(
        self,
        identifier: str,
        resolutions: Mapping[str, Candidate],
        candidates: Mapping[str, Iterator[Candidate]],
        information: Mapping[
            str, Iterator[RequirementInformation[Requirement, Candidate]]
        ],
        backtrack_causes: Sequence[RequirementInformation[Requirement, Candidate]],
    ) -> int:
        del resolutions, candidates, information, backtrack_causes
        return self.scenario.priority.index(identifier)

    @override
    def find_matches(
        self,
        identifier: str,
        requirements: Mapping[str, Iterator[Requirement]],
        incompatibilities: Mapping[str, Iterator[Candidate]],
    ) -> list[Candidate]:
        required = tuple(requirements[identifier])
        incompatible = set(incompatibilities[identifier])
        return [
            Candidate(identifier, version)
            for version in reversed(self.scenario.versions[identifier])
            if Candidate(identifier, version) not in incompatible
            and all(version in requirement.versions for requirement in required)
        ]

    @override
    def is_satisfied_by(self, requirement: Requirement, candidate: Candidate) -> bool:
        return (
            candidate.name == requirement.name
            and candidate.version in requirement.versions
        )

    @override
    def get_dependencies(self, candidate: Candidate) -> tuple[Requirement, ...]:
        return self.scenario.dependencies[candidate]


def valid_selection(scenario: Scenario, mapping: dict[str, Candidate]) -> bool:
    if any(
        requirement.name not in mapping
        or mapping[requirement.name].version not in requirement.versions
        for requirement in scenario.roots
    ):
        return False

    return all(
        requirement.name in mapping
        and mapping[requirement.name].version in requirement.versions
        for candidate in mapping.values()
        for requirement in scenario.dependencies[candidate]
    )


def has_solution(scenario: Scenario) -> bool:
    names = tuple(scenario.versions)
    options = ((None, *scenario.versions[name]) for name in names)
    for selection in itertools.product(*options):
        mapping = {
            name: Candidate(name, version)
            for name, version in zip(names, selection)
            if version is not None
        }
        if valid_selection(scenario, mapping):
            return True
    return False


def reachable_names(scenario: Scenario, mapping: dict[str, Candidate]) -> set[str]:
    pending = [requirement.name for requirement in scenario.roots]
    reachable: set[str] = set()
    while pending:
        name = pending.pop()
        if name in reachable:
            continue

        reachable.add(name)
        pending.extend(
            requirement.name for requirement in scenario.dependencies[mapping[name]]
        )
    return reachable


@settings(max_examples=PROPERTY_EXAMPLES, deadline=None)
@example(MISSING_DEPENDENCY)
@given(scenarios())
def test_resolution_matches_exhaustive_oracle(scenario: Scenario) -> None:
    resolver = Resolver(UniverseProvider(scenario), BaseReporter())
    try:
        result = resolver.resolve(scenario.roots, max_rounds=2000)
    except ResolutionImpossible:
        assert not has_solution(scenario), scenario
        return

    assert valid_selection(scenario, result.mapping), scenario
    assert set(result.mapping) == reachable_names(scenario, result.mapping), scenario
