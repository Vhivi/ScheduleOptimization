import { shallowMount } from '@vue/test-utils';
import PlanningTable from '../src/components/PlanningTable.vue';

describe('PlanningTable.vue', () => {
  it('renders the planning table with the current component props', () => {
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: {
          Agent1: [['Lun. 01-11', 'Jour']],
        },
        weekSchedule: ['Lun. 01-11'],
        vacationDurations: {
          Jour: 8,
        },
        vacationColors: {
          Jour: '#75FA79',
        },
        holidays: [],
        unavailable: {
          Agent1: [],
        },
        dayOff: {
          Agent1: [],
        },
        training: {
          Agent1: [],
        },
        planningStartDate: '2026-11-01',
      },
    });

    expect(wrapper.find('table').exists()).toBe(true);
    expect(wrapper.findAll('tr')).toHaveLength(2);
    expect(wrapper.text()).toContain('Agent1');
    expect(wrapper.text()).toContain('Jour');
    expect(wrapper.text()).toContain('8 h');
  });

  it('marks leave correctly across year boundary using configured period years', () => {
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: {
          Agent1: [['Mer. 31-12', 'Jour'], ['Jeu. 01-01', 'Nuit']],
        },
        weekSchedule: ['Mer. 31-12', 'Jeu. 01-01'],
        vacationDurations: {
          Jour: 8,
          Nuit: 8,
        },
        vacationColors: {
          Jour: '#75FA79',
          Nuit: '#9175FA',
        },
        holidays: [],
        unavailable: {
          Agent1: [],
        },
        dayOff: {
          Agent1: [['31-12-2025', '02-01-2026']],
        },
        training: {
          Agent1: [],
        },
        planningStartDate: '2025-12-31',
      },
    });

    expect(wrapper.text()).toContain('Con.');
    expect(wrapper.text()).not.toContain('Jour');
    expect(wrapper.text()).not.toContain('Nuit');
  });

  it('does not mark leave when day-month matches but leave year is different', () => {
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: {
          Agent1: [['Mar. 01-04', 'Jour'], ['Mer. 02-04', 'Nuit']],
        },
        weekSchedule: ['Mar. 01-04', 'Mer. 02-04'],
        vacationDurations: {
          Jour: 8,
          Nuit: 8,
        },
        vacationColors: {
          Jour: '#75FA79',
          Nuit: '#9175FA',
        },
        holidays: [],
        unavailable: {
          Agent1: [],
        },
        dayOff: {
          Agent1: [['01-04-2025', '02-04-2025']],
        },
        training: {
          Agent1: [],
        },
        planningStartDate: '2026-04-01',
      },
    });

    expect(wrapper.text()).not.toContain('Con.');
    expect(wrapper.text()).toContain('Jour');
    expect(wrapper.text()).toContain('Nuit');
  });

  it('marks leave on weekend days included in leave period', () => {
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: {
          Agent1: [['Sam. 18-04', 'Jour'], ['Dim. 19-04', 'Nuit']],
        },
        weekSchedule: ['Sam. 18-04', 'Dim. 19-04'],
        vacationDurations: {
          Jour: 8,
          Nuit: 8,
        },
        vacationColors: {
          Jour: '#75FA79',
          Nuit: '#9175FA',
          'Con.': '#f2cb05',
        },
        holidays: [],
        unavailable: {
          Agent1: [],
        },
        dayOff: {
          Agent1: [['18-04-2026', '19-04-2026']],
        },
        training: {
          Agent1: [],
        },
        planningStartDate: '2026-04-18',
      },
    });

    const text = wrapper.text();
    expect(text.match(/Con\./g)?.length || 0).toBeGreaterThanOrEqual(2);
    expect(text).not.toContain('Jour');
    expect(text).not.toContain('Nuit');
  });

  it('uses assignment labels while keeping worked-hour and worked-assignment totals', () => {
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: {
          Agent1: [['Lun. 05-01', 'Jour matin']],
        },
        weekSchedule: ['Lun. 05-01', 'Mar. 06-01'],
        vacationDurations: {
          'Jour matin': 6,
        },
        vacationColors: {
          'Jour matin': '#B9F6CA',
        },
        assignmentLabels: {
          'Jour matin': 'J matin',
        },
        holidays: [],
        unavailable: {
          Agent1: ['06-01-2026'],
        },
        dayOff: {
          Agent1: [],
        },
        training: {
          Agent1: [],
        },
        planningStartDate: '2026-01-05',
      },
    });

    const text = wrapper.text();
    expect(text).toContain('J matin');
    expect(text).toContain('Ind.');
    expect(text).toContain('1');
    expect(text).toContain('6 h');
    expect(wrapper.find('tbody td[title="Jour matin"]').exists()).toBe(true);
  });

  it('uses the configured training duration', () => {
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: { Agent1: [] },
        weekSchedule: ['Lun. 05-01'],
        vacationDurations: {},
        vacationColors: {},
        holidays: [],
        unavailable: { Agent1: [] },
        dayOff: { Agent1: [] },
        training: { Agent1: ['05-01-2026'] },
        trainingDuration: 6.5,
        planningStartDate: '2026-01-05',
      },
    });

    expect(wrapper.text()).toContain('6.5 h');
  });

  it('counts paid leave from Monday through Saturday in total hours', () => {
    const weekSchedule = [
      'Lun. 05-01',
      'Mar. 06-01',
      'Mer. 07-01',
      'Jeu. 08-01',
      'Ven. 09-01',
      'Sam. 10-01',
      'Dim. 11-01'
    ];
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: { Agent1: [] },
        weekSchedule,
        vacationDurations: { Conge: 7 },
        vacationColors: {},
        holidays: [],
        unavailable: { Agent1: [] },
        dayOff: { Agent1: [['05-01-2026', '11-01-2026']] },
        training: { Agent1: [] },
        planningStartDate: '2026-01-05',
      },
    });

    expect(wrapper.vm.calculateTotalHours('Agent1', weekSchedule)).toBe(42);
  });

  it('displays external assignments separately from local shifts', () => {
    const wrapper = shallowMount(PlanningTable, {
      props: {
        planning: { Agent1: [] },
        weekSchedule: ['Lun. 05-01'],
        vacationDurations: {},
        vacationColors: {},
        holidays: [],
        unavailable: { Agent1: [] },
        dayOff: { Agent1: [] },
        training: { Agent1: [] },
        externalAssignments: {
          Agent1: [{ date: '05-01-2026', type: 'HorsSite' }],
        },
        externalAssignmentDurations: { HorsSite: 10.5 },
        planningStartDate: '2026-01-05',
      },
    });

    expect(wrapper.text()).toContain('Ext.');
    expect(wrapper.text()).toContain('0');
    expect(wrapper.text()).toContain('10.5 h');
  });
});
