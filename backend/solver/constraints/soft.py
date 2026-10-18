from datetime import timedelta

from ortools.sat.python import cp_model

from ..catalog import is_night_assignment
from ..context import SolverContext
from ..registry import ConstraintRegistry
from ..utils import interval_hour_contribution_tenths, split_by_month_or_period
from .hard import (
    _calendar_day_work_var,
    _weekend_pairs,
    _weekend_work_sum,
)

def _agents_in_paid_hours_balance(ctx: SolverContext) -> list[dict]:
    """Return agents participating in paid-hours balance constraints."""
    return [agent for agent in ctx.agents if agent.get("include_in_balance", True)]


def _leave_paid_hours(ctx: SolverContext, agent_name: str, day: str) -> int:
    return ctx.leave_paid_hours_by_day.get((agent_name, day), 0)


def _training_hours(ctx: SolverContext, agent_name: str, day: str) -> int:
    return getattr(ctx, "training_hours_by_day", {}).get((agent_name, day), 0)


def _external_assignment_hours(ctx: SolverContext, agent_name: str, day: str) -> int:
    return getattr(ctx, "external_assignment_hours_by_day", {}).get(
        (agent_name, day), 0
    )


def register(registry: ConstraintRegistry) -> None:
    """
    Registers the soft constraints for the solver.

    The registered constraints are:
    - balance_paid_hours: Balances paid hours across all agents in the week's schedule.
    - balance_paid_hours_by_period: Balances paid hours across all agents in each period of the week's schedule.
    - balance_full_weekends: Balances full weekends across all agents in the week's schedule.
    - penalize_split_weekends: Penalizes civil weekends worked on only one day.
    - penalize_weekend_monday_nights: Penalizes Saturday/Sunday/Monday night sequences.
    - reward_coworker_preferences: Scores agents assigned together.

    :param registry: The constraint registry to which the constraints are registered.
    :type registry: ConstraintRegistry
    """
    registry.register_soft(balance_paid_hours)
    registry.register_soft(balance_paid_hours_by_period)
    registry.register_soft(balance_full_weekends)
    registry.register_soft(penalize_split_weekends)
    registry.register_soft(penalize_rolling_5_day_workload)
    registry.register_soft(penalize_weekend_monday_nights)
    registry.register_soft(reward_coworker_preferences)


def penalize_split_weekends(ctx: SolverContext) -> None:
    """Penalize civil weekends with work on only Saturday or only Sunday."""
    split_terms = []
    for saturday, sunday in _weekend_pairs(ctx):
        saturday_date = ctx.day_dates.get(saturday)
        sunday_date = ctx.day_dates.get(sunday)
        if saturday_date is None or sunday_date is None:
            continue
        for agent in ctx.agents:
            agent_name = agent["name"]
            saturday_work = _calendar_day_work_var(
                ctx, agent_name, saturday_date, f"split_saturday_{saturday}"
            )
            sunday_work = _calendar_day_work_var(
                ctx, agent_name, sunday_date, f"split_sunday_{sunday}"
            )
            split = ctx.model.NewBoolVar(
                f"{agent_name}_split_weekend_{saturday}_{sunday}"
            )
            ctx.model.AddAbsEquality(split, saturday_work - sunday_work)
            split_terms.append(split)

    ctx.split_weekend_objective = cp_model.LinearExpr.Sum(split_terms)


def penalize_rolling_5_day_workload(ctx: SolverContext) -> None:
    """Penalize worked hours above the preferred total in any five-day window."""
    day_dates = getattr(ctx, "day_dates", {}) or {}
    if not day_dates:
        ctx.rolling_5_day_excess_hours_objective = 0
        return

    all_days = list(
        dict.fromkeys(
            getattr(ctx, "previous_week_schedule", []) + ctx.week_schedule
        )
    )
    excess_terms = []
    for agent in ctx.agents:
        agent_name = agent["name"]
        for end_day in ctx.week_schedule:
            if end_day not in day_dates:
                continue
            interval_end = day_dates[end_day].replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            interval_start = interval_end - timedelta(days=5)
            days_to_count = [
                day
                for day in all_days
                if day in day_dates
                and interval_start.date() - timedelta(days=1)
                <= day_dates[day].date()
                < interval_end.date()
            ]
            total_hours = sum(
                sum(
                    ctx.planning[(agent_name, day, assignment)]
                    * interval_hour_contribution_tenths(
                        day_dates[day],
                        ctx.assignment_metadata.get(assignment),
                        ctx.shift_durations[assignment],
                        interval_start,
                        interval_end,
                    )
                    for assignment in ctx.assignable_vacations
                )
                + (
                    _training_hours(ctx, agent_name, day)
                    if interval_start.date()
                    <= day_dates[day].date()
                    < interval_end.date()
                    else 0
                )
                + (
                    _external_assignment_hours(ctx, agent_name, day)
                    if interval_start.date()
                    <= day_dates[day].date()
                    < interval_end.date()
                    else 0
                )
                for day in days_to_count
            )
            excess = ctx.model.NewIntVar(
                0, 10000, f"rolling_5_day_excess_{agent_name}_{end_day}"
            )
            ctx.model.AddMaxEquality(
                excess,
                [total_hours - ctx.preferred_max_hours_per_rolling_5_days, 0],
            )
            excess_terms.append(excess)

    ctx.rolling_5_day_excess_hours_objective = cp_model.LinearExpr.Sum(excess_terms)


def _coworker_pair_score(agent: dict, coworker: dict) -> int:
    agent_score = agent.get("preferences", {}).get("coworkers", {}).get(
        coworker["name"], 0
    )
    coworker_score = coworker.get("preferences", {}).get("coworkers", {}).get(
        agent["name"], 0
    )
    positive_score = (
        agent_score + coworker_score
        if agent_score > 0 and coworker_score > 0
        else 0
    )
    return positive_score + min(agent_score, 0) + min(coworker_score, 0)


def reward_coworker_preferences(ctx: SolverContext) -> None:
    """Reward or penalize agents sharing the same assignment on the same day."""
    if ctx.coworker_preference_weight == 0:
        ctx.coworker_preference_objective = 0
        return

    terms = []
    for agent_index, agent in enumerate(ctx.agents):
        for coworker in ctx.agents[agent_index + 1 :]:
            score = _coworker_pair_score(agent, coworker)
            if score == 0:
                continue
            for day in ctx.week_schedule:
                for vacation in ctx.assignable_vacations:
                    together = ctx.model.NewBoolVar(
                        f"coworkers_{agent['name']}_{coworker['name']}_{day}_{vacation}"
                    )
                    agent_assignment = ctx.planning[(agent["name"], day, vacation)]
                    coworker_assignment = ctx.planning[
                        (coworker["name"], day, vacation)
                    ]
                    ctx.model.Add(together <= agent_assignment)
                    ctx.model.Add(together <= coworker_assignment)
                    ctx.model.Add(together >= agent_assignment + coworker_assignment - 1)
                    terms.append(together * score)

    ctx.coworker_preference_objective = cp_model.LinearExpr.Sum(terms)


def penalize_weekend_monday_nights(ctx: SolverContext) -> None:
    """Build the objective term for Saturday/Sunday/Monday night sequences."""
    night_assignments = [
        assignment
        for assignment in ctx.assignable_vacations
        if is_night_assignment(ctx, assignment)
    ]
    if not night_assignments or ctx.weekend_monday_night_penalty == 0:
        ctx.weekend_monday_night_objective = 0
        return

    sequence_terms = []
    for agent in ctx.agents:
        agent_name = agent["name"]
        for day_idx, saturday in enumerate(ctx.week_schedule[:-2]):
            sunday = ctx.week_schedule[day_idx + 1]
            monday = ctx.week_schedule[day_idx + 2]
            if not (
                saturday.startswith("Sam")
                and sunday.startswith("Dim")
                and monday.startswith("Lun")
            ):
                continue

            night_by_day = [
                sum(
                    ctx.planning[(agent_name, day, assignment)]
                    for assignment in night_assignments
                )
                for day in (saturday, sunday, monday)
            ]
            sequence = ctx.model.NewBoolVar(
                f"{agent_name}_weekend_monday_nights_{saturday}_{sunday}_{monday}"
            )
            for night_sum in night_by_day:
                ctx.model.Add(sequence <= night_sum)
            ctx.model.Add(sequence >= sum(night_by_day) - 2)
            sequence_terms.append(sequence)

    ctx.weekend_monday_night_objective = cp_model.LinearExpr.Sum(sequence_terms)


def balance_paid_hours(ctx: SolverContext) -> None:
    """
    Balances paid hours across all agents in the week's schedule.

    This constraint ensures that the difference between the maximum and minimum paid hours
    across all agents is less than or equal to the global maximum gap.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    balanced_agents = _agents_in_paid_hours_balance(ctx)
    if len(balanced_agents) < 2:
        return

    paid_hours = {}
    for agent in balanced_agents:
        agent_name = agent["name"]
        paid_hours[agent_name] = cp_model.LinearExpr.Sum(
            list(
                sum(
                    ctx.planning[(agent_name, day, vacation)] * ctx.shift_durations[vacation]
                    for vacation in ctx.assignable_vacations
                )
                + _leave_paid_hours(ctx, agent_name, day)
                + _training_hours(ctx, agent_name, day)
                + _external_assignment_hours(ctx, agent_name, day)
                for day in ctx.week_schedule
            )
        )

    min_hours = ctx.model.NewIntVar(0, 10000, "min_hours")
    max_hours = ctx.model.NewIntVar(0, 10000, "max_hours")

    for agent_name in paid_hours:
        ctx.model.Add(min_hours <= paid_hours[agent_name])
        ctx.model.Add(paid_hours[agent_name] <= max_hours)

    ctx.model.Add(max_hours - min_hours <= ctx.global_max_gap)


def balance_paid_hours_by_period(ctx: SolverContext) -> None:
    """
    Balances paid hours across different periods of the week's schedule.

    This constraint is applied by splitting the week's schedule into periods (either months or periods).
    For each period, it ensures that the difference between the maximum and minimum paid hours
    across all agents is less than or equal to the period's maximum gap.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    balanced_agents = _agents_in_paid_hours_balance(ctx)
    if len(balanced_agents) < 2:
        ctx.period_balancing_objective = 0
        return

    periods = split_by_month_or_period(ctx.week_schedule)

    period_balancing_terms = []
    for period_idx, period in enumerate(periods):
        period_total_hours = {}
        for agent in balanced_agents:
            agent_name = agent["name"]
            period_total_hours[agent_name] = cp_model.LinearExpr.Sum(
                list(
                    sum(
                        ctx.planning[(agent_name, day, vacation)] * ctx.shift_durations[vacation]
                        for vacation in ctx.assignable_vacations
                    )
                    + _leave_paid_hours(ctx, agent_name, day)
                    + _training_hours(ctx, agent_name, day)
                    + _external_assignment_hours(ctx, agent_name, day)
                    for day in period
                )
            )

        min_period_hours = ctx.model.NewIntVar(0, 100000, f"min_hours_period_{period_idx}")
        max_period_hours = ctx.model.NewIntVar(0, 100000, f"max_hours_period_{period_idx}")
        for agent in balanced_agents:
            agent_name = agent["name"]
            ctx.model.Add(min_period_hours <= period_total_hours[agent_name])
            ctx.model.Add(period_total_hours[agent_name] <= max_period_hours)

        period_gap = ctx.model.NewIntVar(0, 100000, f"period_gap_{period_idx}")
        ctx.model.Add(period_gap == max_period_hours - min_period_hours)
        ctx.model.Add(period_gap <= ctx.period_max_gap)
        period_balancing_terms.append(period_gap)

    ctx.period_balancing_objective = cp_model.LinearExpr.Sum(period_balancing_terms)


def balance_full_weekends(ctx: SolverContext) -> None:
    """
    Balances worked weekends among agents.

    A weekend is worked when an assignment overlaps any part of Saturday or Sunday.

    For each agent, adds a integer variable to count the number of weekends the agent
    works. Adds constraints to ensure that the variable is equal to the sum of the
    boolean variables representing the agent's work on each weekend.

    Adds a minimization objective to minimize the difference between the maximum and
    minimum number of weekends worked by all agents. Adds a quadratic objective to
    minimize the squared difference between the number of weekends worked by each agent
    and the target number of weekends per agent.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    weekend_pairs = _weekend_pairs(ctx)
    total_weekends = len(weekend_pairs)
    target_weekends_per_agent = total_weekends // len(ctx.agents)

    weekends_worked = {}
    for agent in ctx.agents:
        agent_name = agent["name"]
        weekends_worked[agent_name] = ctx.model.NewIntVar(
            0, total_weekends, f"weekends_worked_{agent_name}"
        )

        weekend_count = []
        for saturday, sunday in weekend_pairs:
            works_weekend = ctx.model.NewBoolVar(
                f"{agent_name}_works_weekend_{saturday}_{sunday}"
            )
            weekend_work = _weekend_work_sum(ctx, agent_name, saturday, sunday)
            ctx.model.Add(weekend_work > 0).OnlyEnforceIf(works_weekend)
            ctx.model.Add(weekend_work == 0).OnlyEnforceIf(works_weekend.Not())
            weekend_count.append(works_weekend)

        ctx.model.Add(weekends_worked[agent_name] == sum(weekend_count))

    weekend_balancing_terms = []
    for agent in ctx.agents:
        agent_name = agent["name"]
        difference = ctx.model.NewIntVar(
            -2 * total_weekends, 2 * total_weekends, f"difference_weekends_{agent_name}"
        )
        squared_difference = ctx.model.NewIntVar(
            0, (total_weekends * 2) ** 2, f"squared_difference_weekends_{agent_name}"
        )

        ctx.model.Add(difference == weekends_worked[agent_name] - target_weekends_per_agent)
        ctx.model.AddMultiplicationEquality(squared_difference, [difference, difference])
        weekend_balancing_terms.append(squared_difference)

    ctx.weekend_balancing_objective = cp_model.LinearExpr.Sum(weekend_balancing_terms)
