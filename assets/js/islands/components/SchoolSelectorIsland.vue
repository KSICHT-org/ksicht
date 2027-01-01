<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue';

const props = defineProps({
    inputId: { type: String, required: true },
    searchUrl: { type: String, required: true },
    otherValue: { type: String, default: '--jiná--' },
    size: { type: String, default: '' },
    initialName: { type: String, default: '' },
    initialCity: { type: String, default: '' },
    initialZip: { type: String, default: '' },
    initialCountry: { type: String, default: '' },
});

const rootRef = ref(null);
const inputRef = ref(null);
const listboxRef = ref(null);

const hiddenInput = ref(null);
const selectedValue = ref('');
const selectedLabel = ref('');
const query = ref('');
const isOpen = ref(false);
const isLoading = ref(false);
const loadError = ref('');
const groups = ref([]);
const activeIndex = ref(-1);

let debounceTimer = null;
let abortController = null;

const listboxId = computed(() => `${props.inputId}_listbox`);
const searchInputId = computed(() => `${props.inputId}_search`);
const isSmall = computed(() => props.size === 'small');

const flatOptions = computed(() => {
    const list = [];
    for (const group of groups.value) {
        for (const item of group.items) {
            list.push({
                kind: 'school',
                id: item.id,
                name: item.name,
                city: item.city,
                zip_code: item.zip_code,
                country: item.country,
                displayLabel: `${item.city} | ${item.name}`,
            });
        }
    }
    list.push({
        kind: 'other',
        id: props.otherValue,
        name: 'Jiná škola',
        city: 'Zadat školu ručně',
        zip_code: '',
        country: '',
        displayLabel: 'Jiná škola',
    });
    return list;
});

const optionIndexMap = computed(() => {
    const map = new Map();
    flatOptions.value.forEach((opt, idx) => map.set(opt.id, idx));
    return map;
});

function optionIndex(optionId) {
    return optionIndexMap.value.get(optionId) ?? -1;
}

function toggleAltFields(show) {
    const scope = hiddenInput.value?.form || document;
    const selectors = [
        '#id_school_alt_name',
        '#id_school_alt_street',
        '#id_school_alt_zip_code',
        '#id_school_alt_city',
    ];
    selectors.forEach((sel) => {
        const el = scope.querySelector(sel);
        const col = el && el.closest('.column');
        if (col) col.classList.toggle('is-hidden', !show);
    });
    scope.querySelectorAll('.js-school-alt-field').forEach((col) => {
        col.classList.toggle('is-hidden', !show);
    });
}

function syncHiddenInput(val, label, emitChange = true) {
    selectedValue.value = val;
    selectedLabel.value = label;
    if (hiddenInput.value) {
        const prev = hiddenInput.value.value;
        hiddenInput.value.value = val;
        hiddenInput.value.setAttribute('data-display-label', label);
        if (emitChange && prev !== val) {
            hiddenInput.value.dispatchEvent(new Event('change', { bubbles: true }));
        }
    }
    toggleAltFields(val === props.otherValue);
}

function cancelPendingFetch() {
    if (debounceTimer) {
        clearTimeout(debounceTimer);
        debounceTimer = null;
    }
    if (abortController) {
        abortController.abort();
        abortController = null;
    }
    isLoading.value = false;
}

async function fetchSchools(q) {
    if (abortController) abortController.abort();
    const myController = new AbortController();
    abortController = myController;
    isLoading.value = true;
    loadError.value = '';

    try {
        const sep = props.searchUrl.includes('?') ? '&' : '?';
        const url = `${props.searchUrl}${sep}q=${encodeURIComponent(q.trim())}`;
        const resp = await fetch(url, {
            credentials: 'same-origin',
            signal: myController.signal,
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        if (abortController !== myController) return;
        groups.value = Array.isArray(data.groups) ? data.groups : [];
        activeIndex.value = flatOptions.value.length > 0 ? 0 : -1;
    } catch (err) {
        if (err && err.name === 'AbortError') return;
        if (abortController !== myController) return;
        loadError.value = 'Nepodařilo se načíst seznam škol.';
        groups.value = [];
    } finally {
        if (abortController === myController) {
            isLoading.value = false;
            abortController = null;
        }
    }
}

function scheduleFetch(q) {
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
        debounceTimer = null;
        fetchSchools(q);
    }, 180);
}

function openDropdown() {
    if (isOpen.value) return;
    isOpen.value = true;
    if (groups.value.length === 0 && !isLoading.value) {
        fetchSchools(query.value === selectedLabel.value ? '' : query.value);
    }
}

function closeDropdown(restore = true) {
    cancelPendingFetch();
    isOpen.value = false;
    activeIndex.value = -1;
    if (restore) {
        query.value = selectedLabel.value;
    }
}

function onInput(event) {
    const val = event.target.value;
    query.value = val;
    if (!isOpen.value) isOpen.value = true;
    if (!val.trim() && selectedValue.value) {
        syncHiddenInput('', '');
    }
    scheduleFetch(val);
}

function selectOption(opt) {
    cancelPendingFetch();
    syncHiddenInput(opt.id, opt.displayLabel, true);
    query.value = opt.displayLabel;
    isOpen.value = false;
    activeIndex.value = -1;
}

function clearSelection() {
    cancelPendingFetch();
    syncHiddenInput('', '', true);
    query.value = '';
    groups.value = [];
    activeIndex.value = -1;
    nextTick(() => {
        if (inputRef.value) inputRef.value.focus();
        isOpen.value = true;
        fetchSchools('');
    });
}

function scrollActiveIntoView() {
    nextTick(() => {
        if (!listboxRef.value || activeIndex.value < 0) return;
        const el = listboxRef.value.querySelector(`[data-opt-idx="${activeIndex.value}"]`);
        if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
    });
}

function onKeydown(event) {
    if (event.key === 'ArrowDown') {
        event.preventDefault();
        if (!isOpen.value) {
            openDropdown();
            return;
        }
        const total = flatOptions.value.length;
        if (total === 0) return;
        activeIndex.value = (activeIndex.value + 1) % total;
        scrollActiveIntoView();
    } else if (event.key === 'ArrowUp') {
        event.preventDefault();
        if (!isOpen.value) {
            openDropdown();
            return;
        }
        const total = flatOptions.value.length;
        if (total === 0) return;
        activeIndex.value = activeIndex.value <= 0 ? total - 1 : activeIndex.value - 1;
        scrollActiveIntoView();
    } else if (event.key === 'Enter' && isOpen.value) {
        if (debounceTimer || isLoading.value) {
            event.preventDefault();
            return;
        }
        if (activeIndex.value >= 0 && activeIndex.value < flatOptions.value.length) {
            event.preventDefault();
            selectOption(flatOptions.value[activeIndex.value]);
        }
    } else if (event.key === 'Escape' && isOpen.value) {
        event.preventDefault();
        closeDropdown(true);
    } else if (event.key === 'Tab') {
        closeDropdown(true);
    }
}

function onFocus() {
    openDropdown();
    if (inputRef.value && selectedLabel.value && query.value === selectedLabel.value) {
        inputRef.value.select();
    }
}

function onOutsideClick(event) {
    if (rootRef.value && !rootRef.value.contains(event.target)) {
        closeDropdown(true);
    }
}

onMounted(() => {
    hiddenInput.value = document.getElementById(props.inputId);
    const initialVal = hiddenInput.value ? hiddenInput.value.value : '';

    if (initialVal === props.otherValue) {
        syncHiddenInput(props.otherValue, 'Jiná škola', false);
        query.value = 'Jiná škola';
    } else if (initialVal && props.initialName) {
        const label = props.initialCity
            ? `${props.initialCity} | ${props.initialName}`
            : props.initialName;
        syncHiddenInput(initialVal, label, false);
        query.value = label;
    } else {
        toggleAltFields(false);
    }

    document.addEventListener('click', onOutsideClick);
});

onBeforeUnmount(() => {
    document.removeEventListener('click', onOutsideClick);
    if (debounceTimer) clearTimeout(debounceTimer);
    if (abortController) abortController.abort();
});
</script>

<template>
    <div ref="rootRef" class="ks-school-selector dropdown is-fullwidth" :class="{ 'is-active': isOpen }">
        <div class="dropdown-trigger is-fullwidth">
            <div class="control is-expanded" :class="{ 'has-icons-right': selectedValue || isLoading, 'is-loading': isLoading }">
                <input
                    ref="inputRef"
                    :id="searchInputId"
                    type="text"
                    class="input"
                    :class="{ 'is-small': isSmall }"
                    :value="query"
                    placeholder="Začni psát název školy nebo město…"
                    autocomplete="off"
                    role="combobox"
                    :aria-expanded="isOpen ? 'true' : 'false'"
                    aria-autocomplete="list"
                    :aria-controls="listboxId"
                    :aria-activedescendant="activeIndex >= 0 ? `${inputId}_opt_${activeIndex}` : undefined"
                    @focus="onFocus"
                    @input="onInput"
                    @keydown="onKeydown"
                >
                <button
                    v-if="selectedValue && !isLoading"
                    type="button"
                    class="icon is-right ks-school-clear"
                    :class="{ 'is-small': isSmall }"
                    aria-label="Zrušit výběr školy"
                    @mousedown.prevent.stop
                    @click.stop.prevent="clearSelection"
                >
                    <i class="fas fa-times" aria-hidden="true"></i>
                </button>
            </div>
        </div>

        <div
            class="dropdown-menu ks-school-menu"
            :id="listboxId"
            role="listbox"
            aria-label="Výběr školy"
        >
            <div class="dropdown-content ks-school-content-wrap">
                <div ref="listboxRef" class="ks-school-content">
                    <p v-if="loadError" class="dropdown-item has-text-danger is-size-7">
                        {{ loadError }}
                    </p>
                    <p v-else-if="!isLoading && groups.length === 0" class="dropdown-item ks-text-muted is-size-7">
                        Žádná škola neodpovídá hledání.
                    </p>

                    <template v-for="group in groups" :key="group.country">
                        <div class="dropdown-item ks-school-group-label is-size-7 has-text-weight-semibold">
                            {{ group.label }}
                        </div>
                        <button
                            v-for="item in group.items"
                            :key="item.id"
                            :id="`${inputId}_opt_${optionIndex(item.id)}`"
                            :data-opt-idx="optionIndex(item.id)"
                            type="button"
                            role="option"
                            class="dropdown-item ks-school-option"
                            :class="{
                                'is-active': optionIndex(item.id) === activeIndex,
                                'is-selected': selectedValue === item.id,
                            }"
                            :aria-selected="selectedValue === item.id ? 'true' : 'false'"
                            @mousedown.prevent="selectOption({
                                id: item.id,
                                displayLabel: `${item.city} | ${item.name}`,
                            })"
                            @mouseenter="activeIndex = optionIndex(item.id)"
                        >
                            <span class="ks-school-option-name has-text-weight-semibold">{{ item.name }}</span>
                            <span class="ks-school-option-meta is-size-7">{{ item.city }}<template v-if="item.zip_code"> · {{ item.zip_code }}</template></span>
                        </button>
                    </template>
                </div>

                <hr class="dropdown-divider my-1">
                <button
                    :id="`${inputId}_opt_${optionIndex(otherValue)}`"
                    :data-opt-idx="optionIndex(otherValue)"
                    type="button"
                    role="option"
                    class="dropdown-item ks-school-option"
                    :class="{
                        'is-active': optionIndex(otherValue) === activeIndex,
                        'is-selected': selectedValue === otherValue,
                    }"
                    :aria-selected="selectedValue === otherValue ? 'true' : 'false'"
                    @mousedown.prevent="selectOption({ id: otherValue, displayLabel: 'Jiná škola' })"
                    @mouseenter="activeIndex = optionIndex(otherValue)"
                >
                    <span class="ks-school-option-name has-text-weight-semibold">Jiná škola</span>
                    <span class="ks-school-option-meta is-size-7">Zadat školu ručně</span>
                </button>
            </div>
        </div>
    </div>
</template>

<style scoped>
.ks-school-selector,
.ks-school-selector .dropdown-trigger {
    width: 100%;
    display: block;
}

.ks-school-selector.is-active {
    position: relative;
    z-index: 45;
}

.ks-school-menu {
    width: 100%;
    min-width: 100%;
    z-index: 45;
}

.ks-school-content-wrap {
    padding-top: 0.25rem;
    padding-bottom: 0.25rem;
}

.ks-school-content {
    max-height: 15.5rem;
    overflow-y: auto;
    overscroll-behavior: contain;
}

.ks-school-group-label {
    text-transform: uppercase;
    letter-spacing: 0.04em;
    opacity: 0.7;
    padding-top: 0.4rem;
    padding-bottom: 0.15rem;
    pointer-events: none;
}

.ks-school-option {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    text-align: left;
    width: 100%;
    border: 0;
    cursor: pointer;
    line-height: 1.3;
    padding-top: 0.45rem;
    padding-bottom: 0.45rem;
    white-space: normal;
    color: var(--bulma-text-strong);
}

.ks-school-option:not(.is-active):not(:hover) {
    background-color: transparent;
}

.ks-school-option.is-active,
.ks-school-option:hover {
    background-color: var(--ksicht-surface-accent-soft);
    color: var(--ksicht-brand);
}

.ks-school-option.is-selected {
    box-shadow: inset 3px 0 0 var(--ksicht-brand);
}

.ks-school-option-meta {
    opacity: 0.75;
    margin-top: 0.1rem;
}

/* Higher specificity than Bulma's .control.has-icons-right .icon { pointer-events: none }. */
.ks-school-selector .control.has-icons-right .ks-school-clear.icon {
    border: 0;
    background: transparent;
    pointer-events: auto;
    z-index: 5;
    cursor: pointer;
    color: inherit;
    opacity: 0.65;
}

.ks-school-selector .control.has-icons-right .ks-school-clear.icon:hover {
    opacity: 1;
}
</style>
