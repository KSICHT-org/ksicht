import * as Sentry from '@sentry/browser';

let initializedDsn = null;
let feedbackInstance = null;
let themeObserverStarted = false;

const FEEDBACK_MODES = {
    general: {
        isEmailRequired: false,
        formTitle: 'Nahlásit problém',
        messagePlaceholder: 'Co se stalo a co jsi očekával(a)?',
        tags: {},
    },
    login: {
        isEmailRequired: true,
        formTitle: 'Problém s přihlášením',
        messagePlaceholder: 'Popiš prosím, co se děje při pokusu o přihlášení.',
        tags: { context: 'failed_login' },
    },
    activation: {
        isEmailRequired: true,
        formTitle: 'Problém s aktivací účtu',
        messagePlaceholder: 'Popiš prosím, co se stalo při aktivaci účtu.',
        tags: { context: 'activation_failed' },
    },
};

function getColorScheme() {
    return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
}

function ensureThemeObserver() {
    if (themeObserverStarted || typeof MutationObserver === 'undefined') return;
    themeObserverStarted = true;

    const observer = new MutationObserver(() => {
        if (feedbackInstance) {
            feedbackInstance.setTheme(getColorScheme());
        }
    });
    observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ['data-theme'],
    });
}

function ensureSentryInitialized(dsn) {
    if (!dsn || initializedDsn === dsn) return;
    initializedDsn = dsn;

    Sentry.init({
        dsn,
        // Strictly feedback-only: no automatic JS error capture, tracing, or replay.
        defaultIntegrations: false,
        integrations: [],
        tracesSampleRate: 0,
    });
}

function getOrCreateFeedbackIntegration() {
    if (feedbackInstance) {
        return feedbackInstance;
    }

    feedbackInstance = Sentry.feedbackIntegration({
        autoInject: false,
        enableScreenshot: false,
        colorScheme: getColorScheme(),
        showName: true,
        showEmail: true,
        isNameRequired: false,
        nameLabel: 'Jméno',
        namePlaceholder: 'Tvoje jméno',
        emailLabel: 'E-mail pro odpověď',
        emailPlaceholder: 'jmeno@example.com',
        messageLabel: 'Popis problému',
        submitButtonLabel: 'Odeslat hlášení',
        cancelButtonLabel: 'Zrušit',
        successMessageText: 'Děkujeme! Zpráva byla odeslána.',
        isRequiredLabel: '(povinné)',
    });
    Sentry.addIntegration(feedbackInstance);
    ensureThemeObserver();
    return feedbackInstance;
}

function readUserContext(triggerEl) {
    const isHijacked = triggerEl.getAttribute('data-sentry-hijacked') === 'true';
    if (isHijacked) {
        return { isHijacked: true, user: null };
    }

    const name = triggerEl.getAttribute('data-sentry-user-name') || undefined;
    const email = triggerEl.getAttribute('data-sentry-user-email') || undefined;
    return {
        isHijacked: false,
        user: name || email ? { name, email } : null,
    };
}

function applyUserContext(userContext) {
    Sentry.setUser(userContext.user);
    if (userContext.isHijacked) {
        Sentry.setTag('hijacked', 'true');
    } else {
        Sentry.setTag('hijacked', undefined);
    }
}

export async function openFeedbackForm(triggerEl, mode = 'general') {
    const dsn = triggerEl.getAttribute('data-sentry-dsn');
    if (!dsn) return;

    const config = FEEDBACK_MODES[mode] || FEEDBACK_MODES.general;
    const userContext = readUserContext(triggerEl);

    ensureSentryInitialized(dsn);
    applyUserContext(userContext);

    const feedback = getOrCreateFeedbackIntegration();
    feedback.setTheme(getColorScheme());

    const tags = {
        ...config.tags,
        ...(userContext.isHijacked ? { hijacked: 'true' } : {}),
    };

    const form = await feedback.createForm({
        isEmailRequired: config.isEmailRequired,
        formTitle: config.formTitle,
        messagePlaceholder: config.messagePlaceholder,
        tags,
    });
    form.appendToDom();
    form.open();
}

export function openReportDialog(triggerEl) {
    const dsn = triggerEl.getAttribute('data-sentry-dsn');
    const eventId = triggerEl.getAttribute('data-sentry-event-id');
    if (!dsn || !eventId) return;

    const userContext = readUserContext(triggerEl);
    ensureSentryInitialized(dsn);
    applyUserContext(userContext);

    Sentry.showReportDialog({
        eventId,
        lang: 'cs',
        user: userContext.user || undefined,
        title: 'Něco se pokazilo',
        subtitle: 'Pomoz nám chybu rychleji opravit.',
        subtitle2: 'Popiš prosím, co jsi před chybou dělal(a).',
        labelName: 'Jméno',
        labelEmail: 'E-mail pro odpověď',
        labelComments: 'Co se stalo?',
        labelClose: 'Zavřít',
        labelSubmit: 'Odeslat',
        errorGeneric: 'Při odesílání zprávy došlo k chybě. Zkus to prosím znovu.',
        successMessage: 'Děkujeme! Zpráva byla odeslána.',
    });
}
