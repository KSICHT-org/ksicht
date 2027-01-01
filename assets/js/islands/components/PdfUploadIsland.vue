<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue';

const props = defineProps({
    initialData: {
        type: Object,
        required: true,
    },
});

const csrfToken = ref('');
const inputRefs = new Map();
const formRefs = new Map();
const replacingTasks = reactive({});
const selectedFiles = reactive({});
const clientErrors = reactive({});
const draggingTaskId = ref(null);
const dragDepth = reactive({});
const submittingTaskId = ref(null);

const maxFileSize = computed(() => Number(props.initialData.maxFileSize) || 2 * 1024 * 1024);
const maxFileSizeLabel = computed(() => formatSize(maxFileSize.value));
const tasks = computed(() => props.initialData.tasks || []);

function readCsrfToken() {
    const mountEl = document.getElementById('pdf-upload-island');
    if (mountEl?.dataset?.csrfToken) return mountEl.dataset.csrfToken;
    const hidden = document.querySelector('input[name="csrfmiddlewaretoken"]');
    return hidden?.value || '';
}

function handlePageShow() {
    submittingTaskId.value = null;
}

onMounted(() => {
    csrfToken.value = readCsrfToken();
    window.addEventListener('pageshow', handlePageShow);
});

onBeforeUnmount(() => {
    window.removeEventListener('pageshow', handlePageShow);
});

function setInputRef(taskId, el) {
    if (el) inputRefs.set(taskId, el);
    else inputRefs.delete(taskId);
}

function setFormRef(taskId, el) {
    if (el) formRefs.set(taskId, el);
    else formRefs.delete(taskId);
}

function submitUrl(task) {
    const base = props.initialData.submitBaseUrl || '';
    const sep = base.includes('?') ? '&' : '?';
    return `${base}${sep}task_id=${encodeURIComponent(task.id)}`;
}

function formatSize(bytes) {
    if (bytes >= 1024 * 1024) {
        const value = bytes / (1024 * 1024);
        const formatted = value % 1 === 0 ? String(value) : value.toFixed(1).replace('.', ',');
        return `${formatted} MB`;
    }
    if (bytes >= 1024) {
        const value = bytes / 1024;
        const formatted = value.toFixed(1).replace(/\.0$/, '').replace('.', ',');
        return `${formatted} kB`;
    }
    return `${bytes} B`;
}

function formatPoints(points) {
    const num = Number(points);
    if (!Number.isFinite(num)) return '0 b.';
    if (Number.isInteger(num)) return `${num} b.`;
    return `${String(num).replace('.', ',')} b.`;
}

function validateFile(file) {
    const isPdfExt = file.name.toLowerCase().endsWith('.pdf');
    const isAllowedMime = !file.type || file.type === 'application/pdf' || file.type === 'application/octet-stream';
    if (!isPdfExt || !isAllowedMime) {
        return 'Vyber soubor ve formátu PDF (přípona .pdf).';
    }
    if (file.size === 0) {
        return 'Vybraný soubor je prázdný.';
    }
    if (file.size > maxFileSize.value) {
        return `Soubor je příliš velký (${formatSize(file.size)}). Maximální povolená velikost je ${maxFileSizeLabel.value}.`;
    }
    return '';
}

function assignFileToInput(taskId, file) {
    const input = inputRefs.get(taskId);
    if (!input) return false;
    if (!file) {
        input.value = '';
        return true;
    }
    if (typeof DataTransfer === 'undefined') {
        return false;
    }
    const dt = new DataTransfer();
    dt.items.add(file);
    input.files = dt.files;
    return input.files.length > 0;
}

function handlePickedFile(taskId, file, fromDrop = false) {
    if (!file) return;

    const error = validateFile(file);
    if (error) {
        clientErrors[taskId] = error;
        delete selectedFiles[taskId];
        assignFileToInput(taskId, null);
        return;
    }

    if (fromDrop && !assignFileToInput(taskId, file)) {
        clientErrors[taskId] = 'Přetažení v tomto prohlížeči není podporováno – použij tlačítko „Vybrat PDF“.';
        delete selectedFiles[taskId];
        return;
    }

    clientErrors[taskId] = '';
    selectedFiles[taskId] = file;
    if (!csrfToken.value) {
        csrfToken.value = readCsrfToken();
    }
    submittingTaskId.value = taskId;
    nextTick(() => {
        const form = formRefs.get(taskId);
        if (form) form.submit();
    });
}

function onFileChange(taskId, event) {
    const file = event.target?.files?.[0] || null;
    handlePickedFile(taskId, file, false);
}

function onDragEnter(taskId) {
    dragDepth[taskId] = (dragDepth[taskId] || 0) + 1;
    draggingTaskId.value = taskId;
}

function onDragOver(taskId) {
    draggingTaskId.value = taskId;
}

function onDragLeave(taskId) {
    dragDepth[taskId] = Math.max(0, (dragDepth[taskId] || 0) - 1);
    if (dragDepth[taskId] === 0 && draggingTaskId.value === taskId) {
        draggingTaskId.value = null;
    }
}

function onDrop(taskId, event) {
    dragDepth[taskId] = 0;
    draggingTaskId.value = null;
    const file = event.dataTransfer?.files?.[0] || null;
    handlePickedFile(taskId, file, true);
}

function openFilePicker(taskId) {
    const input = inputRefs.get(taskId);
    if (input) input.click();
}

function onDropzoneClick(taskId, event) {
    if (event.target.closest('button, a, input, label')) return;
    openFilePicker(taskId);
}

function toggleReplace(taskId, open) {
    replacingTasks[taskId] = open;
    clientErrors[taskId] = '';
    if (!open) {
        delete selectedFiles[taskId];
        assignFileToInput(taskId, null);
    }
}
</script>

<template>
    <div class="ks-upload-list">
        <article
            v-for="task in tasks"
            :key="task.id"
            class="card mb-4 ks-upload-card"
        >
            <div class="card-header p-3 px-4 ks-upload-card__header">
                <div class="is-flex is-align-items-center is-flex-wrap-wrap is-gap-2">
                    <span class="tag is-link is-rounded has-text-weight-bold">
                        {{ task.nr }}. úloha
                    </span>
                    <span class="tag is-info is-light is-rounded has-text-weight-semibold is-tabular-nums">
                        <i class="fas fa-star mr-1" aria-hidden="true"></i>{{ formatPoints(task.points) }}
                    </span>
                    <h2 class="title is-5 mb-0 has-text-weight-bold ks-upload-card__title">
                        {{ task.title }}
                    </h2>
                </div>
            </div>

            <div class="card-content p-4">
                <!-- Submitted file card (shown when a submission exists) -->
                <div
                    v-if="task.submission"
                    class="ks-upload-submitted"
                    :class="{ 'mb-3': replacingTasks[task.id] }"
                >
                    <div class="is-flex is-align-items-center ks-upload-preview__info">
                        <span class="icon is-medium mr-3 is-flex-shrink-0 has-text-success">
                            <i class="fas fa-file-pdf fa-lg" aria-hidden="true"></i>
                        </span>
                        <div class="ks-upload-preview__meta">
                            <p class="has-text-weight-semibold mb-0 ks-upload-preview__name">
                                <a
                                    :href="task.submission.url"
                                    target="_blank"
                                    rel="noopener"
                                >{{ task.submission.filename }}</a>
                            </p>
                            <p class="is-size-7 ks-text-muted mb-0">
                                Řešení je odevzdáno
                            </p>
                        </div>
                    </div>

                    <div class="buttons mb-0 is-flex-shrink-0">
                        <button
                            type="button"
                            class="button is-link is-outlined is-small is-rounded"
                            :aria-expanded="String(Boolean(replacingTasks[task.id]))"
                            @click="toggleReplace(task.id, !replacingTasks[task.id])"
                        >
                            <span class="icon is-small" aria-hidden="true"><i class="fas fa-sync-alt"></i></span>
                            <span>{{ replacingTasks[task.id] ? 'Zavřít' : 'Nahradit' }}</span>
                        </button>
                        <a
                            v-if="task.submission.canDelete"
                            class="button is-danger is-outlined is-small is-rounded"
                            :href="task.submission.deleteUrl"
                        >
                            <span class="icon is-small" aria-hidden="true"><i class="fas fa-trash-alt"></i></span>
                            <span>Zrušit odevzdání</span>
                        </a>
                    </div>
                </div>

                <!-- Auto-uploading compact dropzone (shown when no submission yet OR user clicked Nahradit) -->
                <form
                    v-if="!task.submission || replacingTasks[task.id]"
                    :ref="(el) => setFormRef(task.id, el)"
                    method="post"
                    :action="submitUrl(task)"
                    enctype="multipart/form-data"
                    novalidate
                >
                    <input type="hidden" name="csrfmiddlewaretoken" :value="csrfToken">

                    <div
                        class="ks-dropzone"
                        :class="{
                            'is-dragging': draggingTaskId === task.id,
                            'has-error': Boolean(clientErrors[task.id] || (task.errors && task.errors.length)),
                        }"
                        @click="onDropzoneClick(task.id, $event)"
                        @dragenter.prevent="onDragEnter(task.id)"
                        @dragover.prevent="onDragOver(task.id)"
                        @dragleave.prevent="onDragLeave(task.id)"
                        @drop.prevent="onDrop(task.id, $event)"
                    >
                        <input
                            :id="`id_upload_file_${task.id}`"
                            :ref="(el) => setInputRef(task.id, el)"
                            class="ks-dropzone__input"
                            type="file"
                            :name="task.fieldName"
                            :aria-label="`Vybrat PDF soubor – ${task.nr}. úloha ${task.title}`"
                            accept="application/pdf,.pdf"
                            @change="onFileChange(task.id, $event)"
                        >

                        <template v-if="submittingTaskId === task.id && selectedFiles[task.id]">
                            <div class="is-flex is-align-items-center ks-upload-preview__info">
                                <span class="icon is-medium mr-3 is-flex-shrink-0 has-text-link">
                                    <i class="fas fa-spinner fa-spin fa-lg" aria-hidden="true"></i>
                                </span>
                                <div class="ks-upload-preview__meta">
                                    <p class="has-text-weight-semibold mb-0 ks-upload-preview__name">
                                        {{ selectedFiles[task.id].name }}
                                    </p>
                                    <p class="is-size-7 ks-text-muted mb-0 is-tabular-nums">
                                        {{ formatSize(selectedFiles[task.id].size) }} · nahrávám…
                                    </p>
                                </div>
                            </div>
                        </template>

                        <template v-else>
                            <div class="is-flex is-align-items-center ks-dropzone__copy">
                                <span class="icon is-medium mr-3 is-flex-shrink-0 ks-dropzone__icon">
                                    <i class="fas fa-file-pdf fa-lg" aria-hidden="true"></i>
                                </span>
                                <div>
                                    <p class="has-text-weight-semibold is-size-6 mb-0">
                                        Přetáhni PDF soubor sem nebo vyber z počítače
                                    </p>
                                    <p class="is-size-7 ks-text-muted mb-0">
                                        Max. {{ maxFileSizeLabel }} · pouze PDF · nahraje se automaticky
                                    </p>
                                </div>
                            </div>

                            <button
                                type="button"
                                class="button is-link is-outlined is-small is-rounded is-flex-shrink-0"
                                @click="openFilePicker(task.id)"
                            >
                                <span class="icon is-small" aria-hidden="true"><i class="fas fa-upload"></i></span>
                                <span>Vybrat PDF</span>
                            </button>
                        </template>
                    </div>

                    <p
                        v-if="clientErrors[task.id]"
                        class="help is-danger mt-2"
                        role="alert"
                    >
                        <i class="fas fa-exclamation-circle mr-1" aria-hidden="true"></i>
                        {{ clientErrors[task.id] }}
                    </p>
                </form>

                <div
                    v-if="task.errors && task.errors.length"
                    class="mt-2"
                    role="alert"
                >
                    <p
                        v-for="(err, idx) in task.errors"
                        :key="idx"
                        class="help is-danger"
                    >
                        <i class="fas fa-exclamation-circle mr-1" aria-hidden="true"></i>
                        {{ err }}
                    </p>
                </div>
            </div>
        </article>
    </div>
</template>

<style scoped>
.ks-upload-card {
    overflow: hidden;
}

.ks-upload-card__header {
    background-color: var(--ksicht-surface-subtle);
    border-bottom: 1px solid var(--ksicht-border);
}

.ks-upload-card__title {
    color: var(--ksicht-text-primary);
}

.ks-upload-submitted {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    padding: 0.85rem 1rem;
    border: 1px solid var(--ksicht-border);
    border-radius: var(--ksicht-radius-md);
    background-color: var(--ksicht-surface-subtle);
}

.ks-dropzone {
    position: relative;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    text-align: start;
    padding: 0.85rem 1rem;
    border: 2px dashed var(--ksicht-border-input);
    border-radius: var(--ksicht-radius-md);
    background-color: var(--ksicht-surface-subtle);
    color: var(--ksicht-text-primary);
    cursor: pointer;
    transition: border-color 150ms ease-out, background-color 150ms ease-out;
}

.ks-dropzone:hover,
.ks-dropzone.is-dragging {
    border-color: var(--ksicht-border-accent-soft);
    background-color: var(--ksicht-surface-accent-tint);
}

.ks-dropzone:focus-within {
    outline: 2px solid var(--ksicht-brand);
    outline-offset: 2px;
}

.ks-dropzone.has-error {
    border-color: var(--bulma-danger);
}

.ks-dropzone__copy {
    min-width: 0;
    flex: 1 1 220px;
}

.ks-dropzone__input {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
}

.ks-dropzone__icon {
    color: var(--ksicht-text-muted);
}

.ks-dropzone.is-dragging .ks-dropzone__icon {
    color: var(--ksicht-brand);
}

.ks-upload-preview__info {
    min-width: 0;
    flex: 1 1 200px;
}

.ks-upload-preview__meta {
    min-width: 0;
}

.ks-upload-preview__name {
    overflow-wrap: anywhere;
    word-break: break-word;
    color: var(--ksicht-text-primary);
}
</style>
