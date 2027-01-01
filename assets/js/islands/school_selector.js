import { createApp } from 'vue';
import SchoolSelectorIsland from './components/SchoolSelectorIsland.vue';

function mountAllSchoolSelectors() {
    document.querySelectorAll('.js-school-selector-mount').forEach((el) => {
        if (el.dataset.vueMounted === '1') return;
        el.dataset.vueMounted = '1';

        createApp(SchoolSelectorIsland, {
            inputId: el.dataset.inputId || 'id_school',
            searchUrl: el.dataset.searchUrl || '/skoly/hledat/',
            otherValue: el.dataset.otherValue || '--jiná--',
            size: el.dataset.size || '',
            initialName: el.dataset.initialName || '',
            initialCity: el.dataset.initialCity || '',
            initialZip: el.dataset.initialZip || '',
            initialCountry: el.dataset.initialCountry || '',
        }).mount(el);
    });
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountAllSchoolSelectors);
} else {
    mountAllSchoolSelectors();
}
