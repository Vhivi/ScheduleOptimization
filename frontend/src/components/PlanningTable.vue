<template>
  <div>
    <h1>Planning des Vacations</h1>

    <div
      v-for="(monthDays, monthKey) in splitByMonth(weekSchedule)"
      :key="monthKey"
      class="month-table"
    >
      <h2>{{ formatMonthTitle(monthKey) }}</h2>
      <table>
        <thead>
          <tr>
            <th>Agent</th>
            <th v-for="day in monthDays" :key="day">{{ day }}</th>
            <th>Total affectations</th>
            <th>Total Heures</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(agent, index) in Object.keys(planning)" :key="index">
            <td>{{ agent }}</td>
            <td
              v-for="day in monthDays"
              :key="day"
              :style="{ backgroundColor: getColumnColor(agent, day) }"
              :title="getCellTitle(agent, day)"
            >
              {{ getDisplayValueForAgent(agent, day) || '//' }}
            </td>
            <td>{{ calculateNumberShifts(agent, monthDays) }}</td>
            <td>{{ calculateTotalHours(agent, monthDays) }} h</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script>
export default {
  props: {
    planning: {
      type: Object,
      required: true
    },
    weekSchedule: {
      type: Array,
      required: true
    },
    vacationDurations: {
      type: Object,
      required: true
    },
    vacationColors: {
      type: Object,
      required: true
    },
    holidays: {
      type: Array,
      required: true
    },
    unavailable: {
      type: Object,
      required: true
    },
    dayOff: {
      type: Object,
      required: true
    },
    training: {
      type: Object,
      required: true
    },
    trainingDuration: {
      type: Number,
      required: false,
      default: 7
    },
    externalAssignments: {
      type: Object,
      required: false,
      default: () => ({})
    },
    externalAssignmentDurations: {
      type: Object,
      required: false,
      default: () => ({})
    },
    assignmentLabels: {
      type: Object,
      required: false,
      default: () => ({})
    },
    planningStartDate: {
      type: String,
      required: false,
      default: null
    }
  },
  computed: {
    planningLookup() {
      const lookup = {};
      Object.entries(this.planning || {}).forEach(([agent, vacations]) => {
        lookup[agent] = {};
        if (Array.isArray(vacations)) {
          vacations.forEach((entry) => {
            if (Array.isArray(entry) && entry.length === 2) {
              lookup[agent][entry[0]] = entry[1];
            }
          });
        } else if (vacations && typeof vacations === 'object') {
          Object.entries(vacations).forEach(([day, vacation]) => {
            lookup[agent][day] = vacation;
          });
        }
      });
      return lookup;
    },
    dayLabelDateLookup() {
      const lookup = {};
      if (!Array.isArray(this.weekSchedule) || this.weekSchedule.length === 0) {
        return lookup;
      }
      const startDate = this.parseIsoDate(this.planningStartDate);
      if (!startDate) {
        return lookup;
      }
      this.weekSchedule.forEach((dayLabel, index) => {
        const date = new Date(startDate);
        date.setDate(date.getDate() + index);
        lookup[dayLabel] = date;
      });
      return lookup;
    }
  },
  methods: {
    splitByMonth(weekSchedule) {
      if (!Array.isArray(weekSchedule)) {
        return {};
      }
      return weekSchedule.reduce((months, day) => {
        const dayPart = this.getDayPart(day);
        const monthKey = dayPart ? dayPart.split('-')[1] : '??';
        if (!months[monthKey]) {
          months[monthKey] = [];
        }
        months[monthKey].push(day);
        return months;
      }, {});
    },
    formatMonthTitle(month) {
      const monthMap = {
        '01': 'Janvier',
        '02': 'Février',
        '03': 'Mars',
        '04': 'Avril',
        '05': 'Mai',
        '06': 'Juin',
        '07': 'Juillet',
        '08': 'Août',
        '09': 'Septembre',
        '10': 'Octobre',
        '11': 'Novembre',
        '12': 'Décembre'
      };
      return monthMap[month] || month;
    },
    getDayPart(dayLabel) {
      const parts = (dayLabel || '').split(' ');
      return parts.length > 1 ? parts[1] : null;
    },
    isWeekendLabel(dayLabel) {
      return dayLabel.includes('Sam') || dayLabel.includes('Dim');
    },
    parseConfigDate(dateStr) {
      if (!dateStr || typeof dateStr !== 'string' || dateStr.length !== 10) {
        return null;
      }
      const day = Number(dateStr.slice(0, 2));
      const month = Number(dateStr.slice(3, 5));
      const year = Number(dateStr.slice(6, 10));
      const date = new Date(year, month - 1, day);
      if (
        Number.isNaN(date.getTime()) ||
        date.getFullYear() !== year ||
        date.getMonth() !== month - 1 ||
        date.getDate() !== day
      ) {
        return null;
      }
      return date;
    },
    parseIsoDate(dateStr) {
      if (!dateStr || typeof dateStr !== 'string') {
        return null;
      }
      const [yearRaw, monthRaw, dayRaw] = dateStr.split('-');
      const year = Number(yearRaw);
      const month = Number(monthRaw);
      const day = Number(dayRaw);
      const date = new Date(year, month - 1, day);
      if (
        Number.isNaN(date.getTime()) ||
        date.getFullYear() !== year ||
        date.getMonth() !== month - 1 ||
        date.getDate() !== day
      ) {
        return null;
      }
      return date;
    },
    formatDayMonth(date) {
      const day = String(date.getDate()).padStart(2, '0');
      const month = String(date.getMonth() + 1).padStart(2, '0');
      return `${day}-${month}`;
    },
    formatConfigDate(date) {
      const day = String(date.getDate()).padStart(2, '0');
      const month = String(date.getMonth() + 1).padStart(2, '0');
      const year = date.getFullYear();
      return `${day}-${month}-${year}`;
    },
    resolveDayDate(dayLabel) {
      return this.dayLabelDateLookup?.[dayLabel] || null;
    },
    dateNumber(date) {
      return (
        date.getFullYear() * 10000
        + (date.getMonth() + 1) * 100
        + date.getDate()
      );
    },
    getVacationForAgent(agent, day) {
      if (this.isExternalAssignmentDay(agent, day)) {
        return 'Ext.';
      }
      if (this.isTrainingDay(agent, day)) {
        return 'For.';
      }
      if (this.isVacationDay(agent, day)) {
        return 'Con.';
      }
      if (this.isUnavailable(agent, day)) {
        return 'Ind.';
      }
      return this.planningLookup?.[agent]?.[day] || null;
    },
    getWorkedAssignmentForAgent(agent, day) {
      return this.planningLookup?.[agent]?.[day] || null;
    },
    getAssignmentLabel(assignment) {
      return this.assignmentLabels?.[assignment] || assignment;
    },
    getDisplayValueForAgent(agent, day) {
      const statusOrVacation = this.getVacationForAgent(agent, day);
      if (!statusOrVacation) {
        return null;
      }
      const workedAssignment = this.getWorkedAssignmentForAgent(agent, day);
      if (workedAssignment && statusOrVacation === workedAssignment) {
        return this.getAssignmentLabel(workedAssignment);
      }
      return statusOrVacation;
    },
    getCellTitle(agent, day) {
      const workedAssignment = this.getWorkedAssignmentForAgent(agent, day);
      if (workedAssignment && this.assignmentLabels?.[workedAssignment]) {
        return workedAssignment;
      }
      return this.getVacationForAgent(agent, day) || '';
    },
    isVacationDay(agent, day) {
      const vacations = this.dayOff?.[agent] || [];
      const dayDate = this.resolveDayDate(day);
      if (!dayDate) {
        return false;
      }
      const dayValue = this.dateNumber(dayDate);

      for (let i = 0; i < vacations.length; i += 1) {
        const period = vacations[i];
        if (!period || period.length < 2) {
          continue;
        }
        const vacationStartDate = this.parseConfigDate(period[0]);
        const vacationEndDate = this.parseConfigDate(period[1]);
        if (!vacationStartDate || !vacationEndDate || vacationStartDate > vacationEndDate) {
          continue;
        }
        const vacationStartValue = this.dateNumber(vacationStartDate);
        const vacationEndValue = this.dateNumber(vacationEndDate);
        if (vacationStartValue <= dayValue && dayValue <= vacationEndValue) {
          return true;
        }
      }
      return false;
    },
    isUnavailable(agent, day) {
      const unavailableDays = this.unavailable?.[agent] || [];
      const dayDate = this.resolveDayDate(day);
      if (!dayDate) {
        return false;
      }
      const dayFull = this.formatConfigDate(dayDate);
      return unavailableDays.includes(dayFull);
    },
    getVacationColor(agent, day) {
      const vacation = this.getVacationForAgent(agent, day);
      return vacation ? this.vacationColors[vacation] : 'white';
    },
    isHoliday(day) {
      if (this.holidays && Array.isArray(this.holidays)) {
        const datePart = this.getDayPart(day);
        return datePart ? this.holidays.includes(datePart) : false;
      }
      return false;
    },
    isTrainingDay(agent, day) {
      const trainingDays = this.training?.[agent] || [];
      const dayDate = this.resolveDayDate(day);
      if (!dayDate) {
        return false;
      }
      const dayFull = this.formatConfigDate(dayDate);
      return trainingDays.includes(dayFull);
    },
    isExternalAssignmentDay(agent, day) {
      const externalAssignments = this.externalAssignments?.[agent] || [];
      const dayDate = this.resolveDayDate(day);
      if (!dayDate) {
        return false;
      }
      const dayFull = this.formatConfigDate(dayDate);
      return externalAssignments.some((item) => item?.date === dayFull);
    },
    getColumnColor(agent, day) {
      if (this.isVacationDay(agent, day)) {
        return '#f2cb05';
      }
      if (this.isUnavailable(agent, day)) {
        return '#f2cb05';
      }
      if (this.isTrainingDay(agent, day)) {
        return '#D93030';
      }

      const vacationColor = this.getVacationColor(agent, day);
      if (vacationColor && vacationColor !== 'white') {
        return vacationColor;
      }

      if (this.isHoliday(day) || this.isWeekendLabel(day)) {
        return '#dedede';
      }
      return 'white';
    },
    calculateTotalHours(agent, days) {
      return days.reduce((total, day) => {
        const dayDate = this.resolveDayDate(day);
        if (this.isTrainingDay(agent, day)) {
          return total + this.trainingDuration;
        }
        const externalAssignments = this.externalAssignments?.[agent] || [];
        const dayFull = dayDate ? this.formatConfigDate(dayDate) : null;
        const externalAssignment = externalAssignments.find((item) => item?.date === dayFull);
        if (
          externalAssignment
          && this.externalAssignmentDurations?.[externalAssignment.type]
        ) {
          return total + this.externalAssignmentDurations[externalAssignment.type];
        }
        if (this.isVacationDay(agent, day)) {
          return total + (dayDate?.getDay() !== 0 ? (this.vacationDurations.Conge || 0) : 0);
        }
        const vacation = this.getWorkedAssignmentForAgent(agent, day);
        return total + (this.vacationDurations[vacation] || 0);
      }, 0);
    },
    calculateNumberShifts(agent, days) {
      return days.filter((day) => this.getWorkedAssignmentForAgent(agent, day)).length;
    }
  }
};
</script>

<style scoped>
.month-table {
  margin-bottom: 20px;
}

table {
  width: 100%;
  border-collapse: collapse;
}

th,
td {
  border: 1px solid black;
  padding: 8px;
  text-align: center;
}

th {
  background-color: #dedede;
}
</style>
