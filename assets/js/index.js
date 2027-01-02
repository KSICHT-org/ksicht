// Import CSS bundle.
require('../sass/main.scss');

const THEME_STORAGE_KEY = 'ksicht-theme';
const VALID_PREFS = ['system', 'light', 'dark'];
const THEME_ICON_CLASS = {
    system: 'fa-circle-half-stroke',
    light: 'fa-sun',
    dark: 'fa-moon',
};
const THEME_LABELS = {
    system: 'Barevný motiv: Systém',
    light: 'Barevný motiv: Světlý',
    dark: 'Barevný motiv: Tmavý',
};

function getSavedThemePref() {
    try {
        const saved = localStorage.getItem(THEME_STORAGE_KEY);
        return VALID_PREFS.includes(saved) ? saved : 'system';
    } catch (e) {
        return 'system';
    }
}

function resolveTheme(pref, mql) {
    if (pref === 'light' || pref === 'dark') return pref;
    return mql && mql.matches ? 'dark' : 'light';
}

function applyTheme(pref, mql, suppressTransitions) {
    const effective = resolveTheme(pref, mql);
    const root = document.documentElement;

    if (suppressTransitions) {
        root.classList.add('is-theme-switching');
        void root.offsetHeight;
    }

    root.setAttribute('data-theme', effective);
    root.setAttribute('data-theme-preference', pref);

    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
        meta.setAttribute('content', effective === 'dark' ? '#14161a' : '#ffffff');
    }

    document.querySelectorAll('[data-theme-option]').forEach((btn) => {
        const active = btn.getAttribute('data-theme-option') === pref;
        btn.setAttribute('aria-checked', String(active));
    });

    const iconClass = THEME_ICON_CLASS[pref] || THEME_ICON_CLASS.system;
    const label = THEME_LABELS[pref] || THEME_LABELS.system;
    document.querySelectorAll('[data-theme-trigger]').forEach((trigger) => {
        trigger.setAttribute('aria-label', label);
        trigger.setAttribute('title', label);
        const icon = trigger.querySelector('[data-theme-trigger-icon]');
        if (icon) {
            icon.className = `fas ${iconClass} theme-popover__icon`;
        }
    });

    if (suppressTransitions) {
        requestAnimationFrame(() => {
            root.classList.remove('is-theme-switching');
        });
    }
}

function closeThemePopovers(except) {
    document.querySelectorAll('[data-theme-popover]').forEach((wrap) => {
        if (wrap === except) return;
        const trigger = wrap.querySelector('[data-theme-trigger]');
        const menu = wrap.querySelector('.theme-popover__menu');
        if (trigger) trigger.setAttribute('aria-expanded', 'false');
        if (menu) menu.hidden = true;
    });
}

function initThemeSwitcher() {
    const mql = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
    applyTheme(getSavedThemePref(), mql, false);

    document.querySelectorAll('[data-theme-popover]').forEach((wrap) => {
        const trigger = wrap.querySelector('[data-theme-trigger]');
        const menu = wrap.querySelector('.theme-popover__menu');
        if (!trigger || !menu) return;

        trigger.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            const willOpen = menu.hidden;
            closeThemePopovers(willOpen ? wrap : null);
            if (willOpen) {
                document.querySelectorAll('.navbar-item.has-dropdown.is-active').forEach(closeDropdown);
            }
            menu.hidden = !willOpen;
            trigger.setAttribute('aria-expanded', String(willOpen));
        });

        wrap.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && !menu.hidden) {
                menu.hidden = true;
                trigger.setAttribute('aria-expanded', 'false');
                trigger.focus();
                return;
            }
            if (menu.hidden) return;
            const opts = Array.from(menu.querySelectorAll('[data-theme-option]'));
            if (!opts.length) return;
            if (e.key === 'ArrowDown' || e.key === 'ArrowRight' || e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
                e.preventDefault();
                const cur = opts.indexOf(document.activeElement);
                const dir = (e.key === 'ArrowDown' || e.key === 'ArrowRight') ? 1 : -1;
                const next = cur === -1 ? 0 : (cur + dir + opts.length) % opts.length;
                opts[next].focus();
            }
        });
    });

    document.querySelectorAll('[data-theme-option]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const pref = btn.getAttribute('data-theme-option');
            if (!VALID_PREFS.includes(pref)) return;
            try {
                localStorage.setItem(THEME_STORAGE_KEY, pref);
            } catch (e) {}
            const wrap = btn.closest('[data-theme-popover]');
            const trigger = wrap ? wrap.querySelector('[data-theme-trigger]') : null;
            applyTheme(pref, mql, true);
            closeThemePopovers(null);
            if (trigger) trigger.focus();
        });
    });

    document.addEventListener('click', (e) => {
        if (!e.target.closest('[data-theme-popover]')) {
            closeThemePopovers(null);
        }
    });

    if (mql && typeof mql.addEventListener === 'function') {
        mql.addEventListener('change', () => {
            if (getSavedThemePref() === 'system') {
                applyTheme('system', mql, true);
            }
        });
    }
}

function closeDropdown(item) {
    item.classList.remove('is-active');
    const trigger = item.querySelector('.navbar-link[aria-expanded]');
    if (trigger) trigger.setAttribute('aria-expanded', 'false');
}

function initNavbar() {
    const burgers = document.querySelectorAll('.navbar-burger[data-target]');
    burgers.forEach((burger) => {
        const targetId = burger.getAttribute('data-target');
        const menu = targetId ? document.getElementById(targetId) : null;
        if (!menu) return;

        burger.addEventListener('click', () => {
            const isOpen = menu.classList.toggle('is-active');
            burger.classList.toggle('is-active', isOpen);
            burger.setAttribute('aria-expanded', String(isOpen));
        });
    });

    const dropdowns = document.querySelectorAll('.navbar-item.has-dropdown');
    dropdowns.forEach((item) => {
        const trigger = item.querySelector('.navbar-link[aria-expanded]');
        if (!trigger) return;

        trigger.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            const willOpen = !item.classList.contains('is-active');
            dropdowns.forEach((other) => {
                if (other !== item) closeDropdown(other);
            });
            if (willOpen) closeThemePopovers(null);
            item.classList.toggle('is-active', willOpen);
            trigger.setAttribute('aria-expanded', String(willOpen));
        });

        item.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && item.classList.contains('is-active')) {
                closeDropdown(item);
                trigger.focus();
            }
        });
    });

    document.addEventListener('click', (e) => {
        dropdowns.forEach((item) => {
            if (!item.contains(e.target)) closeDropdown(item);
        });
    });

    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape') return;
        burgers.forEach((burger) => {
            if (burger.classList.contains('is-active')) {
                const targetId = burger.getAttribute('data-target');
                const menu = targetId ? document.getElementById(targetId) : null;
                if (menu) menu.classList.remove('is-active');
                burger.classList.remove('is-active');
                burger.setAttribute('aria-expanded', 'false');
                burger.focus();
            }
        });
    });
}

function initUploadFields() {
    document.querySelectorAll('.file').forEach((uploadField) => {
        const input = uploadField.querySelector('.file-input');
        const filename = uploadField.querySelector('.file-name');
        if (!input || !filename) return;

        const update = () => {
            if (input.files && input.files.length) {
                filename.textContent = input.files[0].name;
                uploadField.classList.add('has-name');
                filename.classList.remove('is-hidden');
            } else {
                filename.textContent = '';
                uploadField.classList.remove('has-name');
                filename.classList.add('is-hidden');
            }
        };

        input.addEventListener('change', update);
        update();
    });
}

function initSubmitOnce() {
    const forms = Array.from(document.querySelectorAll('[data-submit-once] form, form[data-submit-once]'));
    if (!forms.length) return;

    const resetForm = (form) => {
        delete form.dataset.submitting;
        form.querySelectorAll('button[type="submit"], input[type="submit"]').forEach((btn) => {
            btn.disabled = false;
            btn.classList.remove('is-loading');
        });
    };

    forms.forEach((form) => {
        form.addEventListener('submit', (e) => {
            if (e.defaultPrevented) return;
            if (form.dataset.submitting === '1') {
                e.preventDefault();
                return;
            }
            form.dataset.submitting = '1';
            const buttons = form.querySelectorAll('button[type="submit"], input[type="submit"]');
            buttons.forEach((btn) => btn.classList.add('is-loading'));
            // Defer disabled so the clicked button's name/value still submits if used server-side.
            setTimeout(() => {
                if (form.dataset.submitting === '1') {
                    buttons.forEach((btn) => { btn.disabled = true; });
                }
            }, 0);
        });
    });

    window.addEventListener('pageshow', () => {
        forms.forEach(resetForm);
    });
}

function initSentryFeedback() {
    document.querySelectorAll('[data-sentry-feedback]').forEach((btn) => {
        btn.addEventListener('click', () => {
            import(/* webpackChunkName: "sentry_feedback" */ './sentry_feedback').then((mod) => {
                mod.openFeedbackForm(btn, 'general');
            });
        });
    });

    document.querySelectorAll('[data-sentry-login-feedback]').forEach((btn) => {
        btn.addEventListener('click', () => {
            import(/* webpackChunkName: "sentry_feedback" */ './sentry_feedback').then((mod) => {
                mod.openFeedbackForm(btn, 'login');
            });
        });
    });

    document.querySelectorAll('[data-sentry-report-dialog]').forEach((btn) => {
        btn.addEventListener('click', () => {
            import(/* webpackChunkName: "sentry_feedback" */ './sentry_feedback').then((mod) => {
                mod.openReportDialog(btn);
            });
        });
    });
}

window.addEventListener('DOMContentLoaded', () => {
    initThemeSwitcher();
    initNavbar();
    initUploadFields();
    initSubmitOnce();
    initSentryFeedback();
});
