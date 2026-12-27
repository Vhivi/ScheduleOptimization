from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from ortools.sat.python import cp_model
from app import generate_planning, get_active_config, load_default_config, set_active_config
from solver.catalog import AssignmentMetadata
from solver.constraints.hard import (
    avoid_day_after_night,
    block_external_assignments,
    block_training_days,
    enforce_full_weekend_composition,
    enforce_min_free_weekends_per_horizon,
)
from solver.constraints.mixed import limit_weekly_nights_and_hours
from solver.constraints.soft import (
    balance_paid_hours,
    balance_paid_hours_by_period,
    penalize_monthly_paid_hours_shortfall,
    penalize_non_alternating_weekends,
    penalize_rolling_5_day_workload,
    penalize_weekend_monday_nights,
    reward_coworker_preferences,
)


def _weekend_accounting_context(
    forced_day,
    assignment,
    min_free_weekends=1,
    agent_names=("Agent",),
    previous_friday=False,
    lock_previous=True,
):
    model = cp_model.CpModel()
    days = ["Ven. 09-01", "Sam. 10-01", "Dim. 11-01", "Lun. 12-01"]
    assignments = ["Jour", "Nuit"]
    planning = {
        (agent_name, day, vacation): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{vacation}"
        )
        for agent_name in agent_names
        for day in days
        for vacation in assignments
    }
    for key, variable in planning.items():
        model.Add(
            variable
            == (key[0] == "Agent" and key[1] == forced_day and key[2] == assignment)
        )

    return SimpleNamespace(
        agents=[{"name": agent_name} for agent_name in agent_names],
        assignable_vacations=assignments,
        assignment_metadata={
            "Jour": AssignmentMetadata(
                "Jour", "Jour", 120, start_time="07:00", end_time="19:00"
            ),
            "Nuit": AssignmentMetadata(
                "Nuit",
                "Nuit",
                120,
                is_night=True,
                start_time="19:00",
                end_time="07:00",
            ),
        },
        week_schedule=days[1:] if previous_friday else days,
        previous_week_schedule=days[:1] if previous_friday else [],
        initial_shifts=(
            {"Agent": [[days[0], assignment]]}
            if previous_friday and lock_previous
            else {}
        ),
        day_dates={
            day: datetime(2026, 1, 9) + timedelta(days=index)
            for index, day in enumerate(days)
        },
        planning=planning,
        model=model,
        min_free_weekends_per_horizon=min_free_weekends,
    )


def _monthly_sunday_context(
    forced_shifts=(),
    *,
    previous_shifts=None,
    min_free_weekends=4,
    include_in_balance=True,
    unavailable=(),
    vacations=(),
    training=(),
    external=(),
    month_start=datetime(2026, 1, 1),
    days_in_month=31,
):
    model = cp_model.CpModel()
    dates = [month_start + timedelta(days=index) for index in range(days_in_month)]
    previous_dates = (
        []
        if previous_shifts is None
        else [month_start - timedelta(days=index) for index in range(7, 0, -1)]
    )
    all_dates = previous_dates + dates
    abbreviations = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]
    all_days = [
        f"{abbreviations[day_date.weekday()]}. {day_date.strftime('%d-%m')}"
        for day_date in all_dates
    ]
    previous_days = all_days[: len(previous_dates)]
    days = all_days[len(previous_dates) :]
    assignments = ["Jour", "Nuit"]
    forced = set(forced_shifts) | set(previous_shifts or [])
    planning = {
        ("Agent", day, assignment): model.NewBoolVar(
            f"planning_Agent_{day}_{assignment}"
        )
        for day in all_days
        for assignment in assignments
    }
    for (_, day, assignment), variable in planning.items():
        model.Add(variable == ((day, assignment) in forced))

    labels_by_full_date = {
        day_date.strftime("%d-%m-%Y"): day
        for day, day_date in zip(all_days, all_dates)
    }
    return SimpleNamespace(
        agents=[
            {
                "name": "Agent",
                "include_in_balance": include_in_balance,
                "unavailable": list(unavailable),
                "vacations": list(vacations),
            }
        ],
        assignable_vacations=assignments,
        assignment_metadata={
            "Jour": AssignmentMetadata(
                "Jour", "Jour", 120, start_time="07:00", end_time="19:00"
            ),
            "Nuit": AssignmentMetadata(
                "Nuit",
                "Nuit",
                120,
                is_night=True,
                start_time="19:00",
                end_time="07:00",
            ),
        },
        week_schedule=days,
        previous_week_schedule=previous_days,
        initial_shifts=(
            {} if previous_shifts is None else {"Agent": list(previous_shifts)}
        ),
        day_dates=dict(zip(all_days, all_dates)),
        planning=planning,
        model=model,
        min_free_weekends_per_horizon=min_free_weekends,
        weekend_alternation_penalty=1000,
        weekend_alternation_objective=0,
        training_hours_by_day={
            ("Agent", labels_by_full_date[date_value]): 70
            for date_value in training
        },
        external_assignment_hours_by_day={
            ("Agent", labels_by_full_date[date_value]): 120
            for date_value in external
        },
    )


@pytest.mark.parametrize(
    ("forced_shifts", "expected_status"),
    [
        ([], cp_model.OPTIMAL),
        ([('Ven. 09-01', 'Nuit')], cp_model.OPTIMAL),
        ([('Sam. 10-01', 'Jour')], cp_model.INFEASIBLE),
        ([('Dim. 11-01', 'Nuit')], cp_model.INFEASIBLE),
        (
            [('Sam. 10-01', 'Nuit'), ('Dim. 11-01', 'Jour')],
            cp_model.OPTIMAL,
        ),
    ],
)
def test_full_weekend_composition_uses_assignment_days(
    forced_shifts, expected_status
):
    ctx = _monthly_sunday_context(forced_shifts, min_free_weekends=0)
    enforce_full_weekend_composition(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == expected_status


@pytest.mark.parametrize(
    ("forced_shifts", "expected_status"),
    [
        ([('Ven. 09-01', 'Nuit')], cp_model.OPTIMAL),
        ([('Sam. 10-01', 'Nuit')], cp_model.INFEASIBLE),
        ([('Dim. 11-01', 'Nuit')], cp_model.INFEASIBLE),
        ([('Lun. 12-01', 'Nuit')], cp_model.OPTIMAL),
        (
            [('Ven. 09-01', 'Nuit'), ('Lun. 12-01', 'Nuit')],
            cp_model.INFEASIBLE,
        ),
    ],
)
def test_qualifying_sunday_uses_real_night_overlap(forced_shifts, expected_status):
    ctx = _monthly_sunday_context(forced_shifts)
    enforce_min_free_weekends_per_horizon(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == expected_status


@pytest.mark.parametrize("fixed_work", ["training", "external"])
def test_qualifying_sunday_counts_fixed_work(fixed_work):
    ctx = _monthly_sunday_context(**{fixed_work: ["11-01-2026"]})
    enforce_min_free_weekends_per_horizon(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == cp_model.INFEASIBLE


@pytest.mark.parametrize(
    "absence",
    [
        {"unavailable": ["11-01-2026"]},
        {"vacations": [{"start": "11-01-2026", "end": "11-01-2026"}]},
    ],
)
def test_absence_does_not_count_as_planned_sunday_rest(absence):
    ctx = _monthly_sunday_context(**absence)
    enforce_min_free_weekends_per_horizon(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == cp_model.INFEASIBLE


def test_qualifying_sunday_rule_excludes_occasional_agent():
    ctx = _monthly_sunday_context(
        [("Dim. 11-01", "Nuit")], include_in_balance=False
    )
    enforce_min_free_weekends_per_horizon(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == cp_model.OPTIMAL


def test_qualifying_sunday_rule_is_skipped_for_partial_month():
    ctx = _monthly_sunday_context([("Dim. 11-01", "Nuit")])
    ctx.week_schedule = ctx.week_schedule[4:11]
    enforce_min_free_weekends_per_horizon(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == cp_model.OPTIMAL


def test_last_sunday_cannot_use_unknown_next_month_monday():
    ctx = _monthly_sunday_context(
        [("Sam. 30-01", "Jour")],
        min_free_weekends=5,
        month_start=datetime(2027, 1, 1),
    )
    enforce_min_free_weekends_per_horizon(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == cp_model.INFEASIBLE


def test_monthly_sunday_minimum_rejects_impossible_configuration():
    ctx = _monthly_sunday_context(min_free_weekends=5)

    with pytest.raises(ValueError, match="available_sundays=4"):
        enforce_min_free_weekends_per_horizon(ctx)


@pytest.mark.parametrize(
    ("forced_shifts", "expected_repetitions"),
    [
        ([], 3),
        (
            [
                ("Sam. 10-01", "Jour"),
                ("Dim. 11-01", "Jour"),
                ("Sam. 24-01", "Jour"),
                ("Dim. 25-01", "Jour"),
            ],
            0,
        ),
        ([("Ven. 09-01", "Nuit")], 3),
        ([("Ven. 09-01", "Nuit"), ("Lun. 12-01", "Jour")], 1),
    ],
)
def test_weekend_alternation_uses_regulatory_night_boundaries(
    forced_shifts, expected_repetitions
):
    ctx = _monthly_sunday_context(forced_shifts, min_free_weekends=0)
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == expected_repetitions


@pytest.mark.parametrize("fixed_work", ["training", "external"])
def test_weekend_alternation_counts_fixed_monday_work(fixed_work):
    ctx = _monthly_sunday_context(
        [("Ven. 09-01", "Nuit")],
        min_free_weekends=0,
        **{fixed_work: ["12-01-2026"]},
    )
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == 1


@pytest.mark.parametrize(
    ("previous_shifts", "expected_repetitions"),
    [
        ([], 1),
        (
            [("Sam. 27-12", "Jour"), ("Dim. 28-12", "Jour")],
            0,
        ),
    ],
)
def test_weekend_alternation_uses_previous_schedule(
    previous_shifts, expected_repetitions
):
    ctx = _monthly_sunday_context(
        [
            ("Sam. 10-01", "Jour"),
            ("Dim. 11-01", "Jour"),
            ("Sam. 24-01", "Jour"),
            ("Dim. 25-01", "Jour"),
        ],
        previous_shifts=previous_shifts,
        min_free_weekends=0,
    )
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == expected_repetitions


@pytest.mark.parametrize("manual_current_shifts", [False, True])
def test_weekend_alternation_ignores_previous_dates_without_history(
    manual_current_shifts,
):
    shifts = [
        ("Sam. 10-01", "Jour"),
        ("Dim. 11-01", "Jour"),
        ("Sam. 24-01", "Jour"),
        ("Dim. 25-01", "Jour"),
    ]
    ctx = _monthly_sunday_context(
        shifts, previous_shifts=[], min_free_weekends=0
    )
    ctx.initial_shifts = {"Agent": shifts} if manual_current_shifts else {}
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == 0


def test_weekend_alternation_keeps_known_rest_from_team_history():
    ctx = _monthly_sunday_context(
        [
            ("Sam. 10-01", "Jour"),
            ("Dim. 11-01", "Jour"),
            ("Sam. 24-01", "Jour"),
            ("Dim. 25-01", "Jour"),
        ],
        previous_shifts=[],
        min_free_weekends=0,
    )
    ctx.agents.append({"name": "Colleague", "include_in_balance": False})
    ctx.initial_shifts = {
        "Colleague": [("Sam. 27-12", "Jour"), ("Dim. 28-12", "Jour")]
    }
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == 1


@pytest.mark.parametrize(
    ("forced_shifts", "penalize_free", "expected_repetitions"),
    [
        ([], True, 3),
        ([], False, 0),
        (
            [
                ("Sam. 03-01", "Jour"),
                ("Dim. 04-01", "Jour"),
                ("Sam. 10-01", "Jour"),
                ("Dim. 11-01", "Jour"),
            ],
            False,
            1,
        ),
    ],
)
def test_weekend_alternation_can_allow_consecutive_free_weekends(
    forced_shifts, penalize_free, expected_repetitions
):
    ctx = _monthly_sunday_context(forced_shifts, min_free_weekends=0)
    ctx.agents[0]["penalize_consecutive_free_weekends"] = penalize_free
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == expected_repetitions


def test_allowing_consecutive_free_weekends_keeps_minimum_rest_mandatory():
    ctx = _monthly_sunday_context(
        [("Dim. 11-01", "Nuit")], min_free_weekends=4
    )
    ctx.agents[0]["penalize_consecutive_free_weekends"] = False
    enforce_min_free_weekends_per_horizon(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == cp_model.INFEASIBLE


@pytest.mark.parametrize(
    "absence",
    [
        {"unavailable": ["04-01-2026"]},
        {"vacations": [{"start": "04-01-2026", "end": "04-01-2026"}]},
    ],
)
def test_weekend_alternation_counts_absence_as_free(absence):
    ctx = _monthly_sunday_context(
        [
            ("Sam. 10-01", "Jour"),
            ("Dim. 11-01", "Jour"),
            ("Sam. 24-01", "Jour"),
            ("Dim. 25-01", "Jour"),
        ],
        previous_shifts=[
            ("Sam. 27-12", "Jour"),
            ("Dim. 28-12", "Jour"),
        ],
        min_free_weekends=0,
        **absence,
    )
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == 0


def test_weekend_alternation_excludes_occasional_agent():
    ctx = _monthly_sunday_context(
        min_free_weekends=0, include_in_balance=False
    )
    penalize_non_alternating_weekends(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_alternation_objective) == 0


def _weekend_monday_night_context(agent_names, night_assignments=None, penalty=500):
    model = cp_model.CpModel()
    days = ["Sam. 10-01", "Dim. 11-01", "Lun. 12-01"]
    assignments = night_assignments or ["Nuit"]
    planning = {
        (agent_name, day, assignment): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{assignment}"
        )
        for agent_name in agent_names
        for day in days
        for assignment in assignments
    }
    metadata = {
        assignment: AssignmentMetadata(
            name=assignment,
            parent="Nuit",
            duration=120,
            is_night=True,
        )
        for assignment in assignments
    }
    ctx = SimpleNamespace(
        agents=[{"name": agent_name} for agent_name in agent_names],
        assignable_vacations=assignments,
        assignment_metadata=metadata,
        week_schedule=days,
        planning=planning,
        model=model,
        weekend_monday_night_penalty=penalty,
        weekend_monday_night_objective=0,
    )
    for agent_name in agent_names:
        for day in days:
            model.Add(
                sum(planning[(agent_name, day, assignment)] for assignment in assignments)
                <= 1
            )
    return ctx


def test_weekend_monday_night_penalty_prefers_an_available_alternative():
    ctx = _weekend_monday_night_context(["Weekend", "Monday"])
    saturday, sunday, monday = ctx.week_schedule

    ctx.model.Add(ctx.planning[("Weekend", saturday, "Nuit")] == 1)
    ctx.model.Add(ctx.planning[("Weekend", sunday, "Nuit")] == 1)
    ctx.model.Add(
        ctx.planning[("Weekend", monday, "Nuit")]
        + ctx.planning[("Monday", monday, "Nuit")]
        == 1
    )
    penalize_weekend_monday_nights(ctx)
    ctx.model.Minimize(
        ctx.weekend_monday_night_penalty * ctx.weekend_monday_night_objective
    )

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.planning[("Weekend", monday, "Nuit")]) == 0
    assert solver.Value(ctx.planning[("Monday", monday, "Nuit")]) == 1


def test_weekend_monday_night_sequence_remains_feasible_when_required():
    ctx = _weekend_monday_night_context(["Required"])
    for day in ctx.week_schedule:
        ctx.model.Add(ctx.planning[("Required", day, "Nuit")] == 1)

    penalize_weekend_monday_nights(ctx)
    ctx.model.Minimize(
        ctx.weekend_monday_night_penalty * ctx.weekend_monday_night_objective
    )

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_monday_night_objective) == 1


def test_generate_planning_accepts_required_weekend_monday_night_sequence():
    agent = {
        "name": "Only Night Agent",
        "preferences": {"preferred": ["Nuit"], "avoid": []},
        "restriction": [],
        "unavailable": [],
        "training": [],
        "exclusion": [],
        "vacations": [],
    }
    days = ["Sam. 10-01", "Dim. 11-01", "Lun. 12-01"]
    runtime_config = {
        "vacations": ["Nuit"],
        "vacation_durations": {"Nuit": 12, "Conge": 7},
        "vacation_metadata": {
            "Nuit": {"is_night": True, "requires_next_day_rest": True}
        },
        "staffing_requirements": {"Nuit": 1},
        "holidays": [],
        "solver": {
            "max_time_seconds": 30,
            "relative_gap_limit": 0.1,
            "num_search_workers": 0,
            "global_max_gap": 240,
            "period_max_gap": 240,
            "max_weekly_hours": 36,
            "optimize_period_balance": False,
            "period_balance_weight": 2,
            "min_free_weekends_per_horizon": 0,
            "weekend_monday_night_penalty": 500,
        },
    }

    result = generate_planning(
        agents=[agent],
        vacations=["Nuit"],
        week_schedule=days,
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={},
        planning_start_date="2026-01-10",
        runtime_config=runtime_config,
    )

    assert "info" not in result
    assert result[agent["name"]] == [(day, "Nuit") for day in days]


def test_generate_planning_uses_default_penalty_to_avoid_sequence():
    weekend_agent = {
        "name": "Weekend",
        "preferences": {"preferred": ["Nuit"], "avoid": []},
        "restriction": [],
        "unavailable": [],
        "training": [],
        "exclusion": [],
        "vacations": [],
    }
    alternative_agent = {
        "name": "Alternative",
        "preferences": {"preferred": [], "avoid": []},
        "restriction": [],
        "unavailable": [],
        "training": [],
        "exclusion": [],
        "vacations": [],
    }
    days = ["Sam. 10-01", "Dim. 11-01", "Lun. 12-01"]
    runtime_config = {
        "vacations": ["Nuit"],
        "vacation_durations": {"Nuit": 12, "Conge": 7},
        "vacation_metadata": {
            "Nuit": {"is_night": True, "requires_next_day_rest": True}
        },
        "staffing_requirements": {"Nuit": 1},
        "holidays": [],
        "solver": {
            "max_time_seconds": 30,
            "relative_gap_limit": 0.1,
            "num_search_workers": 0,
            "global_max_gap": 360,
            "period_max_gap": 360,
            "max_weekly_hours": 36,
            "optimize_period_balance": False,
            "period_balance_weight": 2,
            "min_free_weekends_per_horizon": 0,
        },
    }

    result = generate_planning(
        agents=[weekend_agent, alternative_agent],
        vacations=["Nuit"],
        week_schedule=days,
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={"Weekend": [(days[0], "Nuit"), (days[1], "Nuit")]},
        planning_start_date="2026-01-10",
        runtime_config=runtime_config,
    )

    assert "info" not in result
    assert (days[2], "Nuit") not in result["Weekend"]
    assert (days[2], "Nuit") in result["Alternative"]


@pytest.mark.parametrize(
    ("day", "planning_start_date", "vacation"),
    [
        ("Mer. 07-01", "2026-01-07", "Jour"),
        ("Mar. 06-01", "2026-01-06", "Nuit"),
    ],
)
def test_avoid_weekday_prefers_another_agent_including_previous_night(
    day, planning_start_date, vacation
):
    agents = [
        {
            "name": "Avoided",
            "preferences": {
                "preferred": [],
                "avoid": [],
                "avoid_weekdays": ["wednesday"],
            },
            "restriction": [],
            "unavailable": [],
            "training": [],
            "exclusion": [],
            "vacations": [],
        },
        {
            "name": "Available",
            "preferences": {"preferred": [], "avoid": [], "avoid_weekdays": []},
            "restriction": [],
            "unavailable": [],
            "training": [],
            "exclusion": [],
            "vacations": [],
        },
    ]
    runtime_config = {
        "vacations": [vacation],
        "vacation_durations": {vacation: 12, "Conge": 7},
        "vacation_metadata": {
            vacation: {
                "is_night": vacation == "Nuit",
                "start_time": "19:00" if vacation == "Nuit" else "07:00",
                "end_time": "07:00" if vacation == "Nuit" else "19:00",
            }
        },
        "staffing_requirements": {vacation: 1},
        "holidays": [],
        "solver": {"max_weekly_hours": 36},
    }

    result = generate_planning(
        agents=agents,
        vacations=[vacation],
        week_schedule=[day],
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={},
        planning_start_date=planning_start_date,
        runtime_config=runtime_config,
    )

    assert (day, vacation) not in result["Avoided"]
    assert (day, vacation) in result["Available"]


def test_avoid_weekday_remains_feasible_when_agent_is_required():
    day = "Mer. 07-01"
    agent = {
        "name": "Required",
        "preferences": {
            "preferred": [],
            "avoid": [],
            "avoid_weekdays": ["wednesday"],
        },
        "restriction": [],
        "unavailable": [],
        "training": [],
        "exclusion": [],
        "vacations": [],
    }
    runtime_config = {
        "vacations": ["Jour"],
        "vacation_durations": {"Jour": 12, "Conge": 7},
        "staffing_requirements": {"Jour": 1},
        "holidays": [],
        "solver": {"max_weekly_hours": 36},
    }

    result = generate_planning(
        agents=[agent],
        vacations=["Jour"],
        week_schedule=[day],
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={},
        planning_start_date="2026-01-07",
        runtime_config=runtime_config,
    )

    assert result["Required"] == [(day, "Jour")]


def test_weekend_monday_night_sequence_is_counted_once_with_night_segments():
    assignments = ["Nuit debut", "Nuit fin"]
    ctx = _weekend_monday_night_context(["Segmented"], assignments)
    forced = zip(ctx.week_schedule, ["Nuit debut", "Nuit fin", "Nuit debut"])
    for day, assignment in forced:
        ctx.model.Add(ctx.planning[("Segmented", day, assignment)] == 1)

    penalize_weekend_monday_nights(ctx)

    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.weekend_monday_night_objective) == 1


def _coworker_context(coworker_preferences, assignments=("Jour",)):
    model = cp_model.CpModel()
    day = "Lun. 05-01"
    planning = {
        (agent_name, day, assignment): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{assignment}"
        )
        for agent_name in coworker_preferences
        for assignment in assignments
    }
    return SimpleNamespace(
        agents=[
            {
                "name": agent_name,
                "preferences": {
                    "preferred": [],
                    "avoid": [],
                    "coworkers": preferences,
                },
            }
            for agent_name, preferences in coworker_preferences.items()
        ],
        assignable_vacations=list(assignments),
        week_schedule=[day],
        planning=planning,
        model=model,
        coworker_preference_weight=50,
        coworker_preference_objective=0,
    )


def test_mutual_coworker_preference_favors_same_assignment():
    ctx = _coworker_context(
        {"Agent": {"Preferred": 2}, "Preferred": {"Agent": 2}, "Other": {}}
    )
    day = ctx.week_schedule[0]
    ctx.model.Add(ctx.planning[("Agent", day, "Jour")] == 1)
    ctx.model.Add(
        ctx.planning[("Preferred", day, "Jour")]
        + ctx.planning[("Other", day, "Jour")]
        == 1
    )

    reward_coworker_preferences(ctx)
    ctx.model.Maximize(
        ctx.coworker_preference_weight * ctx.coworker_preference_objective
    )
    solver = cp_model.CpSolver()

    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.planning[("Preferred", day, "Jour")]) == 1


def test_unilateral_positive_coworker_preference_has_no_bonus():
    ctx = _coworker_context({"Agent": {"Coworker": 2}, "Coworker": {}})
    day = ctx.week_schedule[0]
    ctx.model.Add(ctx.planning[("Agent", day, "Jour")] == 1)
    ctx.model.Add(ctx.planning[("Coworker", day, "Jour")] == 1)

    reward_coworker_preferences(ctx)
    solver = cp_model.CpSolver()

    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.coworker_preference_objective) == 0


def test_negative_coworker_preference_avoids_same_assignment_when_possible():
    ctx = _coworker_context(
        {"Agent": {"Avoided": -2}, "Avoided": {}, "Other": {}}
    )
    day = ctx.week_schedule[0]
    ctx.model.Add(ctx.planning[("Agent", day, "Jour")] == 1)
    ctx.model.Add(
        ctx.planning[("Avoided", day, "Jour")]
        + ctx.planning[("Other", day, "Jour")]
        == 1
    )

    reward_coworker_preferences(ctx)
    ctx.model.Maximize(
        ctx.coworker_preference_weight * ctx.coworker_preference_objective
    )
    solver = cp_model.CpSolver()

    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.planning[("Avoided", day, "Jour")]) == 0


def test_negative_coworker_preference_remains_feasible_when_required():
    ctx = _coworker_context({"Agent": {"Coworker": -2}, "Coworker": {}})
    day = ctx.week_schedule[0]
    ctx.model.Add(ctx.planning[("Agent", day, "Jour")] == 1)
    ctx.model.Add(ctx.planning[("Coworker", day, "Jour")] == 1)

    reward_coworker_preferences(ctx)

    assert cp_model.CpSolver().Solve(ctx.model) == cp_model.OPTIMAL


def test_coworker_preference_requires_exact_same_assignment():
    ctx = _coworker_context(
        {"Agent": {"Coworker": 2}, "Coworker": {"Agent": 2}},
        assignments=("Jour", "Nuit"),
    )
    day = ctx.week_schedule[0]
    for agent_name, assignment in (("Agent", "Jour"), ("Coworker", "Nuit")):
        for candidate in ctx.assignable_vacations:
            ctx.model.Add(
                ctx.planning[(agent_name, day, candidate)] == (candidate == assignment)
            )

    reward_coworker_preferences(ctx)
    solver = cp_model.CpSolver()

    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert solver.Value(ctx.coworker_preference_objective) == 0


def _solve_forced_paid_hours_balance(
    agents, apply_global=True, apply_period=True, external_assignment_hours_by_day=None
):
    model = cp_model.CpModel()
    day = "Lun. 01-06"
    planning = {
        (agent["name"], day, "Jour"): model.NewBoolVar(
            f"planning_{agent['name']}_{day}_Jour"
        )
        for agent in agents
    }
    ctx = SimpleNamespace(
        agents=agents,
        assignable_vacations=["Jour"],
        week_schedule=[day],
        planning=planning,
        shift_durations={"Jour": 120},
        leave_paid_hours_by_day={},
        external_assignment_hours_by_day=external_assignment_hours_by_day or {},
        global_max_gap=0,
        period_max_gap=0,
        model=model,
        period_balancing_objective=0,
    )

    if apply_global:
        balance_paid_hours(ctx)
    if apply_period:
        balance_paid_hours_by_period(ctx)

    for index, agent in enumerate(agents):
        model.Add(planning[(agent["name"], day, "Jour")] == int(index < 2))

    return cp_model.CpSolver().Solve(model)


def _solve_forced_weekly_shifts(
    max_weekly_hours,
    training_hours_by_day=None,
    external_assignment_hours_by_day=None,
    forced_shifts=None,
    shift_durations=None,
):
    model = cp_model.CpModel()
    agent_name = "Agent1"
    shift_durations = shift_durations or {"Jour": 120, "Nuit": 120}
    vacations = list(shift_durations)
    week = [
        "Lun. 01-06",
        "Mar. 02-06",
        "Mer. 03-06",
        "Jeu. 04-06",
        "Ven. 05-06",
    ]
    planning = {
        (agent_name, day, vacation): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{vacation}"
        )
        for day in week
        for vacation in vacations
    }

    ctx = SimpleNamespace(
        agents=[{"name": agent_name}],
        vacations=vacations,
        weeks_split=[week],
        planning=planning,
        shift_durations=shift_durations,
        training_hours_by_day=training_hours_by_day or {},
        external_assignment_hours_by_day=external_assignment_hours_by_day or {},
        max_weekly_hours=max_weekly_hours,
        model=model,
    )

    limit_weekly_nights_and_hours(ctx)

    forced_shifts = forced_shifts or {
        ("Lun. 01-06", "Jour"),
        ("Mar. 02-06", "Jour"),
        ("Mer. 03-06", "Nuit"),
        ("Jeu. 04-06", "Nuit"),
    }
    for day in week:
        for vacation in vacations:
            model.Add(
                planning[(agent_name, day, vacation)]
                == int((day, vacation) in forced_shifts)
            )

    solver = cp_model.CpSolver()
    return solver.Solve(model)


def _solve_rolling_workload(
    days,
    forced_shifts,
    training_hours_by_day=None,
    external_assignment_hours_by_day=None,
    leave_paid_hours_by_day=None,
    previous_day_count=0,
):
    model = cp_model.CpModel()
    agent_name = "Agent1"
    assignments = ["Jour", "Demi"]
    start_date = datetime(2026, 6, 1)
    planning = {
        (agent_name, day, assignment): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{assignment}"
        )
        for day in days
        for assignment in assignments
    }
    ctx = SimpleNamespace(
        agents=[{"name": agent_name}],
        assignable_vacations=assignments,
        week_schedule=days[previous_day_count:],
        previous_week_schedule=days[:previous_day_count],
        planning=planning,
        day_dates={
            day: start_date + timedelta(days=index) for index, day in enumerate(days)
        },
        assignment_metadata={
            "Jour": AssignmentMetadata("Jour", "Jour", 120),
            "Demi": AssignmentMetadata("Demi", "Jour", 60),
        },
        shift_durations={"Jour": 120, "Demi": 60},
        training_hours_by_day=training_hours_by_day or {},
        external_assignment_hours_by_day=external_assignment_hours_by_day or {},
        leave_paid_hours_by_day=leave_paid_hours_by_day or {},
        preferred_max_hours_per_rolling_5_days=360,
        rolling_5_day_excess_hours_objective=0,
        model=model,
    )
    for key, variable in planning.items():
        model.Add(variable == int((key[1], key[2]) in forced_shifts))

    penalize_rolling_5_day_workload(ctx)
    model.Minimize(ctx.rolling_5_day_excess_hours_objective)
    solver = cp_model.CpSolver()
    status = solver.Solve(model)
    return status, solver.Value(ctx.rolling_5_day_excess_hours_objective)


def _solve_forced_temporal_weekly_shifts(max_weekly_hours):
    model = cp_model.CpModel()
    agent_name = "Agent1"
    vacations = ["Jour", "Nuit"]
    week = [
        "Lun. 05-01",
        "Mar. 06-01",
        "Mer. 07-01",
        "Jeu. 08-01",
        "Ven. 09-01",
        "Sam. 10-01",
        "Dim. 11-01",
    ]
    planning = {
        (agent_name, day, vacation): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{vacation}"
        )
        for day in week
        for vacation in vacations
    }
    start_date = datetime(2026, 1, 5)

    ctx = SimpleNamespace(
        agents=[{"name": agent_name}],
        vacations=vacations,
        assignable_vacations=vacations,
        weeks_split=[week],
        week_schedule=week,
        planning=planning,
        day_dates={day: start_date + timedelta(days=index) for index, day in enumerate(week)},
        assignment_metadata={
            "Jour": AssignmentMetadata(name="Jour", parent="Jour", duration=120),
            "Nuit": AssignmentMetadata(
                name="Nuit",
                parent="Nuit",
                duration=120,
                is_night=True,
                requires_next_day_rest=True,
                start_time="19:00",
                end_time="07:00",
            ),
        },
        shift_durations={"Jour": 120, "Nuit": 120},
        max_weekly_hours=max_weekly_hours,
        model=model,
    )

    limit_weekly_nights_and_hours(ctx)

    forced_shifts = {
        ("Mar. 06-01", "Jour"),
        ("Ven. 09-01", "Nuit"),
        ("Sam. 10-01", "Nuit"),
        ("Dim. 11-01", "Nuit"),
    }
    for day in week:
        for vacation in vacations:
            model.Add(
                planning[(agent_name, day, vacation)]
                == int((day, vacation) in forced_shifts)
            )

    solver = cp_model.CpSolver()
    return solver.Solve(model)


def _solve_forced_continuity_weekly_shifts(
    max_weekly_hours, training=None, training_duration=70
):
    model = cp_model.CpModel()
    agent_name = "Agent1"
    vacations = ["Jour"]
    previous_week = ["Lun. 28-09", "Mar. 29-09"]
    week = ["Mer. 30-09", "Jeu. 01-10", "Ven. 02-10"]
    all_days = previous_week + week
    planning = {
        (agent_name, day, vacation): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{vacation}"
        )
        for day in all_days
        for vacation in vacations
    }
    start_date = datetime(2026, 9, 28)

    ctx = SimpleNamespace(
        agents=[{"name": agent_name, "training": training or []}],
        vacations=vacations,
        assignable_vacations=vacations,
        weeks_split=[week],
        week_schedule=week,
        previous_week_schedule=previous_week,
        planning=planning,
        day_dates={day: start_date + timedelta(days=index) for index, day in enumerate(all_days)},
        assignment_metadata={
            "Jour": AssignmentMetadata(name="Jour", parent="Jour", duration=120),
        },
        shift_durations={"Jour": 120},
        training_hours_by_day={},
        training_duration=training_duration,
        max_weekly_hours=max_weekly_hours,
        model=model,
    )

    block_training_days(ctx)
    limit_weekly_nights_and_hours(ctx)

    for day in all_days:
        model.Add(
            planning[(agent_name, day, "Jour")]
            == int((agent_name, day) not in ctx.training_hours_by_day)
        )

    solver = cp_model.CpSolver()
    return solver.Solve(model)


def _solve_week_after_previous_sunday_night(max_weekly_hours):
    model = cp_model.CpModel()
    agent_name = "Agent1"
    previous_week = ["Dim. 07-06"]
    week = ["Lun. 08-06", "Mar. 09-06", "Mer. 10-06"]
    all_days = previous_week + week
    vacations = ["Jour", "Nuit"]
    planning = {
        (agent_name, day, vacation): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{vacation}"
        )
        for day in all_days
        for vacation in vacations
    }
    ctx = SimpleNamespace(
        agents=[{"name": agent_name}],
        vacations=vacations,
        assignable_vacations=vacations,
        weeks_split=[week],
        week_schedule=week,
        previous_week_schedule=previous_week,
        planning=planning,
        day_dates={
            day: datetime(2026, 6, 7) + timedelta(days=index)
            for index, day in enumerate(all_days)
        },
        assignment_metadata={
            "Jour": AssignmentMetadata(
                "Jour", "Jour", 120, start_time="07:00", end_time="19:00"
            ),
            "Nuit": AssignmentMetadata(
                "Nuit", "Nuit", 120, start_time="19:00", end_time="07:00"
            ),
        },
        shift_durations={"Jour": 120, "Nuit": 120},
        training_hours_by_day={},
        max_weekly_hours=max_weekly_hours,
        model=model,
    )
    limit_weekly_nights_and_hours(ctx)

    forced_shifts = {(previous_week[0], "Nuit")} | {
        (day, "Jour") for day in week
    }
    for key, variable in planning.items():
        model.Add(variable == int((key[1], key[2]) in forced_shifts))

    return cp_model.CpSolver().Solve(model)


def _solve_forced_rest_sequence(
    days,
    forced_shifts,
    metadata,
    previous_days=None,
    training=None,
    with_day_dates=True,
):
    model = cp_model.CpModel()
    agent_name = "Agent1"
    previous_days = previous_days or []
    all_days = previous_days + days
    assignments = list(metadata)
    planning = {
        (agent_name, day, assignment): model.NewBoolVar(
            f"planning_{agent_name}_{day}_{assignment}"
        )
        for day in all_days
        for assignment in assignments
    }
    start_date = datetime(2026, 1, 5) - timedelta(days=len(previous_days))
    ctx = SimpleNamespace(
        agents=[{"name": agent_name, "training": training or []}],
        assignable_vacations=assignments,
        week_schedule=days,
        previous_week_schedule=previous_days,
        day_dates=(
            {day: start_date + timedelta(days=index) for index, day in enumerate(all_days)}
            if with_day_dates
            else {}
        ),
        assignment_metadata=metadata,
        planning=planning,
        model=model,
    )

    avoid_day_after_night(ctx)

    for day in all_days:
        for assignment in assignments:
            model.Add(
                planning[(agent_name, day, assignment)]
                == int((day, assignment) in forced_shifts)
            )

    return cp_model.CpSolver().Solve(model)


def _rest_metadata(night_start="19:00", night_end="07:00", include_half_night=False):
    metadata = {
        "Jour": AssignmentMetadata(
            name="Jour",
            parent="Jour",
            duration=120,
            start_time="07:00",
            end_time="19:00",
        ),
        "Nuit": AssignmentMetadata(
            name="Nuit",
            parent="Nuit",
            duration=120,
            is_night=True,
            requires_next_day_rest=True,
            start_time=night_start,
            end_time=night_end,
        ),
    }
    if include_half_night:
        metadata["Nuit debut"] = AssignmentMetadata(
            name="Nuit debut",
            parent="Nuit",
            duration=60,
            is_half=True,
            is_night=True,
            requires_next_day_rest=True,
            start_time="19:00",
            end_time="01:00",
        )
    return metadata


def test_paid_hours_balance_counts_training_as_seven_hours():
    model = cp_model.CpModel()
    day = "Lun. 05-01"
    agents = [{"name": "Agent1"}, {"name": "Agent2"}]
    planning = {
        (agent["name"], day, "Jour"): model.NewBoolVar(agent["name"])
        for agent in agents
    }
    ctx = SimpleNamespace(
        agents=agents,
        assignable_vacations=["Jour"],
        week_schedule=[day],
        planning=planning,
        shift_durations={"Jour": 70},
        leave_paid_hours_by_day={},
        training_hours_by_day={("Agent1", day): 70},
        global_max_gap=0,
        model=model,
    )

    balance_paid_hours(ctx)
    model.Add(planning[("Agent1", day, "Jour")] == 0)
    model.Add(planning[("Agent2", day, "Jour")] == 1)

    assert cp_model.CpSolver().Solve(model) in [cp_model.OPTIMAL, cp_model.FEASIBLE]


def test_paid_hours_balance_includes_agents_by_default():
    agents = [{"name": "Agent1"}, {"name": "Agent2"}, {"name": "Agent3"}]

    status = _solve_forced_paid_hours_balance(agents)

    assert status == cp_model.INFEASIBLE


def test_paid_hours_balance_counts_external_assignment_hours():
    agents = [{"name": "Agent1"}, {"name": "Agent2"}, {"name": "Agent3"}]

    status = _solve_forced_paid_hours_balance(
        agents,
        external_assignment_hours_by_day={("Agent3", "Lun. 01-06"): 120},
    )

    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_paid_hours_balance_ignores_opted_out_agent_with_zero_hours():
    agents = [
        {"name": "Agent1"},
        {"name": "Agent2"},
        {"name": "Occasional", "include_in_balance": False},
    ]

    status = _solve_forced_paid_hours_balance(agents)

    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_period_paid_hours_balance_ignores_opted_out_agent():
    agents = [
        {"name": "Agent1"},
        {"name": "Agent2"},
        {"name": "Occasional", "include_in_balance": False},
    ]

    status = _solve_forced_paid_hours_balance(
        agents, apply_global=False, apply_period=True
    )

    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def _monthly_paid_hours_shortfall(
    assignment_count,
    *,
    include_in_balance=True,
    training=(),
    external=(),
    paid_leave=(),
    partial_month=False,
    weight=1,
):
    month_start = datetime(2026, 1, 1)
    abbreviations = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]
    days = [
        f"{abbreviations[(month_start + timedelta(days=index)).weekday()]}. "
        f"{(month_start + timedelta(days=index)).strftime('%d-%m')}"
        for index in range(31)
    ]
    ctx = _monthly_sunday_context(
        [(day, "Jour") for day in days[:assignment_count]],
        min_free_weekends=0,
        include_in_balance=include_in_balance,
        training=training,
        external=external,
    )
    ctx.shift_durations = {"Jour": 120, "Nuit": 120}
    ctx.leave_paid_hours_by_day = {
        ("Agent", day): 70
        for day, day_date in ctx.day_dates.items()
        if day_date.strftime("%d-%m-%Y") in paid_leave
    }
    ctx.min_monthly_paid_hours = 1520
    ctx.monthly_paid_hours_shortfall_weight = weight
    ctx.monthly_paid_hours_shortfall_objective = 0
    if partial_month:
        ctx.week_schedule = ctx.week_schedule[:15]

    penalize_monthly_paid_hours_shortfall(ctx)
    solver = cp_model.CpSolver()
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    return solver.Value(ctx.monthly_paid_hours_shortfall_objective)


@pytest.mark.parametrize(
    ("assignment_count", "expected_penalty"),
    [(0, 1520), (10, 320), (11, 200), (12, 80), (13, 0)],
)
def test_monthly_paid_hours_shortfall_is_linear(
    assignment_count, expected_penalty
):
    assert _monthly_paid_hours_shortfall(assignment_count) == expected_penalty


def test_monthly_paid_hours_shortfall_counts_all_paid_sources():
    assert (
        _monthly_paid_hours_shortfall(
            10,
            training=["20-01-2026"],
            external=["21-01-2026"],
            paid_leave=["22-01-2026"],
        )
        == 60
    )


def test_monthly_paid_hours_shortfall_skips_partial_month():
    assert _monthly_paid_hours_shortfall(12, partial_month=True) == 0


def test_monthly_paid_hours_shortfall_excludes_occasional_agent():
    assert _monthly_paid_hours_shortfall(0, include_in_balance=False) == 0


def test_monthly_paid_hours_shortfall_can_be_disabled():
    assert _monthly_paid_hours_shortfall(0, weight=0) == 0


def test_monthly_paid_hours_shortfall_preserves_sub_shift_deficit():
    assert _monthly_paid_hours_shortfall(12, paid_leave=["22-01-2026"]) == 10


def test_paid_hours_balance_is_skipped_with_fewer_than_two_included_agents():
    agents = [
        {"name": "Permanent"},
        {"name": "Occasional", "include_in_balance": False},
    ]

    status = _solve_forced_paid_hours_balance(agents)

    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_opted_out_agent_remains_subject_to_weekly_hour_limit():
    model = cp_model.CpModel()
    agent = {"name": "Occasional", "include_in_balance": False}
    week = ["Lun. 01-06", "Mar. 02-06"]
    planning = {
        (agent["name"], day, "Jour"): model.NewBoolVar(f"planning_{day}")
        for day in week
    }
    ctx = SimpleNamespace(
        agents=[agent],
        vacations=["Jour"],
        assignable_vacations=["Jour"],
        weeks_split=[week],
        week_schedule=week,
        planning=planning,
        day_dates={},
        assignment_metadata={},
        shift_durations={"Jour": 120},
        max_weekly_hours=120,
        model=model,
    )

    limit_weekly_nights_and_hours(ctx)
    for day in week:
        model.Add(planning[(agent["name"], day, "Jour")] == 1)

    assert cp_model.CpSolver().Solve(model) == cp_model.INFEASIBLE


def test_opted_out_agent_keeps_locked_manual_shift():
    agents = [
        {
            "name": "Permanent",
            "include_in_balance": True,
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [],
            "restriction": [],
            "exclusion": [],
        },
        {
            "name": "Occasional",
            "include_in_balance": False,
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [],
            "restriction": [],
            "exclusion": [],
        },
    ]
    day = "Lun. 01-06"

    result = generate_planning(
        agents=agents,
        vacations=["Jour"],
        week_schedule=[day],
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={"Occasional": [(day, "Jour")]},
        planning_start_date="2026-06-01",
        runtime_config={
            "vacation_durations": {"Jour": 12, "Conge": 7},
            "staffing_requirements": {"Jour": 1},
            "holidays": [],
            "solver": {
                "max_time_seconds": 30,
                "relative_gap_limit": 0.1,
                "num_search_workers": 0,
                "global_max_gap": 0,
                "period_max_gap": 0,
                "max_weekly_hours": 12,
                "optimize_period_balance": False,
                "period_balance_weight": 2,
                "min_free_weekends_per_horizon": 0,
            },
        },
    )

    assert "info" not in result
    assert result["Occasional"] == [(day, "Jour")]


@pytest.fixture(autouse=True)
def _use_legacy_solver_defaults_for_constraints_tests():
    previous_config = deepcopy(get_active_config())
    test_config = deepcopy(load_default_config())
    test_config.setdefault("solver", {})["min_free_weekends_per_horizon"] = 0
    set_active_config(test_config)
    yield
    set_active_config(previous_config)


@pytest.fixture
def legacy_48_hour_weekly_cap():
    previous_config = deepcopy(get_active_config())
    test_config = deepcopy(previous_config)
    test_config["solver"]["max_weekly_hours"] = 48
    set_active_config(test_config)
    yield
    set_active_config(previous_config)


@pytest.fixture
def setup_correct_data(legacy_48_hour_weekly_cap):
    """
    Fixture to set up correct data for testing schedule optimization constraints.

    Returns:
        tuple: A tuple containing:
            - agents (list): A list of dictionaries, each representing an agent with their name, unavailable dates, training dates, and preferences.
            - vacations (list): A list of vacation types.
            - week_schedule (list): A list of strings representing the week schedule.
            - dayOff (list): A list of dates representing days off.
            - previous_week_schedule (list): A list of strings representing the previous week's schedule.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": ["01-01-2023"],
            "training": ["02-01-2023"],
            "preferences": {"preferred": ["Jour", "CDP"], "avoid": ["Nuit"]},
            "vacations": [
                { "start": "03-01-2023", "end": "05-01-2023" }
            ]
        },
        {
            "name": "Agent2",
            "unavailable": ["03-01-2023"],
            "training": ["04-01-2023"],
            "preferences": {"preferred": ["Nuit"], "avoid": ["Jour", "CDP"]},
            "vacations": [
                { "start": "01-01-2023", "end": "02-01-2023" }
            ]
        },
        {
            "name": "Agent3",
            "unavailable": ["05-01-2023"],
            "training": ["06-01-2023"],
            "preferences": {"preferred": ["Nuit"], "avoid": []},
            "vacations": []
        },
        {
            "name": "Agent4",
            "unavailable": ["07-01-2023"],
            "training": ["01-01-2023"],
            "preferences": {"preferred": ["Jour", "CDP"], "avoid": ["Nuit"]},
        },
        {
            "name": "Agent5",
            "unavailable": ["02-01-2023"],
            "training": ["03-01-2023"],
            "preferences": {"preferred": ["Jour", "CDP"], "avoid": ["Nuit"]},
        },
        {
            "name": "Agent6",
            "unavailable": ["04-01-2023"],
            "training": ["05-01-2023"],
            "preferences": {"preferred": ["Nuit"], "avoid": []},
        },
        {
            "name": "Agent7",
            "unavailable": ["06-01-2023"],
            "training": ["07-01-2023"],
            "preferences": {"preferred": ["Jour"], "avoid": ["Nuit"]},
        },
    ]
    vacations = ["Jour", "Nuit", "CDP"]
    week_schedule = [
        "Lun. 01-01",
        "Mar. 02-01",
        "Mer. 03-01",
        "Jeu. 04-01",
        "Ven. 05-01",
        "Sam. 06-01",
        "Dim. 07-01",
    ]
    dayOff = ["01-01-2023", "02-01-2023"]
    previous_week_schedule = [
        "Lun. 25-12",
        "Mar. 26-12",
        "Mer. 27-12",
        "Jeu. 28-12",
        "Ven. 29-12",
        "Sam. 30-12",
        "Dim. 31-12",
    ]
    return agents, vacations, week_schedule, dayOff, previous_week_schedule


@pytest.fixture
def setup_incorrect_data():
    """
    Fixture to set up incorrect data for testing constraints.

    Returns:
        tuple: A tuple containing:
            - agents (list): A list of dictionaries, each representing an agent with their name, unavailable dates, training dates, and preferences.
            - vacations (list): A list of vacation types.
            - week_schedule (list): A list of strings representing the week schedule.
            - dayOff (list): A list of dates representing days off.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": ["01-01-2023"],
            "training": ["02-01-2023"],
            "preferences": {"preferred": ["Jour"], "avoid": ["Nuit"]},
        },
        {
            "name": "Agent2",
            "unavailable": ["03-01-2023"],
            "training": ["04-01-2023"],
            "preferences": {"preferred": ["Nuit"], "avoid": ["Jour"]},
        },
    ]
    vacations = ["Jour", "Nuit", "CDP"]
    week_schedule = [
        "Lun. 01-01",
        "Mer. 03-01",
        "Jeu. 04-01",
        "Ven. 05-01",
        "Sam. 06-01",
        "Dim. 07-01",
    ]
    dayOff = ["01-01-2023", "02-01-2023"]
    return agents, vacations, week_schedule, dayOff


@pytest.fixture
def setup_correct_dataless():
    """
    Fixture to set up a correct dataset for testing without additional data.

    Returns:
        tuple: A tuple containing:
            - agents (list): A list of dictionaries, each representing an agent with their name, unavailable dates, training dates, and preferences.
            - vacations (list): A list of vacation types.
            - week_schedule (list): A list of strings representing the week schedule.
            - dayOff (list): A list of dates representing days off.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": ["01-01-2023"],
            "training": ["02-01-2023"],
            "preferences": {"preferred": ["Jour"], "avoid": ["Nuit"]},
        },
        {
            "name": "Agent2",
            "unavailable": ["03-01-2023"],
            "training": ["04-01-2023"],
            "preferences": {"preferred": ["Nuit"], "avoid": ["Jour"]},
        },
    ]
    vacations = ["Jour", "Nuit", "CDP"]
    week_schedule = [
        "Lun. 01-01",
        "Mar. 02-01",
        "Mer. 03-01",
        "Jeu. 04-01",
        "Ven. 05-01",
        "Sam. 06-01",
        "Dim. 07-01",
    ]
    dayOff = ["01-01-2023", "02-01-2023"]
    return agents, vacations, week_schedule, dayOff

@pytest.fixture
def setup_staff_leave_weekend():
    """
    Fixture to set up data for testing staff leave and check if the weekend shifts are not assigned.

    Returns:
        tuple: A tuple containing:
            - agents (list): A list of dictionaries, each representing an agent with their name, unavailable dates, training dates, and preferences.
            - vacations (list): A list of vacation types.
            - week_schedule (list): A list of strings representing the week schedule.
            - dayOff (list): A list of dates representing days off.
            - previous_week_schedule (list): A list of strings representing the previous week's schedule.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour", "CDP"], "avoid": ["Nuit"]},
            "vacations": [
                { "start": "06-01-2025", "end": "12-01-2025" }
            ]
        },
        {
            "name": "Agent2",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Nuit"], "avoid": ["Jour", "CDP"]},
            "vacations": []
        },
        {
            "name": "Agent3",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Nuit"], "avoid": []},
            "vacations": []
        },
        {
            "name": "Agent4",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour", "CDP"], "avoid": ["Nuit"]},
        },
        {
            "name": "Agent5",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour", "CDP"], "avoid": ["Nuit"]},
        },
        {
            "name": "Agent6",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Nuit"], "avoid": []},
        },
        {
            "name": "Agent7",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
        },
        {
            "name": "Agent8",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
        },
    ]
    vacations = ["Jour", "Nuit", "CDP"]
    week_schedule = [
        "Sam. 04-01",
        "Dim. 05-01",
        "Lun. 06-01",
        "Mar. 07-01",
        "Mer. 08-01",
        "Jeu. 09-01",
        "Ven. 10-01",
        "Sam. 11-01",
        "Dim. 12-01",
    ]
    dayOff = ["01-01-2025"]
    previous_week_schedule = []
    
    return agents, vacations, week_schedule, dayOff, previous_week_schedule


def test_generate_planning_valid_data(setup_correct_data):
    """
    Test the generate_planning function with valid data.

    This test ensures that the generate_planning function returns a dictionary
    containing the expected agents when provided with correct input data.

    Args:
        setup_correct_data (tuple): A tuple containing the following elements:
            - agents (list): A list of agent names.
            - vacations (list): A list of vacation periods.
            - week_schedule (list): A list representing the weekly schedule.
            - dayOff (list): A list of days off.
            - previous_week_schedule (list): A list representing the previous week's schedule.

    Asserts:
        - The result is an instance of a dictionary.
        - The result contains the keys "Agent1", "Agent2", "Agent3", "Agent4",
          "Agent5", and "Agent6".
    """

    agents, vacations, week_schedule, dayOff, previous_week_schedule = (
        setup_correct_data
    )
    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff,
        previous_week_schedule,
        initial_shifts={},
    )
    assert isinstance(result, dict)
    assert "Agent1" in result
    assert "Agent2" in result
    assert "Agent3" in result
    assert "Agent4" in result
    assert "Agent5" in result
    assert "Agent6" in result


def test_generate_planning_valid_data_with_initial_shifts(setup_correct_data):
    """
    Test the generate_planning function with valid data and initial shifts.

    This test ensures that the generate_planning function correctly incorporates
    initial shifts into the generated planning. It verifies that the resulting
    planning includes the specified initial shifts for the agents.

    Args:
        setup_correct_data (tuple): A tuple containing the following elements:
            - agents (list): A list of agent names.
            - vacations (list): A list of vacation periods.
            - week_schedule (list): A list representing the weekly schedule.
            - dayOff (list): A list of days off.
            - previous_week_schedule (list): A list representing the previous week's schedule.

    Asserts:
        The result contains the keys "Agent1" and "Agent2".
    """
    agents, vacations, week_schedule, dayOff, previous_week_schedule = (
        setup_correct_data
    )
    initial_shifts = {
        "Agent1": [("Dim. 31-12", "Jour")],
        "Agent2": [("Dim. 31-12", "Nuit")],
    }

    result = generate_planning(
        agents, vacations, week_schedule, dayOff, previous_week_schedule, initial_shifts
    )
    assert "Agent1" in result
    assert "Agent2" in result


def test_generate_planning_invalid_data(setup_incorrect_data):
    """
    Test the generate_planning function with invalid data.

    This test ensures that the generate_planning function handles invalid input data correctly.
    It verifies that the function returns a dictionary and contains an "info" key in the result.

    Args:
        setup_incorrect_data (tuple): A fixture that provides incorrect data for agents, vacations, week_schedule, and dayOff.

    Asserts:
        The result is an instance of a dictionary.
        The result contains an "info" key.
    """

    agents, vacations, week_schedule, dayOff = setup_incorrect_data
    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff,
        previous_week_schedule=[],
        initial_shifts={},
    )
    assert isinstance(result, dict)
    assert "info" in result


def test_generate_planning_valid_dataless(setup_correct_dataless):
    """
    Test the generate_planning function with valid dataless input.

    This test ensures that the generate_planning function returns a dictionary
    when provided with valid input data that does not contain any specific data
    (details are abstracted by the setup_correct_dataless fixture).

    Args:
        setup_correct_dataless (tuple): A fixture that provides the necessary
        input data for the test, including agents, vacations, week_schedule,
        and dayOff.

    Asserts:
        The result of the generate_planning function is a dictionary.
        The result contains the key "info".
    """

    agents, vacations, week_schedule, dayOff = setup_correct_dataless
    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff,
        previous_week_schedule=[],
        initial_shifts={},
    )
    assert isinstance(result, dict)
    assert "info" in result


def test_agent_unavailability(setup_correct_data):
    """
    Test the unavailability of agents on specific dates and shifts.

    This test ensures that the generated planning does not assign any shifts
    (day or night) to agents on their specified unavailable dates.

    Args:
        setup_correct_data (tuple): A tuple containing the following elements:
            - agents (list): A list of agent names.
            - vacations (list): A list of vacation periods.
            - week_schedule (list): A list representing the weekly schedule.
            - dayOff (list): A list of days off.
            - previous_week_schedule (list): A list representing the previous week's schedule.

    Asserts:
        The test asserts that for each agent, the specified unavailable dates
        and shifts are not present in the generated planning result.
    """

    agents, vacations, week_schedule, dayOff, previous_week_schedule = (
        setup_correct_data
    )
    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff,
        previous_week_schedule,
        initial_shifts={},
    )
    assert ("Lun. 01-01", "Jour") not in result["Agent1"]
    assert ("Lun. 01-01", "Nuit") not in result["Agent1"]
    assert ("Mer. 03-01", "Jour") not in result["Agent2"]
    assert ("Mer. 03-01", "Nuit") not in result["Agent2"]
    assert ("Ven. 05-01", "Jour") not in result["Agent3"]
    assert ("Ven. 05-01", "Nuit") not in result["Agent3"]
    assert ("Dim. 07-01", "Jour") not in result["Agent4"]
    assert ("Dim. 07-01", "Nuit") not in result["Agent4"]
    assert ("Mar. 02-01", "Jour") not in result["Agent5"]
    assert ("Mar. 02-01", "Nuit") not in result["Agent5"]
    assert ("Jeu. 04-01", "Jour") not in result["Agent6"]
    assert ("Jeu. 04-01", "Nuit") not in result["Agent6"]


def test_agent_training(setup_correct_data):
    """
    Test the agent training constraints in the generated planning.

    This test ensures that agents are not scheduled for work on specific days
    when they are supposed to be in training.

    Args:
        setup_correct_data (tuple): A tuple containing the following elements:
            - agents (list): A list of agent names.
            - vacations (list): A list of vacation periods.
            - week_schedule (list): A list representing the weekly schedule.
            - dayOff (list): A list of days off.
            - previous_week_schedule (list): A list representing the previous week's schedule.

    Asserts:
        The test checks that the specified agents do not have any shifts (day or night)
        on the days they are supposed to be in training.
    """

    agents, vacations, week_schedule, dayOff, previous_week_schedule = (
        setup_correct_data
    )
    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff,
        previous_week_schedule,
        initial_shifts={},
    )
    assert ("Mar. 02-01", "Jour") not in result["Agent1"]
    assert ("Mar. 02-01", "Nuit") not in result["Agent1"]
    assert ("Jeu. 04-01", "Jour") not in result["Agent2"]
    assert ("Jeu. 04-01", "Nuit") not in result["Agent2"]
    assert ("Sam. 06-01", "Jour") not in result["Agent3"]
    assert ("Sam. 06-01", "Nuit") not in result["Agent3"]
    assert ("Lun. 01-01", "Jour") not in result["Agent4"]
    assert ("Lun. 01-01", "Nuit") not in result["Agent4"]
    assert ("Mer. 03-01", "Jour") not in result["Agent5"]
    assert ("Mer. 03-01", "Nuit") not in result["Agent5"]
    assert ("Ven. 05-01", "Jour") not in result["Agent6"]
    assert ("Ven. 05-01", "Nuit") not in result["Agent6"]


def test_generate_planning_paid_leave_hours_balancing_regression():
    """
    Regression test: paid leave hours must be included in balancing with worked hours.

    With a strong paid-leave asymmetry, the solver should still find a solution when
    worked shifts can compensate the global balance.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [{"start": "06-01-2025", "end": "06-01-2025"}],
        },
        {
            "name": "Agent2",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [],
        },
    ]
    vacations = ["Jour"]
    week_schedule = [
        "Lun. 06-01",
        "Mar. 07-01",
        "Mer. 08-01",
    ]

    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={},
        runtime_config={
            "vacation_durations": {"Jour": 12, "Conge": 7},
            "staffing_requirements": {"Jour": 1},
            "holidays": [],
            "solver": {
                "max_time_seconds": 30,
                "relative_gap_limit": 0.1,
                "num_search_workers": 0,
                "global_max_gap": 240,
                "period_max_gap": 240,
                "optimize_period_balance": False,
                "period_balance_weight": 2,
                "min_free_weekends_per_horizon": 0,
            },
        },
    )

    assert isinstance(result, dict)
    assert "info" not in result


def test_generate_planning_allows_agent_with_full_period_leave_to_have_no_shift():
    """
    Agents fully blocked by leave should not make the model infeasible merely
    because they receive no worked assignment on the generated period.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [{"start": "05-01-2026", "end": "09-01-2026"}],
            "restriction": [],
            "exclusion": [],
        },
        {
            "name": "Agent2",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [],
            "restriction": [],
            "exclusion": [],
        },
    ]
    vacations = ["Jour"]
    week_schedule = [
        "Lun. 05-01",
        "Mar. 06-01",
        "Mer. 07-01",
        "Jeu. 08-01",
        "Ven. 09-01",
    ]

    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={},
        planning_start_date="2026-01-05",
        runtime_config={
            "vacation_durations": {"Jour": 12, "Conge": 7},
            "staffing_requirements": {"Jour": 1},
            "holidays": [],
            "solver": {
                "max_time_seconds": 30,
                "relative_gap_limit": 0.1,
                "num_search_workers": 0,
                "global_max_gap": 600,
                "period_max_gap": 600,
                "max_weekly_hours": 60,
                "optimize_period_balance": False,
                "period_balance_weight": 2,
                "min_free_weekends_per_horizon": 0,
            },
        },
    )

    assert "info" not in result
    assert result["Agent1"] == []
    assert len(result["Agent2"]) == len(week_schedule)


def test_generate_planning_ignores_leave_periods_from_other_years():
    """
    Regression test: leave periods from another year must not block a target planning year.

    With exactly three agents and three shifts per day, blocking one agent on a day
    makes the model infeasible. A 2025 leave must not affect a 2026 planning.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour", "Nuit", "CDP"], "avoid": []},
            "vacations": [{"start": "01-04-2025", "end": "03-04-2025"}],
            "restriction": [],
            "exclusion": [],
        },
        {
            "name": "Agent2",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour", "Nuit", "CDP"], "avoid": []},
            "vacations": [],
            "restriction": [],
            "exclusion": [],
        },
        {
            "name": "Agent3",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour", "Nuit", "CDP"], "avoid": []},
            "vacations": [],
            "restriction": [],
            "exclusion": [],
        },
    ]
    vacations = ["Jour", "Nuit", "CDP"]
    week_schedule = ["Mar. 01-04", "Mer. 02-04", "Jeu. 03-04"]

    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={},
        planning_start_date="2026-04-01",
    )

    assert isinstance(result, dict)
    assert "info" not in result


def test_monday_leave_blocks_previous_weekend_with_french_day_labels():
    """
    Regression test: leave starting on Monday must block the preceding Saturday/Sunday.

    The weekend labels must use the same French format as week_schedule; otherwise
    the constraint silently misses the generated days.
    """

    agents = [
        {
            "name": "Agent1",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [{"start": "06-01-2025", "end": "10-01-2025"}],
            "restriction": [],
            "exclusion": [],
        },
        {
            "name": "Agent2",
            "unavailable": [],
            "training": [],
            "preferences": {"preferred": ["Jour"], "avoid": []},
            "vacations": [],
            "restriction": [],
            "exclusion": [],
        },
    ]
    vacations = ["Jour"]
    week_schedule = [
        "Sam. 04-01",
        "Dim. 05-01",
        "Lun. 06-01",
    ]

    result = generate_planning(
        agents,
        vacations,
        week_schedule,
        dayOff={},
        previous_week_schedule=[],
        initial_shifts={
            "Agent1": [
                ("Sam. 04-01", "Jour"),
                ("Dim. 05-01", "Jour"),
            ]
        },
        planning_start_date="2025-01-04",
        runtime_config={
            "vacation_durations": {"Jour": 12, "Conge": 7},
            "staffing_requirements": {"Jour": 1},
            "holidays": [],
            "solver": {
                "max_time_seconds": 30,
                "relative_gap_limit": 0.1,
                "num_search_workers": 0,
                "global_max_gap": 600,
                "period_max_gap": 600,
                "max_weekly_hours": 60,
                "optimize_period_balance": False,
                "period_balance_weight": 2,
                "min_free_weekends_per_horizon": 0,
            },
        },
    )

    assert result == {"info": "No solution found."}


def test_weekly_hours_limit_counts_night_shifts_with_default_cap():
    """
    Regression test: weekly hour cap must count night shifts, not only day/CDP.

    Two day shifts and two night shifts at 12h each exceed the default 44h cap,
    even though day-only hours and night-only count are independently valid.
    """

    status = _solve_forced_weekly_shifts(max_weekly_hours=440)

    assert status == cp_model.INFEASIBLE


@pytest.mark.parametrize(
    "duration_key",
    ["external_assignment_types_durations", "restriction_types_durations"],
)
def test_external_assignment_blocks_local_coverage_assignment(duration_key):
    model = cp_model.CpModel()
    day = "Lun. 01-06"
    agents = [
        {
            "name": "Restricted",
            "external_assignments": [
                {"date": "01-06-2026", "type": "HorsSite"}
            ],
        },
        {"name": "Available"},
    ]
    planning = {
        (agent["name"], day, "Jour"): model.NewBoolVar(
            f"planning_{agent['name']}_{day}_Jour"
        )
        for agent in agents
    }
    ctx = SimpleNamespace(
        agents=agents,
        config={duration_key: {"HorsSite": 10.5}},
        week_schedule=[day],
        previous_week_schedule=[],
        day_dates={day: datetime(2026, 6, 1)},
        assignable_vacations=["Jour"],
        planning=planning,
        external_assignment_hours_by_day={},
        model=model,
    )
    model.Add(sum(planning.values()) == 1)

    block_external_assignments(ctx)
    solver = cp_model.CpSolver()

    assert solver.Solve(model) == cp_model.OPTIMAL
    assert solver.Value(planning[("Restricted", day, "Jour")]) == 0
    assert solver.Value(planning[("Available", day, "Jour")]) == 1
    assert ctx.external_assignment_hours_by_day[("Restricted", day)] == 105


def test_weekly_hours_limit_uses_configured_cap():
    """
    The same 48h worked week becomes feasible when solver.max_weekly_hours is 48.
    """

    status = _solve_forced_weekly_shifts(max_weekly_hours=480)

    assert status in [cp_model.OPTIMAL, cp_model.FEASIBLE]


def test_weekly_hours_limit_allows_three_full_shifts_and_one_half_shift_at_42h():
    status = _solve_forced_weekly_shifts(
        max_weekly_hours=420,
        shift_durations={"Jour": 120, "Demi": 60},
        forced_shifts={
            ("Lun. 01-06", "Jour"),
            ("Mar. 02-06", "Jour"),
            ("Mer. 03-06", "Jour"),
            ("Jeu. 04-06", "Demi"),
        },
    )

    assert status in [cp_model.OPTIMAL, cp_model.FEASIBLE]


def test_rolling_5_day_workload_penalty_is_proportional_and_soft():
    days = [
        "Lun. 01-06",
        "Mar. 02-06",
        "Mer. 03-06",
        "Jeu. 04-06",
    ]
    status, excess = _solve_rolling_workload(
        days,
        {
            ("Lun. 01-06", "Jour"),
            ("Mar. 02-06", "Jour"),
            ("Mer. 03-06", "Jour"),
            ("Jeu. 04-06", "Demi"),
        },
        previous_day_count=3,
    )

    assert status == cp_model.OPTIMAL
    assert excess == 60


def test_rolling_5_day_workload_penalizes_three_days_gap_three_days():
    days = [
        "Lun. 01-06",
        "Mar. 02-06",
        "Mer. 03-06",
        "Jeu. 04-06",
        "Ven. 05-06",
        "Sam. 06-06",
        "Dim. 07-06",
    ]
    forced_shifts = {
        (day, "Jour") for day in days if not day.startswith("Jeu.")
    }

    status, excess = _solve_rolling_workload(days, forced_shifts)

    assert status == cp_model.OPTIMAL
    assert excess == 360


def test_rolling_5_day_workload_counts_training_but_not_leave():
    days = ["Lun. 01-06", "Mar. 02-06", "Mer. 03-06"]
    status, excess = _solve_rolling_workload(
        days,
        {("Lun. 01-06", "Jour"), ("Mar. 02-06", "Jour")},
        training_hours_by_day={("Agent1", "Mer. 03-06"): 70},
        leave_paid_hours_by_day={("Agent1", "Mer. 03-06"): 70},
    )

    assert status == cp_model.OPTIMAL
    assert excess == 0


def test_rolling_5_day_workload_counts_external_assignment_hours():
    days = ["Lun. 01-06", "Mar. 02-06", "Mer. 03-06", "Jeu. 04-06"]
    status, excess = _solve_rolling_workload(
        days,
        {
            ("Lun. 01-06", "Jour"),
            ("Mar. 02-06", "Jour"),
            ("Mer. 03-06", "Jour"),
        },
        external_assignment_hours_by_day={("Agent1", "Jeu. 04-06"): 105},
    )

    assert status == cp_model.OPTIMAL
    assert excess == 105


def test_weekly_hours_limit_counts_training_as_seven_hours():
    status = _solve_forced_weekly_shifts(
        max_weekly_hours=540,
        training_hours_by_day={("Agent1", "Ven. 05-06"): 70},
    )

    assert status == cp_model.INFEASIBLE


def test_weekly_hours_limit_counts_external_assignment_hours():
    status = _solve_forced_weekly_shifts(
        max_weekly_hours=440,
        external_assignment_hours_by_day={("Agent1", "Jeu. 04-06"): 105},
        forced_shifts={
            ("Lun. 01-06", "Jour"),
            ("Mar. 02-06", "Jour"),
            ("Mer. 03-06", "Jour"),
        },
    )

    assert status == cp_model.INFEASIBLE


def test_weekly_hours_limit_splits_sunday_overnight_shift():
    """
    Tuesday day + Friday/Saturday nights + Sunday night is 41h in the current
    week when Sunday 19:00-07:00 contributes only 5h before Monday.
    """

    status = _solve_forced_temporal_weekly_shifts(max_weekly_hours=450)

    assert status in [cp_model.OPTIMAL, cp_model.FEASIBLE]


def test_weekly_hours_limit_counts_continuity_shifts_in_same_iso_week():
    """
    Continuity shifts already worked in the same ISO week must count toward the cap.
    """

    status = _solve_forced_continuity_weekly_shifts(max_weekly_hours=480)

    assert status == cp_model.INFEASIBLE


def test_weekly_hours_limit_counts_previous_sunday_night_after_midnight():
    status = _solve_week_after_previous_sunday_night(max_weekly_hours=420)

    assert status == cp_model.INFEASIBLE


def test_weekly_hours_limit_counts_training_from_previous_schedule():
    status = _solve_forced_continuity_weekly_shifts(
        max_weekly_hours=540,
        training=["29-09-2026"],
    )

    assert status == cp_model.INFEASIBLE


def test_weekly_hours_limit_uses_configured_training_duration():
    status = _solve_forced_continuity_weekly_shifts(
        max_weekly_hours=550,
        training=["29-09-2026"],
        training_duration=80,
    )

    assert status == cp_model.INFEASIBLE


def test_day_to_night_rest_blocks_exactly_24_hours():
    days = ["Lun. 05-01", "Mar. 06-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Jour"), ("Mar. 06-01", "Nuit")},
        _rest_metadata(),
    )

    assert status == cp_model.INFEASIBLE


def test_day_to_night_rest_allows_exactly_25_hours():
    days = ["Lun. 05-01", "Mar. 06-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Jour"), ("Mar. 06-01", "Nuit")},
        _rest_metadata(night_start="20:00", night_end="08:00"),
    )

    assert status in [cp_model.OPTIMAL, cp_model.FEASIBLE]


def test_day_to_night_rest_blocks_less_than_25_hours():
    days = ["Lun. 05-01", "Mar. 06-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Jour"), ("Mar. 06-01", "Nuit")},
        _rest_metadata(night_start="18:00", night_end="06:00"),
    )

    assert status == cp_model.INFEASIBLE


def test_night_to_day_rest_blocks_only_24_hours_after_night_end():
    days = ["Lun. 05-01", "Mar. 06-01", "Mer. 07-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Nuit"), ("Mer. 07-01", "Jour")},
        _rest_metadata(),
    )

    assert status == cp_model.INFEASIBLE


def test_night_to_day_rest_allows_exactly_48_hours_after_night_end():
    days = ["Lun. 05-01", "Mar. 06-01", "Mer. 07-01", "Jeu. 08-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Nuit"), ("Jeu. 08-01", "Jour")},
        _rest_metadata(),
    )

    assert status in [cp_model.OPTIMAL, cp_model.FEASIBLE]


def test_half_night_to_day_uses_night_rest_metadata():
    days = ["Lun. 05-01", "Mar. 06-01", "Mer. 07-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Nuit debut"), ("Mer. 07-01", "Jour")},
        _rest_metadata(include_half_night=True),
    )

    assert status == cp_model.INFEASIBLE


def test_previous_week_shift_rest_blocks_current_week_assignment():
    previous_days = ["Dim. 04-01"]
    days = ["Lun. 05-01", "Mar. 06-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Dim. 04-01", "Nuit"), ("Mar. 06-01", "Jour")},
        _rest_metadata(),
        previous_days=previous_days,
    )

    assert status == cp_model.INFEASIBLE


def test_night_to_training_uses_day_shift_rest():
    days = ["Lun. 05-01", "Mar. 06-01", "Mer. 07-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Nuit")},
        _rest_metadata(),
        training=["07-01-2026"],
    )

    assert status == cp_model.INFEASIBLE


def test_night_to_training_uses_day_labels_without_planning_start_date():
    days = ["Lun. 05-01", "Mar. 06-01", "Mer. 07-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Lun. 05-01", "Nuit")},
        _rest_metadata(),
        training=["07-01-2026"],
        with_day_dates=False,
    )

    assert status == cp_model.INFEASIBLE


def test_training_to_night_blocks_exactly_twenty_four_hours_rest():
    days = ["Lun. 05-01", "Mar. 06-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Mar. 06-01", "Nuit")},
        _rest_metadata(),
        training=["05-01-2026"],
    )

    assert status == cp_model.INFEASIBLE


def test_training_to_night_allows_exactly_twenty_five_hours_rest():
    days = ["Lun. 05-01", "Mar. 06-01"]

    status = _solve_forced_rest_sequence(
        days,
        {("Mar. 06-01", "Nuit")},
        _rest_metadata(night_start="20:00", night_end="08:00"),
        training=["05-01-2026"],
    )

    assert status in [cp_model.OPTIMAL, cp_model.FEASIBLE]
    
######
# Test failed, possible bug in the generate_planning function (constraint not respected or too soft)
# Investigate the generate_planning function to find out why
# Perhaps target the weekend constraint
######
# def test_staff_leave_weekend(setup_staff_leave_weekend):
#     """
#     Checks if an agent has a period of leave starting on a Monday,
#     shifts from the previous weekend (Saturday and Sunday) are not allocated.
    
#     Args:
#         setup_staff_leave_weekend (tuple): A tuple containing the following elements:
#             - agents (list): A list of agent names.
#             - vacations_list (list): A list of vacation periods.
#             - week_schedule (list): A list representing the weekly schedule.
#             - dayOff (list): A list of days off.
#             - previous_week_schedule (list): A list representing the previous week's schedule.
            
#     Asserts:
#         The test checks that the specified agents do not have any shifts (day or night)
#         on the days they are supposed to be in training.
#     """
#     agents, vacations_list, week_schedule, dayOff, previous_week_schedule = setup_staff_leave_weekend
    
#     result = generate_planning(agents, vacations_list, week_schedule, dayOff, previous_week_schedule, initial_shifts={})
#     print(result)   # Affiche le planning généré pour test
#     # On s'attend à ce qu'aucun shift ne soit attribué pour "Agent1" les jours "Sam. 04-01" et "Dim. 05-01"
#     assert ("Sam. 04-01", "Jour") not in result["Agent1"]
#     assert ("Sam. 04-01", "Nuit") not in result["Agent1"]
#     assert ("Dim. 05-01", "Jour") not in result["Agent1"]
#     assert ("Dim. 05-01", "Nuit") not in result["Agent1"]

