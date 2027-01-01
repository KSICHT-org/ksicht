<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue';

const props = defineProps({
    initialData: {
        type: Object,
        required: true,
    },
});

const normalizeScore = (val) => {
    if (val === null || val === undefined) return '';
    return String(val).trim().replace(',', '.');
};

const foldText = (val) =>
    String(val || '')
        .normalize('NFKD')
        .replace(/[\u0300-\u036f]/g, '')
        .toLowerCase();

const sortedKey = (ids) => [...new Set(ids.map(Number))].sort((a, b) => a - b).join(',');

const stickers = computed(() => props.initialData.stickers || []);
const stickerMap = computed(() => {
    const map = new Map();
    for (const s of stickers.value) {
        map.set(Number(s.id), s);
    }
    return map;
});

const maxPoints = computed(() => {
    const raw = props.initialData.maxPoints;
    return raw === null || raw === undefined ? null : Number(raw);
});

const maxPointsDisplay = computed(() => {
    if (maxPoints.value === null || !Number.isFinite(maxPoints.value)) return '';
    return Number.isInteger(maxPoints.value)
        ? String(maxPoints.value)
        : String(maxPoints.value).replace('.', ',');
});

const resultsPublished = computed(() => Boolean(props.initialData.resultsPublished));
const management = computed(() => props.initialData.management || {
    totalForms: 0,
    initialForms: 0,
    minNum: 0,
    maxNum: 1000,
});

const rows = reactive(
    (props.initialData.rows || []).map((r) => ({
        index: r.index,
        id: r.id,
        participantName: r.participantName,
        participantProfileUrl: r.participantProfileUrl || '',
        score: normalizeScore(r.score),
        stickerIds: Array.isArray(r.stickerIds) ? [...new Set(r.stickerIds.map(Number))] : [],
        scoreErrors: Array.isArray(r.scoreErrors) ? [...r.scoreErrors] : [],
        stickerErrors: Array.isArray(r.stickerErrors) ? [...r.stickerErrors] : [],
    })),
);

const initialSnapshot = new Map(
    rows.map((r) => [
        r.index,
        { score: r.score, stickersKey: sortedKey(r.stickerIds) },
    ]),
);

const searchQuery = ref('');
const onlyUnscored = ref(false);
const editingRowIndex = ref(null);
const openRowIndex = ref(null);
const activeOptionIdx = ref(0);
const stickerQueries = reactive({});
const dropdownStyle = ref({});
const comboboxRefs = new Map();
const isSubmitting = ref(false);
let hostForm = null;

const setComboboxRef = (rowIndex, el) => {
    if (el) {
        comboboxRefs.set(rowIndex, el);
    } else {
        comboboxRefs.delete(rowIndex);
    }
};

const visibleRows = computed(() => {
    const q = foldText(searchQuery.value.trim());
    return rows.filter((row) => {
        if (onlyUnscored.value && normalizeScore(row.score) !== '' && row.index !== editingRowIndex.value) {
            return false;
        }
        if (q && !foldText(row.participantName).includes(q)) {
            return false;
        }
        return true;
    });
});

const visibleRowIndexSet = computed(() => new Set(visibleRows.value.map((r) => r.index)));

const isRowDirty = (row) => {
    const snap = initialSnapshot.get(row.index);
    if (!snap) return false;
    return (
        normalizeScore(row.score) !== snap.score ||
        sortedKey(row.stickerIds) !== snap.stickersKey
    );
};

const dirtyCount = computed(() => {
    let count = 0;
    for (const row of rows) {
        if (isRowDirty(row)) count += 1;
    }
    return count;
});

const rowScoreError = (row) => {
    if (row.scoreErrors.length > 0) return row.scoreErrors[0];
    const raw = normalizeScore(row.score);
    if (raw === '') return '';
    const num = Number(raw);
    if (!Number.isFinite(num)) return 'Zadejte platné číslo.';
    if (num < 0) return 'Skóre nesmí být záporné.';
    if (maxPoints.value !== null && num > maxPoints.value) {
        return `Skóre nesmí překročit maximum (${maxPointsDisplay.value} b.).`;
    }
    return '';
};

const onScoreInput = (row, event) => {
    row.score = event.target.value;
    if (row.scoreErrors.length > 0) {
        row.scoreErrors = [];
    }
};

const selectedStickers = (row) =>
    row.stickerIds.map((id) => stickerMap.value.get(id)).filter(Boolean);

const isSelected = (row, stickerId) => row.stickerIds.includes(Number(stickerId));

const filteredStickers = (row) => {
    const q = foldText((stickerQueries[row.index] || '').trim());
    if (!q) return stickers.value;
    return stickers.value.filter(
        (s) =>
            foldText(s.label).includes(q) ||
            (s.title && foldText(s.title).includes(q)) ||
            String(s.nr).includes(q),
    );
};

const scrollActiveOptionIntoView = (rowIndex) => {
    nextTick(() => {
        const listbox = document.getElementById(`stickers-listbox-${rowIndex}`);
        const active = listbox?.querySelector('.ks-combobox__option.is-active');
        if (active && active.scrollIntoView) {
            active.scrollIntoView({ block: 'nearest' });
        }
    });
};

const isOpen = (rowIndex) => openRowIndex.value === rowIndex;

const activeOptionId = (row) => {
    if (!isOpen(row.index)) return undefined;
    const opts = filteredStickers(row);
    const active = opts[activeOptionIdx.value];
    return active ? `stickers-opt-${row.index}-${active.id}` : undefined;
};

const updateDropdownPosition = (rowIndex) => {
    const wrap = comboboxRefs.get(rowIndex);
    if (!wrap) return;
    const input = wrap.querySelector('[role="combobox"]');
    if (!input) return;
    const rect = input.getBoundingClientRect();
    if (rect.bottom < 0 || rect.top > window.innerHeight) {
        closeDropdown();
        return;
    }
    const spaceBelow = window.innerHeight - rect.bottom;
    const spaceAbove = rect.top;
    const width = Math.min(Math.max(rect.width, 220), window.innerWidth - 16);
    const left = Math.min(Math.max(rect.left, 8), window.innerWidth - width - 8);
    const openUp = spaceBelow < 220 && spaceAbove > spaceBelow;
    const maxHeight = Math.max(120, Math.min(240, (openUp ? spaceAbove : spaceBelow) - 16));

    dropdownStyle.value = {
        position: 'fixed',
        left: `${left}px`,
        width: `${width}px`,
        maxHeight: `${maxHeight}px`,
        top: openUp ? 'auto' : `${rect.bottom + 4}px`,
        bottom: openUp ? `${window.innerHeight - rect.top + 4}px` : 'auto',
    };
};

const openDropdown = (rowIndex) => {
    openRowIndex.value = rowIndex;
    activeOptionIdx.value = 0;
    nextTick(() => updateDropdownPosition(rowIndex));
};

const closeDropdown = () => {
    openRowIndex.value = null;
    activeOptionIdx.value = 0;
};

const onStickerQueryInput = (row) => {
    activeOptionIdx.value = 0;
    if (!isOpen(row.index)) {
        openDropdown(row.index);
    } else {
        nextTick(() => updateDropdownPosition(row.index));
    }
};

const toggleSticker = (row, stickerId) => {
    const id = Number(stickerId);
    const idx = row.stickerIds.indexOf(id);
    if (idx === -1) {
        row.stickerIds.push(id);
    } else {
        row.stickerIds.splice(idx, 1);
    }
    row.stickerErrors = [];
    nextTick(() => {
        if (isOpen(row.index)) updateDropdownPosition(row.index);
    });
};

const removeSticker = (row, stickerId) => {
    const id = Number(stickerId);
    row.stickerIds = row.stickerIds.filter((x) => x !== id);
    row.stickerErrors = [];
    nextTick(() => {
        if (isOpen(row.index)) updateDropdownPosition(row.index);
    });
};

const onComboboxKeydown = (event, row) => {
    const opts = filteredStickers(row);

    if (event.key === 'ArrowDown') {
        event.preventDefault();
        if (!isOpen(row.index)) {
            openDropdown(row.index);
        } else if (opts.length > 0) {
            activeOptionIdx.value = (activeOptionIdx.value + 1) % opts.length;
            scrollActiveOptionIntoView(row.index);
        }
        return;
    }

    if (event.key === 'ArrowUp') {
        event.preventDefault();
        if (!isOpen(row.index)) {
            openDropdown(row.index);
        } else if (opts.length > 0) {
            activeOptionIdx.value = (activeOptionIdx.value - 1 + opts.length) % opts.length;
            scrollActiveOptionIntoView(row.index);
        }
        return;
    }

    if (event.key === 'Enter') {
        event.preventDefault();
        if (isOpen(row.index)) {
            const active = opts[activeOptionIdx.value];
            if (active) {
                toggleSticker(row, active.id);
            }
        } else {
            openDropdown(row.index);
        }
        return;
    }

    if (event.key === 'Escape') {
        if (isOpen(row.index)) {
            event.preventDefault();
            event.stopPropagation();
            closeDropdown();
        }
        return;
    }

    if (event.key === 'Backspace') {
        const query = stickerQueries[row.index] || '';
        if (query === '' && row.stickerIds.length > 0) {
            removeSticker(row, row.stickerIds[row.stickerIds.length - 1]);
        }
    }
};

const onComboboxFocusOut = (event, rowIndex) => {
    const wrap = comboboxRefs.get(rowIndex);
    if (!wrap || !wrap.contains(event.relatedTarget)) {
        if (openRowIndex.value === rowIndex) {
            closeDropdown();
        }
    }
};

const handleViewportChange = (event) => {
    if (openRowIndex.value === null) return;
    if (
        event &&
        event.type === 'scroll' &&
        event.target &&
        event.target.classList &&
        event.target.classList.contains('ks-combobox__listbox')
    ) {
        return;
    }
    updateDropdownPosition(openRowIndex.value);
};

const onRowFocusIn = (rowIndex) => {
    editingRowIndex.value = rowIndex;
};

const onRowFocusOut = (event, rowIndex) => {
    if (!event.currentTarget?.contains(event.relatedTarget) && editingRowIndex.value === rowIndex) {
        editingRowIndex.value = null;
    }
};

const handleBeforeUnload = (event) => {
    if (dirtyCount.value > 0 && !isSubmitting.value) {
        event.preventDefault();
        event.returnValue = '';
    }
};

const handleFormSubmit = () => {
    isSubmitting.value = true;
};

onMounted(() => {
    window.addEventListener('scroll', handleViewportChange, true);
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('beforeunload', handleBeforeUnload);
    hostForm = document.querySelector('.ks-scoring-island')?.closest('form') || null;
    if (hostForm) hostForm.addEventListener('submit', handleFormSubmit);
});

onBeforeUnmount(() => {
    window.removeEventListener('scroll', handleViewportChange, true);
    window.removeEventListener('resize', handleViewportChange);
    window.removeEventListener('beforeunload', handleBeforeUnload);
    if (hostForm) hostForm.removeEventListener('submit', handleFormSubmit);
});

const confirmRecalculate = (event) => {
    const msg =
        'Výsledky této série jsou již zveřejněny a dopisy s nálepkami mohly být odeslány. Přepočítání může přidat nebo odebrat nálepky v systému bez odrazu v odeslané poště. Opravdu chcete pokračovat?';
    if (!window.confirm(msg)) {
        event.preventDefault();
    }
};
</script>

<template>
    <div v-if="rows.length === 0" class="ks-empty-state">
        <div class="ks-empty-state__icon" aria-hidden="true">
            <i class="fas fa-inbox fa-2x"></i>
        </div>
        <p class="is-size-5 mb-0">Pro tuto úlohu nikdo žádné řešení <strong>neodevzdal</strong>, takže není co bodovat.</p>
    </div>

    <div v-else class="ks-scoring-island">
        <!-- Management form + complete hidden state for ALL rows (prevents dropping filtered-out rows) -->
        <input type="hidden" name="form-TOTAL_FORMS" :value="management.totalForms" />
        <input type="hidden" name="form-INITIAL_FORMS" :value="management.initialForms" />
        <input type="hidden" name="form-MIN_NUM_FORMS" :value="management.minNum" />
        <input type="hidden" name="form-MAX_NUM_FORMS" :value="management.maxNum" />
        <template v-for="row in rows" :key="'hidden-' + row.index">
            <input type="hidden" :name="'form-' + row.index + '-id'" :value="row.id" />
            <input
                v-if="!visibleRowIndexSet.has(row.index)"
                type="hidden"
                :name="'form-' + row.index + '-score'"
                :value="row.score"
            />
            <input
                v-for="sid in row.stickerIds"
                :key="'sticker-' + row.index + '-' + sid"
                type="hidden"
                :name="'form-' + row.index + '-stickers'"
                :value="sid"
            />
        </template>

        <!-- Search & filter toolbar -->
        <div class="ks-scoring-toolbar mb-4">
            <div class="ks-scoring-toolbar__search">
                <label for="scoring-search" class="is-sr-only">Hledat řešitele</label>
                <div class="control has-icons-left">
                    <input
                        id="scoring-search"
                        v-model="searchQuery"
                        type="search"
                        class="input"
                        placeholder="Hledat řešitele…"
                    />
                    <span class="icon is-left" aria-hidden="true">
                        <i class="fas fa-search"></i>
                    </span>
                </div>
            </div>

            <label class="checkbox ks-scoring-toolbar__toggle">
                <input v-model="onlyUnscored" type="checkbox" />
                <span>Jen neohodnocené</span>
            </label>

            <p class="ks-scoring-toolbar__count ks-text-muted is-size-7 is-tabular-nums" role="status" aria-live="polite">
                Zobrazeno {{ visibleRows.length }} z {{ rows.length }}
            </p>
        </div>

        <!-- Scoring table -->
        <div
            class="table-container ks-scoring-table-wrap"
            tabindex="0"
            role="region"
            aria-label="Bodování řešitelů"
        >
            <table class="table is-fullwidth is-striped is-hoverable is-tabular-nums ks-scoring-table">
                <thead>
                    <tr>
                        <th scope="col" class="ks-scoring-col-name">Řešitel</th>
                        <th scope="col" class="ks-scoring-col-score">Skóre</th>
                        <th scope="col" class="ks-scoring-col-stickers">Nálepky</th>
                    </tr>
                </thead>
                <tbody>
                    <tr v-if="visibleRows.length === 0">
                        <td colspan="3" class="has-text-centered ks-text-muted py-5">
                            Aktuálnímu filtru neodpovídá žádný řešitel.
                        </td>
                    </tr>
                    <tr
                        v-for="row in visibleRows"
                        :key="row.index"
                        :class="{ 'is-dirty': isRowDirty(row) }"
                        @focusin="onRowFocusIn(row.index)"
                        @focusout="onRowFocusOut($event, row.index)"
                    >
                        <th scope="row" class="ks-scoring-name-cell">
                            <a v-if="row.participantProfileUrl" :href="row.participantProfileUrl">{{ row.participantName }}</a>
                            <template v-else>{{ row.participantName }}</template>
                        </th>
                        <td class="ks-scoring-score-cell">
                            <input
                                :id="'id_form-' + row.index + '-score'"
                                type="number"
                                step="0.01"
                                min="0"
                                :max="maxPoints !== null ? maxPoints : undefined"
                                class="input is-tabular-nums ks-scoring-score-input"
                                :class="{ 'is-danger': Boolean(rowScoreError(row)) }"
                                :name="'form-' + row.index + '-score'"
                                :value="row.score"
                                :aria-label="'Body – ' + row.participantName"
                                :aria-invalid="rowScoreError(row) ? 'true' : undefined"
                                :aria-describedby="rowScoreError(row) ? 'score-error-' + row.index : undefined"
                                @input="onScoreInput(row, $event)"
                            />
                            <p
                                v-if="rowScoreError(row)"
                                :id="'score-error-' + row.index"
                                class="help is-danger"
                                role="alert"
                            >
                                {{ rowScoreError(row) }}
                            </p>
                        </td>
                        <td class="ks-scoring-stickers-cell">
                            <div
                                :ref="(el) => setComboboxRef(row.index, el)"
                                class="ks-combobox"
                                @focusout="onComboboxFocusOut($event, row.index)"
                            >
                                <div v-if="selectedStickers(row).length > 0" class="ks-combobox__chips">
                                    <span
                                        v-for="sticker in selectedStickers(row)"
                                        :key="sticker.id"
                                        class="ks-sticker-chip"
                                    >
                                        <span>{{ sticker.label }}</span>
                                        <button
                                            type="button"
                                            class="ks-sticker-chip__remove"
                                            :aria-label="'Odebrat nálepku ' + sticker.label"
                                            @mousedown.prevent
                                            @click="removeSticker(row, sticker.id)"
                                        >
                                            <i class="fas fa-times" aria-hidden="true"></i>
                                        </button>
                                    </span>
                                </div>

                                <input
                                    :id="'stickers-input-' + row.index"
                                    v-model="stickerQueries[row.index]"
                                    type="text"
                                    role="combobox"
                                    autocomplete="off"
                                    class="input ks-combobox__input"
                                    :class="{ 'is-danger': row.stickerErrors.length > 0 }"
                                    placeholder="Přidat nálepku…"
                                    :aria-label="'Nálepky – ' + row.participantName"
                                    :aria-expanded="isOpen(row.index) ? 'true' : 'false'"
                                    :aria-controls="'stickers-listbox-' + row.index"
                                    :aria-activedescendant="activeOptionId(row)"
                                    aria-autocomplete="list"
                                    :aria-invalid="row.stickerErrors.length > 0 ? 'true' : undefined"
                                    @focus="openDropdown(row.index)"
                                    @click="openDropdown(row.index)"
                                    @input="onStickerQueryInput(row)"
                                    @keydown="onComboboxKeydown($event, row)"
                                />

                                <ul
                                    v-show="isOpen(row.index)"
                                    :id="'stickers-listbox-' + row.index"
                                    role="listbox"
                                    aria-multiselectable="true"
                                    class="ks-combobox__listbox"
                                    :style="dropdownStyle"
                                    @mousedown.prevent
                                >
                                    <li v-if="filteredStickers(row).length === 0" class="ks-combobox__empty ks-text-muted">
                                        Žádná nálepka neodpovídá hledání.
                                    </li>
                                    <li
                                        v-for="(sticker, optIdx) in filteredStickers(row)"
                                        :key="sticker.id"
                                        :id="'stickers-opt-' + row.index + '-' + sticker.id"
                                        role="option"
                                        :aria-selected="isSelected(row, sticker.id) ? 'true' : 'false'"
                                        class="ks-combobox__option"
                                        :class="{
                                            'is-active': activeOptionIdx === optIdx,
                                            'is-selected': isSelected(row, sticker.id),
                                        }"
                                        @mouseenter="activeOptionIdx = optIdx"
                                        @click="toggleSticker(row, sticker.id)"
                                    >
                                        <span class="ks-combobox__check" aria-hidden="true">
                                            <i v-if="isSelected(row, sticker.id)" class="fas fa-check"></i>
                                        </span>
                                        <span>{{ sticker.label }}</span>
                                    </li>
                                </ul>
                            </div>

                            <p
                                v-for="err in row.stickerErrors"
                                :key="err"
                                class="help is-danger"
                                role="alert"
                            >
                                {{ err }}
                            </p>
                        </td>
                    </tr>
                </tbody>
            </table>
        </div>

        <!-- Sticky save bar -->
        <div class="ks-sticky-bar">
            <div class="ks-sticky-bar__inner">
                <div class="ks-scoring-bar-meta">
                    <p
                        class="ks-scoring-dirty is-size-7 is-tabular-nums"
                        :class="{ 'is-dirty': dirtyCount > 0 }"
                        role="status"
                        aria-live="polite"
                    >
                        Změněno řešitelů: {{ dirtyCount }}
                    </p>
                    <p class="ks-scoring-note is-size-7">
                        <template v-if="resultsPublished">
                            Výsledky této série jsou již zveřejněny a dopisy mohly být odeslány. Tlačítko <strong>„Uložit a přepočítat nálepky“</strong> je <strong class="has-text-danger">červené</strong>, protože přepočet může přidat nebo odebrat nálepky v systému, aniž by se to projevilo v odeslaných obálkách.
                        </template>
                        <template v-else>
                            Uložení automaticky přepočítá nálepky této série.
                        </template>
                    </p>
                </div>

                <div class="ks-sticky-bar__actions">
                    <button
                        v-if="resultsPublished"
                        type="submit"
                        name="recalculate_stickers"
                        class="button is-outlined is-danger"
                        @click="confirmRecalculate"
                    >
                        <span class="icon" aria-hidden="true"><i class="fas fa-sync-alt"></i></span>
                        <span>Uložit a přepočítat nálepky</span>
                    </button>
                    <button type="submit" class="button is-primary">
                        <span class="icon" aria-hidden="true"><i class="fas fa-save"></i></span>
                        <span>Uložit</span>
                    </button>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.ks-scoring-toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.75rem 1.25rem;
}

.ks-scoring-toolbar__search {
    flex: 1 1 220px;
    max-width: 340px;
}

.ks-scoring-toolbar__toggle {
    display: inline-flex;
    align-items: center;
    gap: 0.45rem;
    font-weight: 500;
    color: var(--ksicht-text-primary);
    cursor: pointer;
    user-select: none;
}

.ks-scoring-toolbar__count {
    margin-inline-start: auto;
    margin-bottom: 0;
}

.ks-scoring-col-name {
    min-width: 180px;
}

.ks-scoring-col-score {
    width: 130px;
    min-width: 110px;
}

.ks-scoring-col-stickers {
    width: 100%;
    min-width: 240px;
}

.ks-scoring-name-cell {
    vertical-align: middle;
    white-space: nowrap;
    font-weight: 600;
    color: var(--ksicht-text-primary);
}

.ks-scoring-table tbody tr.is-dirty > th,
.ks-scoring-table tbody tr.is-dirty > td {
    background-color: var(--ksicht-surface-accent-tint);
}

.ks-scoring-table tbody tr.is-dirty > th {
    box-shadow: inset 3px 0 0 var(--ksicht-brand);
}

.ks-scoring-score-cell,
.ks-scoring-stickers-cell {
    vertical-align: top;
}

.ks-scoring-score-input {
    max-width: 120px;
}

.ks-combobox {
    position: relative;
    display: flex;
    flex-direction: column;
    gap: 0.375rem;
}

.ks-combobox__chips {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
}

.ks-sticker-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.15rem 0.55rem;
    font-size: 0.8125rem;
    font-weight: 500;
    line-height: 1.3;
    border-radius: var(--ksicht-radius-pill);
    background-color: var(--ksicht-surface-accent-soft);
    color: var(--ksicht-text-primary);
    border: 1px solid var(--ksicht-border-accent-soft);
}

.ks-sticker-chip__remove {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.15rem;
    height: 1.15rem;
    padding: 0;
    border: none;
    border-radius: var(--ksicht-radius-pill);
    background: transparent;
    color: var(--ksicht-text-secondary);
    cursor: pointer;
    font-size: 0.7rem;
}

.ks-sticker-chip__remove:hover,
.ks-sticker-chip__remove:focus-visible {
    background-color: var(--ksicht-surface-tint);
    color: var(--ksicht-text-primary);
}

.ks-combobox__input {
    background-color: var(--ksicht-surface);
    color: var(--ksicht-text-primary);
    border-color: var(--ksicht-border-input);
}

.ks-combobox__listbox {
    z-index: 60;
    margin: 0;
    padding: 0.25rem 0;
    list-style: none;
    overflow-y: auto;
    overscroll-behavior: contain;
    background-color: var(--ksicht-surface);
    color: var(--ksicht-text-primary);
    border: 1px solid var(--ksicht-border);
    border-radius: var(--ksicht-radius-md);
    box-shadow: var(--bulma-shadow);
}

.ks-combobox__option {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.45rem 0.75rem;
    font-size: 0.875rem;
    cursor: pointer;
    color: var(--ksicht-text-primary);
}

.ks-combobox__option.is-active {
    background-color: var(--ksicht-surface-accent-tint);
}

.ks-combobox__option.is-selected {
    background-color: var(--ksicht-surface-accent-soft);
    font-weight: 600;
}

.ks-combobox__check {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1rem;
    flex-shrink: 0;
    color: var(--ksicht-brand);
    font-size: 0.75rem;
}

.ks-combobox__empty {
    padding: 0.5rem 0.75rem;
    font-size: 0.875rem;
}

.ks-scoring-bar-meta {
    flex: 1 1 320px;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
}

.ks-scoring-dirty {
    margin: 0;
    font-weight: 600;
    color: var(--ksicht-text-muted);
}

.ks-scoring-dirty.is-dirty {
    color: var(--ksicht-text-primary);
}

.ks-scoring-note {
    margin: 0;
    line-height: 1.4;
    color: var(--ksicht-text-secondary);
}

@media screen and (max-width: 768px) {
    .ks-scoring-toolbar__search {
        max-width: none;
    }

    .ks-scoring-toolbar__count {
        margin-inline-start: 0;
    }
}
</style>
