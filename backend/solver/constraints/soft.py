from datetime import timedelta

from ortools.sat.python import cp_model

from ..catalog import is_night_assignment
from ..context import SolverContext
from ..registry import ConstraintRegistry
from ..utils import interval_hour_contribution_tenths, split_by_month_or_period
from .hard import _calendar_day_work_var, _is_full_calendar_month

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


def _paid_hours_total(ctx: SolverContext, agent_name: str, days):
    return cp_model.LinearExpr.Sum(
        [
            sum(
                ctx.planning[(agent_name, day, vacation)]
                * ctx.shift_durations[vacation]
                for vacation in ctx.assignable_vacations
            )
            + _leave_paid_hours(ctx, agent_name, day)
            + _training_hours(ctx, agent_name, day)
            + _external_assignment_hours(ctx, agent_name, day)
            for day in days
        ]
    )


def register(registry: ConstraintRegistry) -> None:
    """
    Registers the soft constraints for the solver.

    The registered constraints are:
    - balance_paid_hours: Balances paid hours across all agents in the week's schedule.
    - balance_paid_hours_by_period: Balances paid hours across all agents in each period of the week's schedule.
    - penalize_monthly_paid_hours_shortfall: Penalizes paid hours below the monthly target.
    - penalize_non_alternating_weekends: Favors alternating worked and free weekends.
    - penalize_weekend_monday_nights: Penalizes Saturday/Sunday/Monday night sequences.
    - reward_coworker_preferences: Scores agents assigned together.

    :param registry: The constraint registry to which the constraints are registered.
    :type registry: ConstraintRegistry
    """
    registry.register_soft(balance_paid_hours)
    registry.register_soft(balance_paid_hours_by_period)
    registry.register_soft(penalize_monthly_paid_hours_shortfall)
    registry.register_soft(penalize_non_alternating_weekends)
    registry.register_soft(penalize_rolling_5_day_workload)
    registry.register_soft(penalize_weekend_monday_nights)
    registry.register_soft(reward_coworker_preferences)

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
        paid_hours[agent_name] = _paid_hours_total(
            ctx, agent_name, ctx.week_schedule
        )

    min_hours = ctx.model.NewIntVar(0, 10000, "min_hours")
    max_hours = ctx.model.NewIntVar(0, 10000, "max_hours")

    for agent_name in paid_hours:
        ctx.model.Add(min_hours <= paid_hours[agent_name])
        ctx.model.Add(paid_hours[agent_name] <= max_hours)

    ctx.model.Add(max_hours - min_hours <= ctx.global_max_gap)


def penalize_monthly_paid_hours_shortfall(ctx: SolverContext) -> None:
    """Penalize the paid-hours deficit linearly on complete calendar months."""
    target = ctx.min_monthly_paid_hours
    if (
        ctx.monthly_paid_hours_shortfall_weight == 0
        or target == 0
        or not _is_full_calendar_month(ctx)
    ):
        ctx.monthly_paid_hours_shortfall_objective = 0
        return

    deficits = []
    for agent in _agents_in_paid_hours_balance(ctx):
        agent_name = agent["name"]
        paid_hours = _paid_hours_total(ctx, agent_name, ctx.week_schedule)
        deficit = ctx.model.NewIntVar(
            0, target, f"monthly_paid_hours_deficit_{agent_name}"
        )
        ctx.model.AddMaxEquality(deficit, [target - paid_hours, 0])
        deficits.append(deficit)

    ctx.monthly_paid_hours_shortfall_objective = cp_model.LinearExpr.Sum(
        deficits
    )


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
            period_total_hours[agent_name] = _paid_hours_total(
                ctx, agent_name, period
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


def _alternation_free_weekend_var(ctx: SolverContext, agent_name: str, sunday):
    known_dates = {day_date.date() for day_date in ctx.day_dates.values()}
    friday = sunday - timedelta(days=2)
    saturday = sunday - timedelta(days=1)
    monday = sunday + timedelta(days=1)
    if saturday.date() not in known_dates or sunday.date() not in known_dates:
        return None

    suffix = sunday.strftime("%Y_%m_%d")
    sunday_work = _calendar_day_work_var(
        ctx, agent_name, sunday, f"alternation_sunday_{suffix}"
    )
    adjacent_rests = []
    if friday.date() in known_dates:
        saturday_work = _calendar_day_work_var(
            ctx, agent_name, saturday, f"alternation_saturday_{suffix}"
        )
        adjacent_rests.append(1 - saturday_work)
    if monday.date() in known_dates:
        monday_work = _calendar_day_work_var(
            ctx, agent_name, monday, f"alternation_monday_{suffix}"
        )
        adjacent_rests.append(1 - monday_work)
    if not adjacent_rests:
        return None

    has_adjacent_rest = ctx.model.NewBoolVar(
        f"{agent_name}_alternation_adjacent_rest_{suffix}"
    )
    ctx.model.Add(has_adjacent_rest <= sum(adjacent_rests))
    for adjacent_rest in adjacent_rests:
        ctx.model.Add(has_adjacent_rest >= adjacent_rest)

    free_weekend = ctx.model.NewBoolVar(
        f"{agent_name}_alternation_free_weekend_{suffix}"
    )
    ctx.model.Add(free_weekend <= 1 - sunday_work)
    ctx.model.Add(free_weekend <= has_adjacent_rest)
    ctx.model.Add(free_weekend >= has_adjacent_rest - sunday_work)
    return free_weekend


def penalize_non_alternating_weekends(ctx: SolverContext) -> None:
    """Penalize consecutive weekends with the same worked/free state."""
    if ctx.weekend_alternation_penalty == 0 or not ctx.day_dates:
        ctx.weekend_alternation_objective = 0
        return

    current_dates = {
        ctx.day_dates[day].date()
        for day in ctx.week_schedule
        if day in ctx.day_dates
    }
    current_sundays = sorted(
        day_date
        for day_date in ctx.day_dates.values()
        if day_date.date() in current_dates and day_date.weekday() == 6
    )
    if not current_sundays:
        ctx.weekend_alternation_objective = 0
        return

    previous_days = set(ctx.previous_week_schedule)
    # An empty entry explicitly records rest; dates alone are not a supplied history.
    has_previous_schedule = any(
        not shifts or any(day in previous_days for day, _ in shifts)
        for shifts in ctx.initial_shifts.values()
    )
    previous_sundays = sorted(
        ctx.day_dates[day]
        for day in ctx.previous_week_schedule
        if has_previous_schedule
        and day in ctx.day_dates
        and ctx.day_dates[day].weekday() == 6
        and ctx.day_dates[day] < current_sundays[0]
    )
    sundays = previous_sundays[-1:] + current_sundays
    repetitions = []
    for agent in _agents_in_paid_hours_balance(ctx):
        free_weekends = [
            _alternation_free_weekend_var(ctx, agent["name"], sunday)
            for sunday in sundays
        ]
        for previous_free, current_free in zip(
            free_weekends, free_weekends[1:]
        ):
            if previous_free is None or current_free is None:
                continue
            repeated = ctx.model.NewBoolVar(
                f"{agent['name']}_weekend_repeated_{len(repetitions)}"
            )
            if agent.get("penalize_consecutive_free_weekends", True):
                changed = ctx.model.NewBoolVar(
                    f"{agent['name']}_weekend_changed_{len(repetitions)}"
                )
                ctx.model.AddAbsEquality(changed, current_free - previous_free)
                ctx.model.Add(repeated + changed == 1)
            else:
                ctx.model.AddMaxEquality(
                    repeated, [1 - previous_free - current_free, 0]
                )
            repetitions.append(repeated)

    ctx.weekend_alternation_objective = cp_model.LinearExpr.Sum(repetitions)
