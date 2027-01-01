import { createApp } from 'vue';

export function mountIsland(mountId, dataId, Component) {
    const el = document.getElementById(mountId);
    const dataEl = document.getElementById(dataId);
    if (!el || !dataEl) return null;

    let initialData;
    try {
        initialData = JSON.parse(dataEl.textContent);
    } catch (e) {
        return null;
    }

    const app = createApp(Component, { initialData });
    app.mount(el);
    return app;
}
