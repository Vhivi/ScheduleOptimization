from collections import defaultdict
from datetime import datetime, timedelta

from ..catalog import (
    assignment_matches_choice,
    assignment_parent,
    is_half_assignment,
    is_night_assignment,
    requires_next_day_rest,
)
from ..context import SolverContext
from ..registry import ConstraintRegistry
from ..utils import (
    datetime_interval,
    day_token,
    external_assignment_type_durations,
    find_training_leave_overlap,
    violates_day_night_rest,
)

DAY_SHIFT = "Jour"
NIGHT_SHIFT = "Nuit"
CDP_SHIFT = "CDP"
FRENCH_WEEKDAY_ABBREVIATIONS = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]
DEFAULT_SHIFT_TIMES = {
    DAY_SHIFT: ("07:00", "19:00"),
    NIGHT_SHIFT: ("19:00", "07:00"),
}


def _has_shift(ctx: SolverContext, shift_name: str) -> bool:
    """
    Checks if the given shift name is in the list of vacations.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    :param shift_name: The name of the shift to check.
    :type shift_name: str
    :return: True if the shift name is in the list of vacations, False otherwise.
    :rtype: bool
    """
    return shift_name in ctx.vacations


def _format_day_label(day_date: datetime) -> str:
    """Formats a day label."""
    day_name = FRENCH_WEEKDAY_ABBREVIATIONS[day_date.weekday()]
    return f"{day_name}. {day_date.strftime('%d-%m')}"


def register(registry: ConstraintRegistry) -> None:
    """
    Registers all the hard constraints to the given registry.

    The hard constraints are:
    - Apply initial shifts
    - Limit one shift per day
    - Cover daily shifts
    - Enforce full Saturday/Sunday composition
    - Avoid day after night
    - Limit CDP per week (historical hard business exception)
    - Block unavailable days
    - Block training days
    - Block leave and compute paid hours
    - Block night before unavailable
    - Block exclusion days
    - Apply permanent agent restrictions
    - Block external-site assignments
    - Enforce the monthly minimum of qualifying Sundays
    """
    registry.register_hard(apply_initial_shifts)
    registry.register_hard(limit_one_shift_per_day)
    registry.register_hard(cover_daily_shifts)
    registry.register_hard(enforce_full_weekend_composition)
    registry.register_hard(avoid_day_after_night)
    registry.register_hard(limit_cdp_per_week)
    registry.register_hard(block_unavailable_days)
    registry.register_hard(block_training_days)
    registry.register_hard(block_leave_and_compute_paid_hours)
    registry.register_hard(block_night_before_unavailable)
    registry.register_hard(block_exclusion_days)
    registry.register_hard(apply_agent_restrictions)
    registry.register_hard(block_external_assignments)
    registry.register_hard(enforce_min_free_weekends_per_horizon)


def apply_initial_shifts(ctx: SolverContext) -> None:
    """
    Applies the initial shifts given in the context to the model.

    The initial shifts are represented as a dictionary of agent names
    to lists of tuples, where each tuple contains a day and a vacation type.
    The function will only apply the shifts if the agent name is valid,
    the vacation type is valid, and the day is either in the previous week's
    schedule (continuity seed) or in the current optimization horizon
    (manual existing-schedule optimization).

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    valid_agents = {agent["name"] for agent in ctx.agents}
    for agent_name, shifts in ctx.initial_shifts.items():
        for day, vacation in shifts:
            if (
                agent_name in valid_agents
                and vacation in ctx.assignable_vacations
                and (day in ctx.previous_week_schedule or day in ctx.week_schedule)
            ):
                ctx.model.Add(ctx.planning[(agent_name, day, vacation)] == 1)


def limit_one_shift_per_day(ctx: SolverContext) -> None:
    """
    Limits the number of shifts per day to one.

    This constraint is applied per agent and per day in the week's schedule.
    For each agent, it ensures that the sum of all shift variables for that agent
    on that day is less than or equal to one. This prevents the agent from being
    assigned more than one shift per day.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    for agent in ctx.agents:
        agent_name = agent["name"]
        for day in ctx.week_schedule:
            ctx.model.Add(
                sum(ctx.planning[(agent_name, day, vacation)] for vacation in ctx.assignable_vacations)
                <= 1
            )


def cover_daily_shifts(ctx: SolverContext) -> None:
    """Covers all parent vacation segments with assignable full/half vacations."""
    for day in ctx.week_schedule:
        day_date = day.split(" ")[1]
        day_is_weekend = day.startswith(("Sam", "Dim"))
        day_is_holiday = day_date in ctx.holidays

        for assignment in ctx.assignable_vacations:
            parent = assignment_parent(ctx, assignment)
            if is_half_assignment(ctx, assignment) and (day_is_weekend or day_is_holiday):
                ctx.model.Add(
                    sum(ctx.planning[(agent["name"], day, assignment)] for agent in ctx.agents)
                    == 0
                )
            if parent == CDP_SHIFT and (day_is_weekend or day_is_holiday):
                ctx.model.Add(
                    sum(ctx.planning[(agent["name"], day, assignment)] for agent in ctx.agents)
                    == 0
                )

        for vacation in ctx.vacations:
            required_agents = ctx.staffing_requirements.get(vacation, 1)
            if vacation == CDP_SHIFT and (day_is_weekend or day_is_holiday):
                required_agents = 0
            for segment in ctx.coverage_segments.get(vacation, [vacation]):
                covering_assignments = ctx.segment_covering_assignments.get(
                    (vacation, segment), [vacation]
                )
                ctx.model.Add(
                    sum(
                        ctx.planning[(agent["name"], day, assignment)]
                        for agent in ctx.agents
                        for assignment in covering_assignments
                        if assignment in ctx.assignable_vacations
                    )
                    == required_agents
                )


def enforce_full_weekend_composition(ctx: SolverContext) -> None:
    """Require each agent to work both Saturday and Sunday, or neither."""
    for saturday, sunday in _weekend_pairs(ctx):
        for agent in ctx.agents:
            agent_name = agent["name"]
            saturday_work = sum(
                ctx.planning[(agent_name, saturday, assignment)]
                for assignment in ctx.assignable_vacations
            )
            sunday_work = sum(
                ctx.planning[(agent_name, sunday, assignment)]
                for assignment in ctx.assignable_vacations
            )
            ctx.model.Add(saturday_work == sunday_work)


def _weekend_pairs(ctx: SolverContext) -> list[tuple[str, str]]:
    return [
        (day, ctx.week_schedule[index + 1])
        for index, day in enumerate(ctx.week_schedule[:-1])
        if day.startswith("Sam") and ctx.week_schedule[index + 1].startswith("Dim")
    ]


def _weekend_work_sum(
    ctx: SolverContext, agent_name: str, saturday: str, sunday: str
):
    """Return assignments overlapping Saturday 00:00 through Monday 00:00."""
    ordered_days = list(dict.fromkeys(ctx.previous_week_schedule + ctx.week_schedule))
    day_dates = dict(ctx.day_dates)
    if not day_dates:
        saturday_index = ordered_days.index(saturday)
        weekend_start = datetime(2000, 1, 8)
        day_dates = {
            day: weekend_start + timedelta(days=index - saturday_index)
            for index, day in enumerate(ordered_days)
        }

    weekend_start = day_dates[saturday]
    weekend_end = day_dates[sunday] + timedelta(days=1)
    locked_previous = {tuple(shift) for shift in ctx.initial_shifts.get(agent_name, [])}
    terms = []
    for day in ordered_days:
        for assignment in ctx.assignable_vacations:
            if day not in ctx.week_schedule and (day, assignment) not in locked_previous:
                continue
            interval = _assignment_interval(ctx, day_dates, day, assignment)
            if interval and interval[0] < weekend_end and interval[1] > weekend_start:
                terms.append(ctx.planning[(agent_name, day, assignment)])
    return sum(terms)


def _is_full_calendar_month(ctx: SolverContext) -> bool:
    dates = [ctx.day_dates.get(day) for day in ctx.week_schedule]
    if not dates or any(day_date is None for day_date in dates):
        return False
    first, last = dates[0], dates[-1]
    return (
        first.day == 1
        and (first.year, first.month) == (last.year, last.month)
        and (last + timedelta(days=1)).day == 1
        and len(dates) == (last.date() - first.date()).days + 1
    )


def _agent_is_absent_on(agent: dict, day_date: datetime) -> bool:
    full_date = day_date.strftime("%d-%m-%Y")
    if full_date in (agent.get("unavailable") or []):
        return True

    for vacation in agent.get("vacations") or []:
        if not isinstance(vacation, dict):
            continue
        try:
            start = datetime.strptime(vacation["start"], "%d-%m-%Y")
            end = datetime.strptime(vacation["end"], "%d-%m-%Y")
        except (KeyError, TypeError, ValueError):
            continue
        if start.date() <= day_date.date() <= end.date():
            return True
    return False


def _calendar_day_work_sum(ctx: SolverContext, agent_name: str, day_date: datetime):
    """Return local and fixed work overlapping one civil day."""
    interval_start = day_date.replace(hour=0, minute=0, second=0, microsecond=0)
    interval_end = interval_start + timedelta(days=1)
    ordered_days = list(dict.fromkeys(ctx.previous_week_schedule + ctx.week_schedule))
    locked_previous = {tuple(shift) for shift in ctx.initial_shifts.get(agent_name, [])}
    terms = []
    fixed_work = 0

    for day in ordered_days:
        scheduled_date = ctx.day_dates.get(day)
        if scheduled_date is None:
            continue
        if interval_start.date() <= scheduled_date.date() < interval_end.date():
            fixed_work += int(
                ctx.training_hours_by_day.get((agent_name, day), 0) > 0
                or ctx.external_assignment_hours_by_day.get((agent_name, day), 0) > 0
            )
        for assignment in ctx.assignable_vacations:
            if day not in ctx.week_schedule and (day, assignment) not in locked_previous:
                continue
            interval = _assignment_interval(ctx, ctx.day_dates, day, assignment)
            if interval and interval[0] < interval_end and interval[1] > interval_start:
                terms.append(ctx.planning[(agent_name, day, assignment)])

    return sum(terms) + fixed_work


def _calendar_day_work_var(
    ctx: SolverContext, agent_name: str, day_date: datetime, suffix: str
):
    works = ctx.model.NewBoolVar(f"{agent_name}_works_{suffix}")
    work_sum = _calendar_day_work_sum(ctx, agent_name, day_date)
    ctx.model.Add(work_sum > 0).OnlyEnforceIf(works)
    ctx.model.Add(work_sum == 0).OnlyEnforceIf(works.Not())
    return works


def _regulatory_rest_var(
    ctx: SolverContext, agent: dict, day_date: datetime, suffix: str
):
    if day_date.date() not in {
        date_value.date() for date_value in ctx.day_dates.values()
    }:
        return None

    rests = ctx.model.NewBoolVar(f"{agent['name']}_rests_{suffix}")
    if _agent_is_absent_on(agent, day_date):
        ctx.model.Add(rests == 0)
        return rests

    works = _calendar_day_work_var(ctx, agent["name"], day_date, suffix)
    ctx.model.Add(rests + works == 1)
    return rests


def _qualifying_sunday_var(ctx: SolverContext, agent: dict, sunday: datetime):
    suffix = sunday.strftime("%Y_%m_%d")
    sunday_rest = _regulatory_rest_var(ctx, agent, sunday, f"sunday_{suffix}")
    adjacent_rests = [
        rest
        for rest in (
            _regulatory_rest_var(
                ctx, agent, sunday - timedelta(days=1), f"saturday_{suffix}"
            ),
            _regulatory_rest_var(
                ctx, agent, sunday + timedelta(days=1), f"monday_{suffix}"
            ),
        )
        if rest is not None
    ]
    qualifies = ctx.model.NewBoolVar(f"{agent['name']}_qualifying_sunday_{suffix}")
    if sunday_rest is None or not adjacent_rests:
        ctx.model.Add(qualifies == 0)
        return qualifies

    ctx.model.Add(qualifies <= sunday_rest)
    ctx.model.Add(qualifies <= sum(adjacent_rests))
    for adjacent_rest in adjacent_rests:
        ctx.model.Add(qualifies >= sunday_rest + adjacent_rest - 1)
    return qualifies


def enforce_min_free_weekends_per_horizon(ctx: SolverContext) -> None:
    """Require qualifying Sundays on complete calendar-month horizons."""
    min_free_weekends = max(0, int(ctx.min_free_weekends_per_horizon))
    if min_free_weekends == 0 or not _is_full_calendar_month(ctx):
        return

    sundays = [
        ctx.day_dates[day]
        for day in ctx.week_schedule
        if ctx.day_dates[day].weekday() == 6
    ]
    if len(sundays) < min_free_weekends:
        raise ValueError(
            "solver.min_free_weekends_per_horizon is infeasible for this planning horizon: "
            f"requested={min_free_weekends}, available_sundays={len(sundays)}"
        )

    for agent in ctx.agents:
        if not agent.get("include_in_balance", True):
            continue
        qualifying_sundays = [
            _qualifying_sunday_var(ctx, agent, sunday) for sunday in sundays
        ]
        ctx.model.Add(sum(qualifying_sundays) >= min_free_weekends)

def _assignment_interval(ctx: SolverContext, day_dates: dict, day: str, assignment: str):
    """Returns the start and end datetime of an assignment on a given day."""
    day_date = day_dates.get(day)
    if day_date is None:
        return None

    metadata = ctx.assignment_metadata.get(assignment)
    parent = assignment_parent(ctx, assignment)
    fallback_start, fallback_end = DEFAULT_SHIFT_TIMES.get(
        parent,
        DEFAULT_SHIFT_TIMES[NIGHT_SHIFT]
        if is_night_assignment(ctx, assignment)
        else DEFAULT_SHIFT_TIMES[DAY_SHIFT],
    )
    start_time = getattr(metadata, "start_time", None) or fallback_start
    end_time = getattr(metadata, "end_time", None) or fallback_end
    if not start_time or not end_time:
        return None

    return datetime_interval(day_date, start_time, end_time)


def avoid_day_after_night(ctx: SolverContext) -> None:
    """Enforces 25h day-to-night and 48h night-to-day rest, including training."""
    ordered_days = list(dict.fromkeys(ctx.previous_week_schedule + ctx.week_schedule))
    uses_fallback_dates = not ctx.day_dates
    day_dates = dict(ctx.day_dates) or {
            day: datetime(2000, 1, 3) + timedelta(days=index)
            for index, day in enumerate(ordered_days)
        }

    timed_assignments = [
        assignment
        for assignment in ctx.assignable_vacations
        if any(_assignment_interval(ctx, day_dates, day, assignment) for day in ctx.week_schedule)
    ]
    if not timed_assignments:
        return

    for agent in ctx.agents:
        agent_name = agent["name"]
        for previous_day in ordered_days:
            for previous_assignment in timed_assignments:
                previous_interval = _assignment_interval(
                    ctx, day_dates, previous_day, previous_assignment
                )
                if previous_interval is None:
                    continue
                previous_start, previous_end = previous_interval
                previous_is_night = is_night_assignment(ctx, previous_assignment)

                for next_day in ctx.week_schedule:
                    for next_assignment in timed_assignments:
                        next_interval = _assignment_interval(
                            ctx, day_dates, next_day, next_assignment
                        )
                        if next_interval is None:
                            continue
                        next_is_night = is_night_assignment(ctx, next_assignment)
                        if violates_day_night_rest(
                            (previous_start, previous_end),
                            previous_is_night,
                            next_interval,
                            next_is_night,
                        ):
                            ctx.model.Add(
                                ctx.planning[(agent_name, previous_day, previous_assignment)]
                                + ctx.planning[(agent_name, next_day, next_assignment)]
                                <= 1
                            )

        for training_date in agent.get("training", []):
            training_day = datetime.strptime(training_date, "%d-%m-%Y")
            if uses_fallback_dates:
                matching_day = next(
                    (day for day in ordered_days if day_token(training_date) in day),
                    None,
                )
                if matching_day is None:
                    continue
                training_day = day_dates[matching_day]
            day_metadata = ctx.assignment_metadata.get(DAY_SHIFT)
            start_time = getattr(day_metadata, "start_time", None) or DEFAULT_SHIFT_TIMES[
                DAY_SHIFT
            ][0]
            end_time = getattr(day_metadata, "end_time", None) or DEFAULT_SHIFT_TIMES[
                DAY_SHIFT
            ][1]
            training_interval = datetime_interval(training_day, start_time, end_time)
            for day in ordered_days:
                for assignment in timed_assignments:
                    if not is_night_assignment(ctx, assignment):
                        continue
                    interval = _assignment_interval(ctx, day_dates, day, assignment)
                    if interval is None:
                        continue
                    if interval[0] < training_interval[0]:
                        violates_rest = violates_day_night_rest(
                            interval, True, training_interval, False
                        )
                    else:
                        violates_rest = violates_day_night_rest(
                            training_interval, False, interval, True
                        )
                    if violates_rest:
                        ctx.model.Add(ctx.planning[(agent_name, day, assignment)] == 0)


def limit_cdp_per_week(ctx: SolverContext) -> None:
    """
    Limits the number of CDP shifts per week to two.

    CDP keeps this hard historical business exception even though the general
    workload rule is hour-based through solver.max_weekly_hours.

    This constraint is applied per agent and per week in the week's schedule.
    For each agent, it ensures that the sum of all CDP shift variables for that agent
    on that week is less than or equal to two. This prevents the agent from being
    assigned more than two CDP shifts per week.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    if not _has_shift(ctx, CDP_SHIFT):
        return

    for agent in ctx.agents:
        agent_name = agent["name"]
        for week in ctx.weeks_split:
            ctx.model.Add(sum(ctx.planning[(agent_name, day, CDP_SHIFT)] for day in week) <= 2)


def block_unavailable_days(ctx: SolverContext) -> None:
    """
    Blocks unavailable days for all agents.

    This constraint is applied per agent and per day in the week's schedule.
    For each agent, it ensures that the agent is not assigned any shift on unavailable days.
    For each unavailable day, it ensures that the sum of all shift variables for that agent
    on that day is equal to zero. This prevents the agent from being assigned any shift on unavailable days.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    for agent in ctx.agents:
        agent_name = agent["name"]
        unavailable_days = [day_token(date) for date in agent.get("unavailable", [])]
        for unavailable_day in unavailable_days:
            for day in ctx.week_schedule:
                if unavailable_day in day:
                    for vacation in ctx.assignable_vacations:
                        ctx.model.Add(ctx.planning[(agent_name, day, vacation)] == 0)


def block_training_days(ctx: SolverContext) -> None:
    """
    Blocks training days for all agents.

    This constraint is applied per agent and per day in the week's schedule.
    For each agent, it ensures that the agent is not assigned any shift on training days.
    For each training day, it ensures that the sum of all shift variables for that agent
    on that day is equal to zero. This prevents the agent from being assigned any shift on training days.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    for agent in ctx.agents:
        agent_name = agent["name"]
        training_dates = set(agent.get("training", []))
        training_days = {day_token(date) for date in training_dates}
        for day in dict.fromkeys(ctx.previous_week_schedule + ctx.week_schedule):
            day_date = ctx.day_dates.get(day)
            is_training = (
                day_date.strftime("%d-%m-%Y") in training_dates
                if day_date
                else any(training_day in day for training_day in training_days)
            )
            if is_training:
                ctx.training_hours_by_day[(agent_name, day)] = getattr(
                    ctx, "training_duration", 70
                )
                for vacation in ctx.assignable_vacations:
                    ctx.model.Add(ctx.planning[(agent_name, day, vacation)] == 0)


def block_leave_and_compute_paid_hours(ctx: SolverContext) -> None:
    """
    Blocks leave days for all agents and computes the paid hours for each leave day.

    This constraint is applied per agent and per day in the week's schedule.
    For each agent, it ensures that the agent is not assigned any shift on leave days.
    For each leave day, it ensures that the sum of all shift variables for that agent
    on that day is equal to zero. This prevents the agent from being assigned any shift on leave days.

    The paid hours for each leave day are computed by checking if the leave day is a weekday.
    If it is, the paid hours for that day are set to the conge duration.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext

    :return: None
    """
    date_format_full = "%d-%m-%Y"
    leave_paid_hours_by_day = defaultdict(int)

    for agent in ctx.agents:
        agent_name = agent["name"]
        overlap = find_training_leave_overlap(agent)
        if overlap:
            raise ValueError(
                f"{agent_name}: training and leave overlap on {overlap}."
            )
        vacations_periods = agent.get("vacations", [])
        if not isinstance(vacations_periods, list):
            continue

        for vac in vacations_periods:
            if not (isinstance(vac, dict) and "start" in vac and "end" in vac):
                continue

            vacation_start = datetime.strptime(vac["start"], date_format_full)
            vacation_end = datetime.strptime(vac["end"], date_format_full)

            for day_str in ctx.week_schedule:
                day_date = ctx.day_dates.get(day_str)
                if day_date is None:
                    day_part = day_str.split(" ")[1]
                    try:
                        day_date = datetime.strptime(
                            f"{day_part}-{vacation_start.year}", date_format_full
                        )
                    except ValueError:
                        continue

                if vacation_start <= day_date <= vacation_end:
                    for vacation in ctx.assignable_vacations:
                        ctx.model.Add(ctx.planning[(agent_name, day_str, vacation)] == 0)
                    if day_date.weekday() < 6:
                        leave_paid_hours_by_day[(agent_name, day_str)] = ctx.conge_duration

            if vacation_start.weekday() == 0:
                previous_saturday = vacation_start - timedelta(days=2)
                previous_sunday = vacation_start - timedelta(days=1)
                for weekend_day in [previous_saturday, previous_sunday]:
                    weekend_str = _format_day_label(weekend_day)
                    if (
                        weekend_str in ctx.week_schedule
                        or weekend_str in ctx.previous_week_schedule
                    ):
                        for vacation in ctx.assignable_vacations:
                            ctx.model.Add(ctx.planning[(agent_name, weekend_str, vacation)] == 0)

    ctx.leave_paid_hours_by_day = leave_paid_hours_by_day

def block_night_before_unavailable(ctx: SolverContext) -> None:
    """
    Blocks night shifts before unavailable days.

    This constraint is applied per agent and per day in the week's schedule.
    For each agent, it ensures that if the agent is unavailable on the next day,
    the agent is not assigned a night shift on the current day.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    rest_trigger_assignments = [
        assignment for assignment in ctx.assignable_vacations if requires_next_day_rest(ctx, assignment)
    ]
    if not rest_trigger_assignments:
        return

    for agent in ctx.agents:
        agent_name = agent["name"]
        unavailable_days = [day_token(date) for date in agent.get("unavailable", [])]
        for day_idx, day in enumerate(ctx.week_schedule[:-1]):
            next_day = ctx.week_schedule[day_idx + 1]
            if any(unavailable_day in next_day for unavailable_day in unavailable_days):
                for assignment in rest_trigger_assignments:
                    ctx.model.Add(ctx.planning[(agent_name, day, assignment)] == 0)


def block_exclusion_days(ctx: SolverContext) -> None:
    """
    Blocks exclusion days for all agents.

    This constraint is applied per agent and per day in the week's schedule.
    For each agent, it ensures that the agent is not assigned any shift on exclusion days.
    For each exclusion day, it ensures that the sum of all shift variables for that agent
    on that day is equal to zero. This prevents the agent from being assigned any shift on exclusion days.

    :param ctx: The solver context containing the problem data and the model.
    :type ctx: SolverContext
    """
    for agent in ctx.agents:
        agent_name = agent["name"]
        exclusion_days = [day_token(date) for date in agent.get("exclusion", [])]
        for exclusion_day in exclusion_days:
            for day_str in ctx.week_schedule:
                day_date = day_str.split(" ")[1]
                if exclusion_day == day_date:
                    for vacation in ctx.assignable_vacations:
                        ctx.model.Add(ctx.planning[(agent_name, day_str, vacation)] == 0)


def apply_agent_restrictions(ctx: SolverContext) -> None:
    """Block vacation types permanently forbidden for an agent."""
    for agent in ctx.agents:
        agent_name = agent["name"]
        restricted_vacations = set(agent.get("restriction", []))
        for day in ctx.week_schedule:
            for assignment in ctx.assignable_vacations:
                if assignment_matches_choice(ctx, assignment, restricted_vacations):
                    ctx.model.Add(ctx.planning[(agent_name, day, assignment)] == 0)


def block_external_assignments(ctx: SolverContext) -> None:
    """Block local work and record hours for dated external-site assignments."""
    assignment_durations = external_assignment_type_durations(ctx.config)
    scheduled_days = list(
        dict.fromkeys(ctx.previous_week_schedule + ctx.week_schedule)
    )

    for agent in ctx.agents:
        agent_name = agent["name"]
        dated_assignments = {
            assignment.get("date"): assignment.get("type")
            for assignment in agent.get("external_assignments", [])
            if isinstance(assignment, dict)
        }
        for day in scheduled_days:
            day_date = ctx.day_dates.get(day)
            full_date = day_date.strftime("%d-%m-%Y") if day_date else None
            if full_date is None:
                full_date = next(
                    (
                        date_value
                        for date_value in dated_assignments
                        if date_value and day_token(date_value) in day
                    ),
                    None,
                )
            assignment_type = dated_assignments.get(full_date)
            if assignment_type is None:
                continue
            if assignment_type not in assignment_durations:
                raise ValueError(f"Unknown external assignment type: {assignment_type}")

            ctx.external_assignment_hours_by_day[(agent_name, day)] = int(
                round(float(assignment_durations[assignment_type]) * 10)
            )
            for assignment in ctx.assignable_vacations:
                ctx.model.Add(ctx.planning[(agent_name, day, assignment)] == 0)
