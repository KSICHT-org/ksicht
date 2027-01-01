<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';

const props = defineProps({
    initialData: {
        type: Object,
        required: true,
    },
});

const tasks = props.initialData.tasks || [];
const rows = props.initialData.rows || [];
const management = props.initialData.management || {
    totalForms: rows.length,
    initialForms: rows.length,
    minNum: 0,
    maxNum: 1000,
};

const digitalSets = new Map();
const initialSets = new Map();
const initialCheckedMap = {};

for (const row of rows) {
    const digital = new Set(row.digitalTaskIds || []);
    const checked = new Set([...(row.checkedTaskIds || []), ...digital]);
    digitalSets.set(row.index, digital);
    initialSets.set(row.index, new Set(checked));
    initialCheckedMap[row.index] = checked;
}

const checkedMap = ref(initialCheckedMap);
const searchQuery = ref('');
const filterMode = ref('all');
const incompleteSnapshot = ref(new Set());
const isSubmitting = ref(false);
let hostForm = null;

const normalize = (value) =>
    String(value || '')
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .toLowerCase()
        .trim();

const normalizedQuery = computed(() => normalize(searchQuery.value));

const hasActiveFilter = computed(
    () => normalizedQuery.value.length > 0 || filterMode.value !== 'all'
);

const isDigital = (rowIndex, taskId) => Boolean(digitalSets.get(rowIndex)?.has(taskId));

const isChecked = (rowIndex, taskId) => Boolean(checkedMap.value[rowIndex]?.has(taskId));

const isRowIncomplete = (rowIndex) => {
    if (tasks.length === 0) return false;
    return (checkedMap.value[rowIndex]?.size || 0) < tasks.length;
};

const filteredRows = computed(() => {
    const q = normalizedQuery.value;
    return rows.filter((row) => {
        if (filterMode.value === 'incomplete' && !incompleteSnapshot.value.has(row.index)) {
            return false;
        }
        if (q && !normalize(row.participantName).includes(q)) {
            return false;
        }
        return true;
    });
});

const setFilterMode = (mode) => {
    if (mode === 'incomplete') {
        incompleteSnapshot.value = new Set(
            rows.filter((row) => isRowIncomplete(row.index)).map((row) => row.index),
        );
    }
    filterMode.value = mode;
};

const isRowDirty = (rowIndex) => {
    const initial = initialSets.get(rowIndex);
    const current = checkedMap.value[rowIndex];
    if (!initial || !current) return false;
    if (initial.size !== current.size) return true;
    for (const id of current) {
        if (!initial.has(id)) return true;
    }
    return false;
};

const dirtyRowCount = computed(() =>
    rows.reduce((count, row) => count + (isRowDirty(row.index) ? 1 : 0), 0)
);

const updateRowSet = (rowIndex, nextSet) => {
    checkedMap.value = {
        ...checkedMap.value,
        [rowIndex]: nextSet,
    };
};

const toggleTask = (rowIndex, taskId) => {
    if (isDigital(rowIndex, taskId)) return;
    const next = new Set(checkedMap.value[rowIndex]);
    if (next.has(taskId)) {
        next.delete(taskId);
    } else {
        next.add(taskId);
    }
    updateRowSet(rowIndex, next);
};

const editableTaskIds = (rowIndex) => {
    const digital = digitalSets.get(rowIndex);
    return tasks.filter((t) => !digital?.has(t.id)).map((t) => t.id);
};

const hasUncheckedEditable = (rowIndex) => {
    const current = checkedMap.value[rowIndex];
    return editableTaskIds(rowIndex).some((id) => !current?.has(id));
};

const toggleAllEditable = (rowIndex) => {
    const editable = editableTaskIds(rowIndex);
    if (editable.length === 0) return;
    const next = new Set(checkedMap.value[rowIndex]);
    if (hasUncheckedEditable(rowIndex)) {
        for (const id of editable) next.add(id);
    } else {
        for (const id of editable) next.delete(id);
    }
    updateRowSet(rowIndex, next);
};

const checkedTaskIdsForRow = (rowIndex) => {
    const current = checkedMap.value[rowIndex];
    const digital = digitalSets.get(rowIndex);
    const merged = new Set();
    if (digital) {
        for (const id of digital) merged.add(id);
    }
    if (current) {
        for (const id of current) merged.add(id);
    }
    return Array.from(merged);
};

const resetFilters = () => {
    searchQuery.value = '';
    setFilterMode('all');
};

const handleBeforeUnload = (event) => {
    if (dirtyRowCount.value > 0 && !isSubmitting.value) {
        event.preventDefault();
        event.returnValue = '';
    }
};

const handleFormSubmit = () => {
    isSubmitting.value = true;
};

onMounted(() => {
    window.addEventListener('beforeunload', handleBeforeUnload);
    hostForm = document.querySelector('.ks-matrix')?.closest('form') || null;
    if (hostForm) hostForm.addEventListener('submit', handleFormSubmit);
});

onBeforeUnmount(() => {
    window.removeEventListener('beforeunload', handleBeforeUnload);
    if (hostForm) hostForm.removeEventListener('submit', handleFormSubmit);
});
</script>

<template>
    <div class="ks-matrix">
        <!-- Hidden authoritative formset inputs for ALL rows (including filtered-out & disabled digital) -->
        <input type="hidden" name="form-TOTAL_FORMS" :value="management.totalForms" />
        <input type="hidden" name="form-INITIAL_FORMS" :value="management.initialForms" />
        <input type="hidden" name="form-MIN_NUM_FORMS" :value="management.minNum" />
        <input type="hidden" name="form-MAX_NUM_FORMS" :value="management.maxNum" />
        <template v-for="row in rows" :key="'hidden-' + row.index">
            <input
                type="hidden"
                :name="'form-' + row.index + '-participant'"
                :value="row.participantId"
            />
            <input
                v-for="taskId in checkedTaskIdsForRow(row.index)"
                :key="'hidden-' + row.index + '-' + taskId"
                type="hidden"
                :name="'form-' + row.index + '-task_' + taskId"
                value="on"
            />
        </template>

        <div class="ks-matrix-toolbar">
            <div class="ks-matrix-search control has-icons-left">
                <input
                    v-model="searchQuery"
                    type="search"
                    class="input"
                    placeholder="Hledat řešitele…"
                    aria-label="Hledat řešitele"
                />
                <span class="icon is-left" aria-hidden="true">
                    <i class="fas fa-search"></i>
                </span>
            </div>

            <div class="ks-matrix-filters" role="group" aria-label="Filtr řešitelů">
                <button
                    type="button"
                    class="button is-small ks-matrix-pill"
                    :class="{ 'is-active': filterMode === 'all' }"
                    :aria-pressed="filterMode === 'all'"
                    @click="setFilterMode('all')"
                >
                    Vše
                </button>
                <button
                    type="button"
                    class="button is-small ks-matrix-pill"
                    :class="{ 'is-active': filterMode === 'incomplete' }"
                    :aria-pressed="filterMode === 'incomplete'"
                    @click="setFilterMode('incomplete')"
                >
                    Jen neúplné
                </button>
            </div>

            <p class="ks-matrix-status is-size-7 ks-text-muted is-tabular-nums" role="status" aria-live="polite">
                Zobrazeno {{ filteredRows.length }} z {{ rows.length }}
            </p>
        </div>

        <p class="ks-matrix-legend is-size-7 ks-text-muted">
            <i class="fas fa-lock" aria-hidden="true"></i>
            <span>Digitální odevzdání nelze odškrtnout</span>
        </p>

        <div
            v-if="filteredRows.length > 0"
            class="table-container ks-matrix-scroll"
            tabindex="0"
            role="region"
            aria-label="Přehled odevzdaných řešení"
        >
            <table class="table is-striped is-hoverable is-fullwidth is-bordered is-narrow ks-matrix-table">
                <thead>
                    <tr>
                        <th rowspan="2" scope="col" class="has-text-right ks-matrix-name-col">Řešitel</th>
                        <th :colspan="tasks.length || 1" scope="colgroup" class="has-text-centered">Úloha</th>
                        <th rowspan="2" scope="col" class="ks-matrix-action-col">Akce</th>
                    </tr>
                    <tr>
                        <th
                            v-for="task in tasks"
                            :key="task.id"
                            scope="col"
                            class="has-text-centered is-tabular-nums ks-matrix-task-col"
                            :title="task.title || undefined"
                        >
                            {{ task.nr }}.
                        </th>
                        <th v-if="tasks.length === 0" scope="col" class="has-text-centered ks-text-muted">—</th>
                    </tr>
                </thead>
                <tbody>
                    <tr
                        v-for="row in filteredRows"
                        :key="row.participantId"
                        :class="{ 'is-dirty': isRowDirty(row.index) }"
                    >
                        <th scope="row" class="has-text-right ks-matrix-name-cell">
                            <a v-if="row.participantProfileUrl" :href="row.participantProfileUrl">{{ row.participantName }}</a>
                            <template v-else>{{ row.participantName }}</template>
                        </th>
                        <td
                            v-for="task in tasks"
                            :key="task.id"
                            class="has-text-centered ks-matrix-check-cell"
                        >
                            <label
                                class="ks-matrix-check-label"
                                :class="{ 'is-disabled': isDigital(row.index, task.id) }"
                                :title="isDigital(row.index, task.id) ? 'Digitální odevzdání nelze odškrtnout' : undefined"
                            >
                                <input
                                    type="checkbox"
                                    class="ks-matrix-checkbox"
                                    :checked="isChecked(row.index, task.id)"
                                    :disabled="isDigital(row.index, task.id)"
                                    :aria-label="row.participantName + ' – Úloha ' + task.nr"
                                    @change="toggleTask(row.index, task.id)"
                                />
                                <span
                                    v-if="isDigital(row.index, task.id)"
                                    class="ks-matrix-lock"
                                    aria-hidden="true"
                                >
                                    <i class="fas fa-lock"></i>
                                </span>
                            </label>
                        </td>
                        <td v-if="tasks.length === 0" class="has-text-centered ks-text-muted">—</td>
                        <td class="ks-matrix-action-cell">
                            <button
                                type="button"
                                class="button is-small ks-matrix-row-btn"
                                :disabled="editableTaskIds(row.index).length === 0"
                                :aria-label="
                                    hasUncheckedEditable(row.index)
                                        ? 'Označit vše pro ' + row.participantName
                                        : 'Zrušit ne-digitální pro ' + row.participantName
                                "
                                @click="toggleAllEditable(row.index)"
                            >
                                {{ hasUncheckedEditable(row.index) ? 'Označit vše' : 'Zrušit ne-digitální' }}
                            </button>
                        </td>
                    </tr>
                </tbody>
            </table>
        </div>

        <div v-else class="ks-empty-state">
            <p class="mb-0">
                <template v-if="rows.length === 0">
                    V této sérii zatím nejsou žádní přihlášení řešitelé.
                </template>
                <template v-else>
                    Žádný řešitel neodpovídá zvolenému filtru.
                </template>
            </p>
            <button
                v-if="rows.length > 0 && hasActiveFilter"
                type="button"
                class="button is-small mt-3"
                @click="resetFilters"
            >
                Vymazat filtr
            </button>
        </div>

        <div class="ks-sticky-bar">
            <div class="ks-sticky-bar__inner">
                <div class="ks-matrix-dirty">
                    <span
                        class="is-size-7 is-tabular-nums"
                        :class="dirtyRowCount > 0 ? 'has-text-weight-semibold ks-matrix-dirty__active' : 'ks-text-muted'"
                    >
                        Změněno řešitelů: {{ dirtyRowCount }}
                    </span>
                    <button
                        v-if="hasActiveFilter"
                        type="button"
                        class="button is-small is-text ks-matrix-reset-link"
                        @click="resetFilters"
                    >
                        Zrušit filtr
                    </button>
                </div>
                <div class="ks-sticky-bar__actions">
                    <button type="submit" class="button is-primary">Uložit</button>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.ks-matrix-toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.75rem 1rem;
    margin-bottom: 0.625rem;
}

.ks-matrix-search {
    flex: 1 1 14rem;
    max-width: 24rem;
}

.ks-matrix-filters {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 0.375rem;
}

.ks-matrix-pill {
    border-radius: var(--ksicht-radius-pill);
    background-color: var(--ksicht-surface);
    border-color: var(--ksicht-border);
    color: var(--ksicht-text-secondary);
}

.ks-matrix-pill.is-active {
    background-color: var(--ksicht-surface-accent-soft);
    border-color: var(--ksicht-border-accent-soft);
    color: var(--ksicht-text-primary);
    font-weight: 600;
}

.ks-matrix-status {
    margin: 0;
    margin-inline-start: auto;
    white-space: nowrap;
}

.ks-matrix-legend {
    display: inline-flex;
    align-items: center;
    gap: 0.375rem;
    margin: 0 0 0.75rem;
}

.ks-matrix-scroll {
    max-height: 68vh;
    overflow: auto;
    margin-bottom: 0;
    border: 1px solid var(--ksicht-border);
    border-radius: var(--ksicht-radius-lg);
    background-color: var(--ksicht-surface);
}

.ks-matrix-table {
    margin-bottom: 0;
    border-collapse: separate;
    border-spacing: 0;
}

.ks-matrix-table thead {
    position: sticky;
    top: 0;
    z-index: 2;
}

.ks-matrix-table thead th {
    background-color: var(--ksicht-surface-subtle);
    color: var(--ksicht-text-secondary);
    border-color: var(--ksicht-border);
    vertical-align: middle;
}

.ks-matrix-name-col {
    min-width: 12rem;
    width: 100%;
}

.ks-matrix-task-col {
    min-width: 3rem;
    width: 3rem;
}

.ks-matrix-action-col {
    min-width: 9.5rem;
    white-space: nowrap;
}

.ks-matrix-name-cell {
    vertical-align: middle;
    white-space: nowrap;
    color: var(--ksicht-text-primary);
    font-weight: 500;
}

.ks-matrix-table tbody tr.is-dirty > th,
.ks-matrix-table tbody tr.is-dirty > td {
    background-color: var(--ksicht-surface-accent-tint);
}

.ks-matrix-table tbody tr.is-dirty > th {
    box-shadow: inset 3px 0 0 var(--ksicht-brand);
}

.ks-matrix-check-cell {
    vertical-align: middle;
    padding: 0.25rem;
}

.ks-matrix-check-label {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 0.2rem;
    min-width: 2.25rem;
    min-height: 2rem;
    cursor: pointer;
}

.ks-matrix-check-label.is-disabled {
    cursor: not-allowed;
}

.ks-matrix-checkbox {
    width: 1.1rem;
    height: 1.1rem;
    accent-color: var(--ksicht-brand);
    cursor: pointer;
}

.ks-matrix-checkbox:disabled {
    cursor: not-allowed;
}

.ks-matrix-lock {
    color: var(--ksicht-text-muted);
    font-size: 0.7rem;
}

.ks-matrix-action-cell {
    vertical-align: middle;
    white-space: nowrap;
}

.ks-matrix-row-btn {
    white-space: nowrap;
}

.ks-matrix-dirty {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem 0.75rem;
}

.ks-matrix-dirty__active {
    color: var(--ksicht-text-primary);
}

.ks-matrix-reset-link {
    color: var(--ksicht-brand);
}
</style>
