"""Regression cases for soft trade-offs, without unrelated calendar constraints."""
from datetime import datetime

import pytest
from ortools.sat.python import cp_model

from solver.context import SolverContext
from solver.engine import (
    _build_day_dates,
    _build_planning_variables,
    _load_shift_durations,
    _load_solver_settings,
)
from solver.objective import apply_objective


def _choice_context(vacations=("Jour", "Nuit")):
    agents = [
        {"name": name, "preferences": {"preferred": [], "avoid": []}}
        for name in ("Agent", "Alternative")
    ]
    config = {
        "vacations": list(vacations),
        "vacation_durations": {**dict.fromkeys(vacations, 12), "Conge": 7},
        "holidays": [],
    }
    ctx = SolverContext(
        model=cp_model.CpModel(), config=config, agents=agents,
        vacations=list(vacations), week_schedule=["Ven. 05-02"], day_off={},
        previous_week_schedule=[], initial_shifts={}, existing_assignments={},
        holidays=[], planning_start_date=datetime(2027, 2, 5),
    )
    _load_solver_settings(ctx)
    _load_shift_durations(ctx)
    _build_day_dates(ctx)
    _build_planning_variables(ctx)
    for agent in agents:
        ctx.model.Add(sum(ctx.planning[agent["name"], "Ven. 05-02", shift]
                          for shift in vacations) <= 1)
    for shift in vacations:
        ctx.model.Add(sum(ctx.planning[agent["name"], "Ven. 05-02", shift]
                          for agent in agents) == 1)
    return ctx


def _solve(ctx):
    apply_objective(ctx)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 5
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    return solver


@pytest.mark.parametrize("avoidance", ["type", "weekday"])
def test_explicit_avoidance_outweighs_preserving_two_unlocked_cells(avoidance):
    ctx = _choice_context()
    if avoidance == "type":
        ctx.agents[0]["preferences"]["avoid"] = ["Nuit"]
    else:
        ctx.agents[0]["preferences"]["avoid_weekdays"] = ["saturday"]
    ctx.existing_assignments = {
        ("Agent", "Ven. 05-02"): "Nuit",
        ("Alternative", "Ven. 05-02"): "Jour",
    }

    solver = _solve(ctx)

    assert solver.Value(ctx.planning["Agent", "Ven. 05-02", "Jour"]) == 1
    assert solver.Value(ctx.planning["Alternative", "Ven. 05-02", "Nuit"]) == 1


def test_unlocked_preservation_still_matters_without_an_avoidance():
    ctx = _choice_context()
    ctx.existing_assignments = {
        ("Agent", "Ven. 05-02"): "Nuit",
        ("Alternative", "Ven. 05-02"): "Jour",
    }

    solver = _solve(ctx)

    assert solver.Value(ctx.planning["Agent", "Ven. 05-02", "Nuit"]) == 1


def test_simple_preference_outweighs_recovering_one_full_vacation():
    ctx = _choice_context(vacations=("Nuit",))
    ctx.agents[0]["preferences"]["preferred"] = ["Nuit"]
    # The alternative is 12 h short; this agent has already reached the target.
    ctx.monthly_paid_hours_shortfall_objective = (
        120 * ctx.planning["Agent", "Ven. 05-02", "Nuit"]
    )

    solver = _solve(ctx)

    assert solver.Value(ctx.planning["Agent", "Ven. 05-02", "Nuit"]) == 1


@pytest.mark.parametrize(
    ("repetitions_avoided", "takes_avoided_shift"), [(1, 0), (2, 1)]
)
def test_explicit_avoidance_is_strong_but_compensable(
    repetitions_avoided, takes_avoided_shift
):
    ctx = _choice_context()
    ctx.agents[0]["preferences"]["avoid"] = ["Nuit"]
    takes_night = ctx.planning["Agent", "Ven. 05-02", "Nuit"]
    ctx.weekend_alternation_objective = repetitions_avoided * (1 - takes_night)

    solver = _solve(ctx)

    assert solver.Value(takes_night) == takes_avoided_shift


def test_explicit_avoidance_does_not_override_a_hard_lock():
    ctx = _choice_context()
    ctx.agents[0]["preferences"]["avoid"] = ["Nuit"]
    ctx.model.Add(ctx.planning["Agent", "Ven. 05-02", "Nuit"] == 1)

    solver = _solve(ctx)

    assert solver.Value(ctx.planning["Agent", "Ven. 05-02", "Nuit"]) == 1
