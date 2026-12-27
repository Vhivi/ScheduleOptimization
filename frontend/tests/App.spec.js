import { shallowMount } from '@vue/test-utils';
import App from '../src/App.vue';
import { apiPost } from '../src/apiClient';

jest.mock('../src/apiClient', () => ({
  apiGet: jest.fn(() => Promise.resolve({
    data: {
      agents: [],
      vacations: ['Jour', 'Nuit'],
      vacation_durations: {
        Jour: 12,
        Nuit: 12,
        Conge: 7,
      },
      staffing_requirements: {
        Jour: 1,
        Nuit: 1,
      },
      holidays: [],
      solver: {},
      half_vacations: {},
      vacation_colors: {},
    },
  })),
  apiPost: jest.fn(),
  apiPut: jest.fn(),
  normalizeApiError: jest.fn((error, fallback) => fallback),
}));

describe('App.vue', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('renders modified existing assignments with labels', async () => {
    const wrapper = shallowMount(App, {
      global: {
        stubs: {
          PlanningTable: true,
        },
      },
    });

    await Promise.resolve();
    await wrapper.vm.$nextTick();

    await wrapper.setData({
      activeMode: 'planning',
      generationMode: 'existing',
      assignmentLabels: {
        'Jour matin': 'J matin',
      },
      optimizationModifiedAssignments: [
        {
          agent: 'Agent1',
          date: '2026-01-05',
          initial_value: 'Jour matin',
          final_value: 'Nuit',
          change_type: 'changed_to_full',
        },
      ],
    });

    const text = wrapper.text();
    expect(text).toContain('Agent1');
    expect(text).toContain('J matin');
    expect(text).toContain('Nuit');
    expect(text).toContain('2026-01-05');
  });

  it('renders half-vacation config only for splittable vacations', async () => {
    const wrapper = shallowMount(App, {
      global: {
        stubs: {
          PlanningTable: true,
        },
      },
    });

    await Promise.resolve();
    await wrapper.vm.$nextTick();

    await wrapper.setData({
      activeMode: 'config',
      configData: {
        agents: [],
        vacations: ['Jour', 'CDP'],
        vacation_durations: {
          Jour: 12,
          CDP: 5.5,
          Conge: 7,
        },
        staffing_requirements: {
          Jour: 1,
          CDP: 1,
        },
        holidays: [],
        solver: {},
        half_vacations: {},
        vacation_colors: {},
      },
    });

    expect(wrapper.findAll('.half-vacation-card')).toHaveLength(1);
    expect(wrapper.text()).toContain('Jour');
    expect(wrapper.text()).toContain("CDP n'est pas decoupable.");
  });

  it('normalizes half-vacations payload and excludes CDP', async () => {
    const wrapper = shallowMount(App, {
      global: {
        stubs: {
          PlanningTable: true,
        },
      },
    });

    await Promise.resolve();
    await wrapper.vm.$nextTick();

    await wrapper.setData({
      vacationsInput: 'Jour, CDP',
      holidaysInput: '',
      configData: {
        agents: [],
        vacations: ['Jour', 'CDP'],
        vacation_durations: {
          Jour: 12,
          CDP: 5.5,
          Conge: 7,
        },
        staffing_requirements: {
          Jour: 1,
          CDP: 1,
        },
        holidays: [],
        solver: {},
        half_vacations: {
          Jour: {
            enabled: true,
            penalty: 500,
            segments: [
              {
                name: 'Jour matin',
                label: 'J matin',
                duration: 6,
                is_night: false,
                requires_next_day_rest: false,
                start_time: '07:00',
                end_time: '13:00',
              },
              {
                name: 'Jour apres-midi',
                label: 'J aprem',
                duration: 6,
                is_night: false,
                requires_next_day_rest: false,
              },
            ],
          },
          CDP: {
            enabled: true,
            penalty: 100,
            segments: [
              { name: 'CDP 1', duration: 2.75 },
              { name: 'CDP 2', duration: 2.75 },
            ],
          },
          Nuit: {
            enabled: false,
            penalty: 700,
            segments: [],
          },
        },
        vacation_colors: {
          'Jour matin': '#B9F6CA',
          'Jour apres-midi': '#00C853',
        },
      },
    });

    const payload = wrapper.vm.buildConfigPayload();

    expect(Object.keys(payload.half_vacations)).toEqual(['Jour']);
    expect(payload.half_vacations.Jour.segments).toEqual([
      {
        name: 'Jour matin',
        duration: 6,
        label: 'J matin',
        start_time: '07:00',
        end_time: '13:00',
      },
      { name: 'Jour apres-midi', duration: 6, label: 'J aprem' },
    ]);
    expect(payload.vacation_colors).toEqual({
      'Jour matin': '#B9F6CA',
      'Jour apres-midi': '#00C853',
    });
  });

  it('keeps weekday and coworker preferences in config payloads', async () => {
    const wrapper = shallowMount(App, {
      global: { stubs: { PlanningTable: true } },
    });
    await Promise.resolve();
    await wrapper.vm.$nextTick();
    await wrapper.setData({
      vacationsInput: 'Jour',
      holidaysInput: '',
      configData: {
        agents: [{
          name: 'Agent1',
          preferences: {
            preferred: ['Jour'],
            avoid: [],
            avoid_weekdays: ['wednesday', 'sunday'],
            coworkers: { Agent2: 2 },
          },
          restriction: [],
          unavailable: [],
          training: [],
          exclusion: [],
          vacations: [],
        }],
        vacations: ['Jour'],
        vacation_durations: { Jour: 12, Conge: 7 },
        staffing_requirements: { Jour: 1 },
        holidays: [],
        solver: {},
        half_vacations: {},
        vacation_colors: {},
      },
    });

    const payload = wrapper.vm.buildConfigPayload();
    const preferences = payload.agents[0].preferences;

    expect(preferences.avoid_weekdays).toEqual(['wednesday', 'sunday']);
    expect(preferences.coworkers).toEqual({ Agent2: 2 });
    expect(payload.training_duration_hours).toBe(7);
  });

  it('loads, edits and saves the individual consecutive free weekend policy', async () => {
    const wrapper = shallowMount(App, {
      global: { stubs: { PlanningTable: true } },
    });
    await Promise.resolve();
    await wrapper.vm.$nextTick();
    const config = {
      ...wrapper.vm.configData,
      agents: [
        { name: 'Manager', penalize_consecutive_free_weekends: false },
        { name: 'Rotating' },
      ],
    };
    await wrapper.vm.applyConfigToState(config);
    await wrapper.setData({ activeMode: 'config' });

    const policyInputs = wrapper.findAll('.agent-card').map((card) => card
      .findAll('label.inline-control')
      .find((label) => label.text().includes('Pénaliser les week-ends libres consécutifs'))
      .find('input'));
    expect(policyInputs[0].element.checked).toBe(false);
    expect(policyInputs[1].element.checked).toBe(true);
    expect(wrapper.vm.buildConfigPayload().agents[0].penalize_consecutive_free_weekends)
      .toBe(false);

    await policyInputs[0].setValue(true);
    expect(wrapper.vm.buildConfigPayload().agents[0].penalize_consecutive_free_weekends)
      .toBe(true);
    wrapper.vm.addAgent();
    expect(wrapper.vm.configData.agents[2].penalize_consecutive_free_weekends).toBe(true);
  });

  it('renders structured blocking reason segments', async () => {
    const wrapper = shallowMount(App, {
      global: {
        stubs: {
          PlanningTable: true,
        },
      },
    });

    await Promise.resolve();
    await wrapper.vm.$nextTick();

    await wrapper.setData({
      activeMode: 'planning',
      generationMode: 'existing',
      optimizationBlockingReasons: [
        {
          code: 'STAFFING_REQUIREMENT_UNMET',
          message: 'Le besoin de couverture ne peut pas etre atteint.',
          count: 1,
          segments: [
            {
              date: '2026-01-15',
              vacation: 'Jour',
              segment: 'Jour matin',
              required_agents: 2,
              eligible_agents: 0,
              blockers: {
                status: 2,
                parent_restriction: 1,
              },
              actions: ['free_agent', 'reduce_staffing_requirement'],
              sample_blocked_agents: [
                {
                  agent: 'Agent1',
                  reasons: ['status'],
                },
              ],
            },
          ],
        },
      ],
    });

    const text = wrapper.text();
    expect(text).toContain('2026-01-15 / Jour / Jour matin');
    expect(text).toContain('Besoin: 2');
    expect(text).toContain('Agents possibles: 0');
    expect(text).toContain('statut bloquant (2)');
    expect(text).toContain('vacation parente interdite (1)');
    expect(text).toContain('liberer un agent');
    expect(text).toContain('reduire le besoin de couverture');
    expect(text).toContain('Agent1: statut bloquant');
  });

  it('sends the strict option and preserves manual entry dates across a new year', async () => {
    apiPost.mockResolvedValueOnce({
      data: {
        planning: {},
        vacation_durations: {},
        assignment_labels: {},
        vacation_colors: {},
        assignable_vacations: ['Jour', 'Jour matin'],
        week_schedule: ['Jeu. 31-12', 'Ven. 01-01'],
        holidays: [],
        unavailable: {},
        dayOff: {},
        training: {},
        external_assignments: {},
        external_assignment_types_durations: {},
        warnings: [],
        suggestions: [],
        blocking_reasons: [],
        impacted_cells: [],
        modified_existing_assignments: [],
        meta: { existing_assignments_strict: false },
        status: 'ok',
      },
    });
    const wrapper = shallowMount(App, {
      global: {
        stubs: {
          PlanningTable: true,
        },
      },
    });

    await Promise.resolve();
    await wrapper.vm.$nextTick();

    await wrapper.setData({
      activeMode: 'planning',
      generationMode: 'existing',
      startDate: '2026-12-31',
      endDate: '2027-01-01',
      existingAssignmentsStrict: false,
      agents: [{ name: 'Agent1' }],
      manualWeekSchedule: ['Jeu. 31-12', 'Ven. 01-01'],
    });
    await wrapper.vm.$nextTick();
    await wrapper.setData({
      manualSelectedShifts: {
        Agent1: {
          'Jeu. 31-12': '',
          'Ven. 01-01': 'Jour matin',
        },
      },
    });

    await wrapper.vm.generatePlanning();

    expect(apiPost).toHaveBeenCalledWith('/optimize-existing-planning', {
      start_date: '2026-12-31',
      end_date: '2027-01-01',
      manual_entries: [
        {
          agent: 'Agent1',
          date: '2027-01-01',
          slot: 'day',
          type: 'shift',
          value: 'Jour matin',
        },
      ],
      existing_assignments_strict: false,
    }, { timeout: 0 });
  });

  it('sends half-vacation continuity assignments to the common generation endpoint', async () => {
    apiPost.mockResolvedValueOnce({
      data: {
        planning: {},
        vacation_durations: {},
        assignment_labels: {},
        vacation_colors: {},
        assignable_vacations: ['Jour', 'Jour matin'],
        week_schedule: ['Lun. 05-01'],
        holidays: [],
        unavailable: {},
        dayOff: {},
        training: {},
        external_assignments: {},
        external_assignment_types_durations: {},
      },
    });
    const wrapper = shallowMount(App, {
      data() {
        return {
          generationMode: 'continuity',
          startDate: '2026-01-05',
          endDate: '2026-01-05',
        };
      },
      global: {
        stubs: {
          PlanningTable: true,
        },
      },
    });

    await Promise.resolve();
    await wrapper.vm.$nextTick();
    await wrapper.setData({
      selectedShifts: {
        Agent1: {
          'Lun. 29-12': 'Jour matin',
        },
      },
    });

    await wrapper.vm.generatePlanning();

    expect(apiPost).toHaveBeenCalledWith('/generate-planning', {
      start_date: '2026-01-05',
      end_date: '2026-01-05',
      initial_shifts: {
        Agent1: [['Lun. 29-12', 'Jour matin']],
      },
    }, { timeout: 0 });
  });
});
